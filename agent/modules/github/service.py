from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from weakref import WeakValueDictionary

from agent.modules.agent_runtime import (
    BackgroundTask,
    BackgroundTaskCompletionError,
    NotifyChannel,
    TaskStatus,
    get_background_task_manager,
)
from agent.modules.agents import resolve_catalog_agent_name
from agent.modules.github.client import GitHubAppClient
from agent.modules.github.prompts import (
    build_agent_prompt as _build_agent_prompt,
    build_manual_task_prompt as _build_manual_task_prompt,
    optional_int,
)
from agent.modules.github.publish_metadata import parse_publish_metadata, without_closing_references
from agent.modules.github.config import (
    DEFAULT_TRIGGER_LABEL,
    get_github_settings,
    GitHubSettings,
)
from agent.modules.github.repository import (
    GitHubRepositoryStore,
    get_github_repository_store,
    load_allowed_author_associations,
    load_allowed_skills,
    load_allowed_tools,
    load_mention_triggers,
)
from agent.modules.github.workspace import GitHubWorkspaceManager, sanitize_branch_name
from agent.modules.github.workspace_helpers import (
    prepare_workspace_for_binding,
    remote_has_changes,
    remote_publish_branch,
    reset_remote_workspace,
)
from agent.modules.workspaces import WorkspaceRef, resolve_workspace_ref, workspace_ref_from_local_path

if TYPE_CHECKING:
    from agent.modules.tools import InvocationContext

logger = logging.getLogger(__name__)

SUPPORTED_WEBHOOK_EVENTS = {
    "issues",
    "issue_comment",
    "pull_request_review_comment",
    "installation",
    "installation_repositories",
}
COMPLETION_OPEN_PULL_REQUEST = "open_pull_request"
COMPLETION_UPDATE_PULL_REQUEST = "update_pull_request"
DEFAULT_TASK_TIMEOUT = 1800
DEFAULT_MAX_RETRIES = 2
# Claims normally end with task cleanup. The expiry makes an interrupted claim recoverable.
ISSUE_TASK_CLAIM_TTL_SECONDS = DEFAULT_TASK_TIMEOUT * (DEFAULT_MAX_RETRIES + 2)
TASK_CLAIM_POLL_SECONDS = 2


@dataclass(frozen=True, slots=True)
class GitHubTaskContext:
    installation_id: int
    repository_full_name: str
    issue_number: int
    issue_title: str
    issue_url: str
    branch: str
    base_branch: str
    workspace_path: Path
    completion_mode: str = COMPLETION_OPEN_PULL_REQUEST
    review_comment_id: int | None = None
    repository_instructions: str = ""
    workspace_ref: WorkspaceRef | None = None
    initial_commit: str = ""
    pull_request_number: int | None = None
    pull_request_url: str = ""
    close_issue_on_merge: bool = True


def verify_webhook_signature(
    *,
    secret: str,
    body: bytes,
    signature_header: str | None,
) -> bool:
    if not secret or not signature_header:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


class GitHubAutomationService:
    def __init__(
        self,
        *,
        client: GitHubAppClient | None = None,
        workspace_manager: GitHubWorkspaceManager | None = None,
        store: GitHubRepositoryStore | None = None,
    ) -> None:
        self.client = client or GitHubAppClient()
        self.store = store if store is not None else get_github_repository_store()
        self.workspace_manager = workspace_manager or GitHubWorkspaceManager()
        self._task_locks: WeakValueDictionary[tuple[str, int], asyncio.Lock] = WeakValueDictionary()

    @property
    def settings(self) -> GitHubSettings:
        return get_github_settings()

    async def resolve_task_cli_token(self, repository_id: int, *, webhook: bool) -> str:
        binding = await self.store.get_binding_by_repository_id(repository_id)
        if not self.settings.enabled or binding is None or (webhook and not binding.enabled):
            raise ValueError("GitHub CLI access is unavailable for this repository task.")
        return await self.client.get_repository_read_token(int(binding.installation_id), repository_id)

    async def link_chat_workspace(self, workspace: WorkspaceRef, repository_id: int) -> None:
        """Record a repository selection resolved by the dashboard."""
        from agent.modules.projects import source_key

        if not self.settings.enabled or workspace.metadata.get("source") != "github":
            return
        declared_id = workspace.metadata.get("repository_id")
        if declared_id is not None and str(declared_id) != str(repository_id):
            return
        binding = await self.store.get_binding_by_repository_id(repository_id)
        full_name = str(workspace.metadata.get("repository_full_name") or "")
        if binding is None or full_name.casefold() != binding.full_name.casefold():
            return
        await self.store.link_workspace(source_key(workspace), repository_id)

    async def resolve_chat_cli_token(self, context: InvocationContext) -> str | None:
        if not self.settings.enabled:
            return None
        from agent.modules.projects import get_project_workspace_service

        keys = await get_project_workspace_service().chat_workspace_source_keys(context)
        repository_id = await self.store.workspace_repository_id(keys)
        if repository_id is None:
            return None
        binding = await self.store.get_binding_by_repository_id(repository_id)
        if binding is None:
            return None
        return await self.client.get_repository_read_token(int(binding.installation_id), repository_id)

    async def prune_orphaned_worktrees(self, *, candidate_paths: set[Path] | None = None) -> int:
        """Remove leftover task worktrees from interrupted runs."""
        from agent.modules.projects import get_project_workspace_service
        projects = get_project_workspace_service()
        options = {} if candidate_paths is None else {"candidate_paths": candidate_paths}
        if projects.container._persistence_ready:
            paths = await projects.preserved_local_paths()
            return await self.workspace_manager.prune_orphaned_worktrees(preserve_paths=paths, **options)
        return await self.workspace_manager.prune_orphaned_worktrees(**options)

    async def sync_installations(self) -> dict[str, int]:
        if not self.settings.is_configured:
            parts: list[str] = []
            # getattr for backward compat with test doubles lacking `enabled`.
            if not getattr(self.settings, "enabled", True):
                parts.append(
                    "integration is disabled "
                    "(enable channels.github.enabled in dashboard)"
                )
            try:
                parts.extend(self.settings.missing_requirements())
            except AttributeError:
                pass
            if not parts:
                raise ValueError("GitHub App is not configured.")
            raise ValueError(f"GitHub App is not configured: {'; '.join(parts)}.")

        installations = await self.client.list_installations()
        repo_count = 0
        for installation in installations:
            await self.store.upsert_installation(installation)
            installation_id = int(installation["id"])
            repositories = await self.client.list_installation_repositories(installation_id)
            for repository in repositories:
                await self.store.upsert_repository(
                    repository,
                    installation_id=installation_id,
                    default_agent=self.settings.default_agent,
                    default_trigger_label=self.settings.trigger_label,
                    default_mention_triggers=self.settings.mention_triggers,
                )
                repo_count += 1

        return {"installations": len(installations), "repositories": repo_count}

    async def list_repository_bindings(self) -> list[dict[str, Any]]:
        return await self.store.list_bindings()

    async def get_repository_binding(self, repository_id: int) -> dict[str, Any]:
        binding = await self.store.get_serialized_binding_by_repository_id(repository_id)
        if binding is None:
            raise KeyError(f"GitHub repository '{repository_id}' is not synced.")
        return binding

    async def resolve_repository_workspace(self, repository_id: int) -> dict[str, Any]:
        binding = await self.store.get_binding_by_repository_id(repository_id)
        if binding is None:
            raise KeyError(f"GitHub repository '{repository_id}' is not synced.")

        workspace_backend = getattr(binding, "workspace_backend", "local") or "local"
        if workspace_backend == "local":
            token = await self.client.get_installation_token(int(binding.installation_id))
            path = await self.workspace_manager.ensure_shared_checkout(
                full_name=binding.full_name,
                token=token,
            )
            workspace = workspace_ref_from_local_path(
                str(path.resolve()),
                label=binding.full_name,
                metadata={
                    "source": "github",
                    "repository_full_name": binding.full_name,
                    "default_branch": binding.default_branch,
                },
            )
        else:
            from agent.modules.github.workspace_helpers import _prepare_remote_workspace

            workspace = await _prepare_remote_workspace(
                binding=binding,
                backend=workspace_backend,
                token="",
                branch=binding.default_branch or "main",
                default_branch=binding.default_branch,
            )

        return {
            "kind": "github",
            "label": binding.full_name,
            "workspace": workspace.model_dump(),
        }

    async def update_repository_binding(
        self,
        repository_id: int,
        *,
        enabled: bool,
        agent_name: str,
        trigger_label: str,
        mention_triggers: list[str],
        notify_platform: str = "",
        notify_external_id: str = "",
        notify_channel_id: str = "",
        issue_label_enabled: bool = True,
        issue_comment_enabled: bool = True,
        pr_review_comment_enabled: bool = True,
        allowed_author_associations: list[str] | None = None,
        close_issue_on_merge: bool | None = None,
        repository_instructions: str = "",
        provider_name: str = "",
        model_name: str = "",
        context_compact_threshold: int | None = None,
        tool_policy_mode: str = "inherit",
        allowed_tools: list[str] | None = None,
        allowed_skills: list[str] | None = None,
        branch_prefix: str = "k41",
        workspace_backend: str = "local",
    ) -> dict[str, Any]:
        resolved_agent = resolve_catalog_agent_name(agent_name, self.settings.default_agent, "default")
        normalized_allowed_skills = await _validate_allowed_global_skills(allowed_skills or [])
        return await self.store.update_binding(
            repository_id,
            enabled=enabled,
            agent_name=resolved_agent or "default",
            trigger_label=trigger_label or self.settings.trigger_label,
            mention_triggers=mention_triggers or list(self.settings.mention_triggers),
            notify_platform=notify_platform,
            notify_external_id=notify_external_id,
            notify_channel_id=notify_channel_id,
            issue_label_enabled=issue_label_enabled,
            issue_comment_enabled=issue_comment_enabled,
            pr_review_comment_enabled=pr_review_comment_enabled,
            allowed_author_associations=allowed_author_associations,
            close_issue_on_merge=close_issue_on_merge,
            repository_instructions=repository_instructions,
            provider_name=provider_name,
            model_name=model_name,
            context_compact_threshold=context_compact_threshold,
            tool_policy_mode=tool_policy_mode,
            allowed_tools=allowed_tools or [],
            allowed_skills=normalized_allowed_skills,
            branch_prefix=branch_prefix,
            workspace_backend=workspace_backend,
        )

    async def submit_repository_task(
        self,
        repository_id: int,
        *,
        request: str,
        notify_platform: str = "",
        notify_external_id: str = "",
        notify_channel_id: str = "",
    ) -> str:
        clean_request = request.strip()
        if not clean_request:
            raise ValueError("Request cannot be empty.")

        binding = await self.store.get_binding_by_repository_id(repository_id)
        if binding is None:
            raise KeyError(f"GitHub repository '{repository_id}' is not synced.")

        workspace_payload = await self.resolve_repository_workspace(repository_id)
        workspace = resolve_workspace_ref(workspace_payload["workspace"])
        agent_name = resolve_catalog_agent_name(
            binding.agent_name,
            self.settings.default_agent,
            "default",
        ) or "default"
        manager = get_background_task_manager()
        return await manager.submit(
            request=_build_manual_task_prompt(
                request=clean_request,
                repository_full_name=binding.full_name,
                repository_instructions=_repository_instructions(binding),
            ),
            agent_name=agent_name,
            workspace=workspace,
            github_manual_repository_id=int(binding.repository_id),
            notify_channel=self._notify_channel(
                notify_platform or getattr(binding, "notify_platform", ""),
                notify_external_id or getattr(binding, "notify_external_id", ""),
                notify_channel_id or getattr(binding, "notify_channel_id", ""),
            ),
            context_compact_threshold=_context_compact_threshold(binding),
            allowed_tool_names=_allowed_tools_for_binding(binding),
            allowed_skill_names=_allowed_skills_for_binding(binding),
            provider=_provider_name(binding),
            model=_model_name(binding),
            task_timeout=DEFAULT_TASK_TIMEOUT,
            max_retries=DEFAULT_MAX_RETRIES,
        )

    async def handle_webhook(
        self,
        *,
        event: str,
        delivery_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if event == "ping":
            return {"status": "ok", "event": "ping"}

        if event not in SUPPORTED_WEBHOOK_EVENTS:
            return {"status": "ignored", "reason": "unsupported_event"}

        action = str(payload.get("action") or "")
        repository = payload.get("repository") or {}
        repository_full_name = str(repository.get("full_name") or "")

        if delivery_id:
            first_seen = await self.store.mark_delivery_seen(
                delivery_id,
                event=event,
                action=action,
                repository_full_name=repository_full_name,
            )
            if not first_seen:
                return {"status": "ignored", "reason": "duplicate_delivery"}

        if event in {"installation", "installation_repositories"}:
            if self.settings.is_configured:
                try:
                    sync_result = await self.sync_installations()
                    return {"status": "synced", **sync_result}
                except Exception as exc:
                    logger.warning("GitHub installation sync from webhook failed: %s", exc)
            return {"status": "ignored", "reason": "installation_event"}

        sender = payload.get("sender") or {}
        if str(sender.get("type") or "").lower() == "bot":
            return {"status": "ignored", "reason": "bot_sender"}

        repository_id = repository.get("id")
        if repository_id is None:
            return {"status": "ignored", "reason": "missing_repository"}

        binding = await self.store.get_binding_by_repository_id(int(repository_id))
        if binding is None or not binding.enabled:
            return {"status": "ignored", "reason": "repository_not_enabled"}

        if event in {"issues", "issue_comment"}:
            if event == "issues" and not getattr(binding, "issue_label_enabled", True):
                return {"status": "ignored", "reason": "issue_label_disabled"}
            if event == "issue_comment" and not getattr(binding, "issue_comment_enabled", True):
                return {"status": "ignored", "reason": "issue_comment_disabled"}

            subject = payload.get("issue") or {}
            if subject.get("pull_request"):
                return {"status": "ignored", "reason": "pull_request_comment"}

            if event == "issues" and not self._should_handle_issue_event(action, payload, binding.trigger_label):
                return {"status": "ignored", "reason": "issue_not_triggered"}
            if event == "issue_comment" and not self._should_handle_comment_event(
                action, payload, binding.mention_triggers_json,
            ):
                return {"status": "ignored", "reason": "comment_not_triggered"}
        else:
            if not getattr(binding, "pr_review_comment_enabled", True):
                return {"status": "ignored", "reason": "pr_review_comment_disabled"}
            if not self._should_handle_review_comment_event(action, payload):
                return {"status": "ignored", "reason": "review_comment_not_triggered"}

            subject = payload["pull_request"]
            head = subject.get("head") or {}
            branch = str(head.get("ref") or "")
            if not branch:
                return {"status": "ignored", "reason": "missing_pr_branch"}
            if _head_repository(subject).casefold() != binding.full_name.casefold():
                return {"status": "ignored", "reason": "fork_pull_request"}
            default_branch = repository.get("default_branch") or binding.default_branch
            if branch in {default_branch, (subject.get("base") or {}).get("ref")}:
                return {"status": "ignored", "reason": "protected_pr_branch"}

        number = optional_int(subject.get("number"))
        if not number or number < 1:
            return {"status": "ignored", "reason": "missing_issue_number"}
        if not await self._is_trigger_authorized(event, payload, binding):
            return {"status": "ignored", "reason": "unauthorized_sender"}

        async with AsyncExitStack() as setup:
            claimed = await self._claim_task(
                setup, binding.full_name, number, delivery_id=delivery_id, action=action,
                wait=event != "issues",
            )
            if not claimed:
                return {"status": "ignored", "reason": "duplicate_issue_task"}
            task_cleanup = setup.pop_all()
            try:
                task_id = await self._submit_task(
                    payload=payload, binding=binding, event=event, delivery_id=delivery_id,
                    task_cleanup=task_cleanup,
                )
            except BaseException:
                await task_cleanup.aclose()
                raise

        await self._acknowledge_trigger(event, payload, binding, number)
        return {"status": "submitted", "task_id": task_id}

    async def _claim_task(
        self,
        cleanup: AsyncExitStack,
        full_name: str,
        number: int,
        *,
        delivery_id: str,
        action: str,
        wait: bool,
    ) -> bool:
        lock = self._task_locks.setdefault((full_name.casefold(), number), asyncio.Lock())
        if lock.locked() and not wait:
            return False
        await lock.acquire()
        cleanup.callback(lock.release)
        claim_id = delivery_id or uuid4().hex
        while not await self.store.try_claim_issue_task(
            full_name, number, delivery_id=claim_id, action=action, ttl_seconds=ISSUE_TASK_CLAIM_TTL_SECONDS,
        ):
            if not wait:
                return False
            await asyncio.sleep(TASK_CLAIM_POLL_SECONDS)
        cleanup.push_async_callback(self.store.release_issue_task_claim, full_name, number, delivery_id=claim_id)
        return True

    async def _is_trigger_authorized(self, event: str, payload: dict[str, Any], binding: Any) -> bool:
        allowed = load_allowed_author_associations(getattr(binding, "allowed_author_associations_json", None))
        if event != "issues":
            return (payload.get("comment") or {}).get("author_association") in allowed

        issue = payload["issue"]
        sender = str((payload.get("sender") or {}).get("login") or "")
        author = str((issue.get("user") or {}).get("login") or "")
        if sender and sender.casefold() == author.casefold():
            return issue.get("author_association") in allowed
        if not sender:
            return False
        if sender.casefold() == binding.full_name.split("/", 1)[0].casefold():
            return "OWNER" in allowed

        # The issue's author_association describes its author, not the user who labeled or reopened it.
        if "COLLABORATOR" not in allowed:
            return False
        try:
            permission = await self.client.get_repository_permission(
                installation_id=int(binding.installation_id), full_name=binding.full_name, username=sender,
            )
        except Exception as exc:
            logger.warning("Could not verify GitHub trigger sender for %s: %s", binding.full_name, exc)
            return False
        return permission in {"admin", "write"}

    async def _acknowledge_trigger(
        self, event: str, payload: dict[str, Any], binding: Any, number: int,
    ) -> None:
        target = f"issues/{number}"
        if event != "issues":
            comment_id = optional_int((payload.get("comment") or {}).get("id"))
            if comment_id is None:
                return
            endpoint = "issues/comments" if event == "issue_comment" else "pulls/comments"
            target = f"{endpoint}/{comment_id}"
        try:
            await self.client.acknowledge_trigger(
                installation_id=int(binding.installation_id), full_name=binding.full_name, target=target,
            )
        except Exception as exc:
            logger.warning("Failed to acknowledge GitHub trigger for %s: %s", binding.full_name, exc)

    def _should_handle_issue_event(self, action: str, payload: dict[str, Any], trigger_label: str) -> bool:
        label = (trigger_label or self.settings.trigger_label or DEFAULT_TRIGGER_LABEL).lower()
        if action == "labeled":
            return str((payload.get("label") or {}).get("name") or "").lower() == label
        if action not in {"opened", "reopened"}:
            return False
        labels = (payload.get("issue") or {}).get("labels") or []
        return any(str(item.get("name") or "").lower() == label for item in labels)

    def _should_handle_comment_event(
        self,
        action: str,
        payload: dict[str, Any],
        mention_triggers_json: str,
    ) -> bool:
        if action != "created":
            return False
        body = str((payload.get("comment") or {}).get("body") or "").lower()
        return any(trigger.lower() in body for trigger in load_mention_triggers(mention_triggers_json))

    def _should_handle_review_comment_event(
        self,
        action: str,
        payload: dict[str, Any],
    ) -> bool:
        comment = payload.get("comment") or {}
        pull_request = payload.get("pull_request") or {}
        return (
            action == "created"
            and bool(comment.get("body"))
            and bool(optional_int(comment.get("id")))
            and bool(pull_request.get("number"))
            and pull_request.get("state") != "closed"
        )

    async def _fetch_issue_context(
        self,
        *,
        installation_id: int,
        full_name: str,
        issue_number: int,
    ) -> dict[str, Any]:
        context: dict[str, Any] = {
            "comments": [],
            "linked_pull_requests": [],
        }
        try:
            comments = await self.client.list_issue_comments(
                installation_id=installation_id,
                full_name=full_name,
                issue_number=issue_number,
            )
            context["comments"] = [
                {
                        "author": str((c.get("user") or {}).get("login") or ""),
                    "body": str(c.get("body") or ""),
                    "created_at": str(c.get("created_at") or ""),
                }
                for c in comments[-20:]
            ]
        except Exception as exc:
            logger.warning("Failed to fetch issue comments for #%s: %s", issue_number, exc)

        try:
            context["linked_pull_requests"] = await self.client.list_pull_requests_for_issue(
                installation_id=installation_id,
                full_name=full_name,
                issue_number=issue_number,
            )
        except Exception as exc:
            logger.warning("Failed to fetch linked PRs for #%s: %s", issue_number, exc)

        return context

    async def _submit_task(
        self,
        *,
        payload: dict[str, Any],
        binding: Any,
        event: str,
        delivery_id: str,
        task_cleanup: AsyncExitStack,
    ) -> str:
        review = event == "pull_request_review_comment"
        subject = payload["pull_request"] if review else payload["issue"]
        number = int(subject["number"])
        installation_id = int(binding.installation_id)
        default_branch = str(payload["repository"].get("default_branch") or binding.default_branch or "main")
        agent_name = resolve_catalog_agent_name(binding.agent_name, self.settings.default_agent, "default") or "default"
        issue_context = None
        pull_request = subject if review else None

        if not review:
            issue_context = await self._fetch_issue_context(
                installation_id=installation_id, full_name=binding.full_name, issue_number=number,
            )
            pull_request = _find_automation_pull_request(
                issue_context["linked_pull_requests"], full_name=binding.full_name, issue_number=number,
                branch_prefix=_branch_prefix(binding), default_branch=default_branch,
            )
            if not pull_request:
                # Older PRs can predate the closing reference.
                open_pull_requests = await self.client.list_open_pull_requests(
                    installation_id=installation_id, full_name=binding.full_name,
                )
                pull_request = _find_automation_pull_request(
                    open_pull_requests, full_name=binding.full_name, issue_number=number,
                    branch_prefix=_branch_prefix(binding), default_branch=default_branch,
                )
                if pull_request:
                    issue_context["linked_pull_requests"].append(pull_request)
            if pull_request:
                await self._claim_task(
                    task_cleanup, binding.full_name, int(pull_request["number"]),
                    delivery_id=delivery_id, action=str(payload["action"]), wait=True,
                )

        if pull_request:
            branch = str(pull_request["head"]["ref"])
            base_branch = str((pull_request.get("base") or {}).get("ref") or default_branch)
        else:
            branch = sanitize_branch_name(
                f"{_branch_prefix(binding)}/{agent_name}/issue-{number}-{(delivery_id or uuid4().hex)[:8]}"
            )
            base_branch = default_branch

        workspace = await prepare_workspace_for_binding(
            binding,
            workspace_manager=self.workspace_manager,
            client=self.client,
            branch=branch,
            default_branch=base_branch,
            existing_branch=pull_request is not None,
        )
        try:
            comment = payload.get("comment") or {}
            review_comment_id = None
            if review:
                review_comment_id = optional_int(comment.get("in_reply_to_id")) or optional_int(comment.get("id"))
            context = GitHubTaskContext(
                installation_id=installation_id,
                repository_full_name=binding.full_name,
                issue_number=number,
                issue_title=str(subject.get("title") or ""),
                issue_url=str(subject.get("html_url") or ""),
                branch=workspace.metadata["branch"],
                base_branch=workspace.metadata["base_branch"],
                workspace_path=Path(workspace.locator),
                completion_mode=COMPLETION_UPDATE_PULL_REQUEST if pull_request else COMPLETION_OPEN_PULL_REQUEST,
                review_comment_id=review_comment_id,
                repository_instructions=_repository_instructions(binding),
                workspace_ref=workspace,
                initial_commit=workspace.metadata["initial_commit"],
                pull_request_number=int(pull_request["number"]) if pull_request else None,
                pull_request_url=str(pull_request.get("html_url") or "") if pull_request else "",
                close_issue_on_merge=getattr(binding, "close_issue_on_merge", True) and base_branch == default_branch,
            )
            prompt = _build_agent_prompt(event=event, payload=payload, context=context, issue_context=issue_context)

            async def cleanup(task: BackgroundTask) -> None:
                try:
                    if task.status == TaskStatus.FAILED:
                        await self._post_status_comment(
                            context, body="Kai Agent could not finish this task. See the task status in the dashboard for details.",
                        )
                    if workspace.backend == "local":
                        from agent.modules.projects import get_project_workspace_service

                        projects = get_project_workspace_service()
                        owned = await projects.find_binding(task.workspace, thread_id=task.thread_id)
                        if owned:
                            await projects.checkpoint(owned.project_id, owned.project_workspace_id)
                        await self._discard_local_worktree(full_name=binding.full_name, path=context.workspace_path)
                        if owned:
                            await projects.release_task_runtime(owned)
                finally:
                    await task_cleanup.aclose()

            return await get_background_task_manager().submit(
                request=prompt,
                agent_name=agent_name,
                workspace=workspace,
                github_webhook_repository_id=int(binding.repository_id),
                notify_channel=self._notify_channel_for_binding(binding),
                completion_hook=lambda task: self.publish_task_result(task, context),
                cleanup_hook=cleanup,
                retry_hook=lambda task: self._reset_task_workspace(task, context),
                context_compact_threshold=_context_compact_threshold(binding),
                allowed_tool_names=_allowed_tools_for_binding(binding),
                allowed_skill_names=_allowed_skills_for_binding(binding),
                provider=_provider_name(binding),
                model=_model_name(binding),
                task_timeout=DEFAULT_TASK_TIMEOUT,
                max_retries=DEFAULT_MAX_RETRIES,
            )
        except BaseException:
            if workspace.backend == "local":
                await self._discard_local_worktree(full_name=binding.full_name, path=workspace.locator)
            raise

    async def _task_workspace(self, task: BackgroundTask, context: GitHubTaskContext) -> WorkspaceRef:
        from agent.modules.projects import get_project_workspace_service

        projects = get_project_workspace_service()
        owned = await projects.find_binding(task.workspace, thread_id=task.thread_id)
        if owned:
            return (await projects.ensure(owned.project_id, owned.project_workspace_id)).execution
        return task.workspace or context.workspace_ref or workspace_ref_from_local_path(str(context.workspace_path))

    async def _reset_task_workspace(self, task: BackgroundTask, context: GitHubTaskContext) -> None:
        from agent.modules.tools import clear_conversation_storage

        await clear_conversation_storage(task.thread_id)
        ref = await self._task_workspace(task, context)
        if ref.backend == "local":
            await self.workspace_manager.reset_for_retry(path=Path(ref.locator), initial_commit=context.initial_commit)
        else:
            await reset_remote_workspace(ref, initial_commit=context.initial_commit)
        task.workspace = ref

    async def _discard_local_worktree(self, *, full_name: str, path: str | Path) -> None:
        """Best-effort removal of a local task worktree."""
        try:
            await self.workspace_manager.discard_worktree(
                full_name=full_name,
                path=Path(path),
            )
        except Exception as exc:
            logger.warning(
                "Failed to discard worktree %s: %s",
                path,
                exc,
            )

    def _notify_channel_for_binding(self, binding: Any) -> NotifyChannel | None:
        return self._notify_channel(
            getattr(binding, "notify_platform", ""),
            getattr(binding, "notify_external_id", ""),
            getattr(binding, "notify_channel_id", ""),
        )

    def _notify_channel(
        self,
        notify_platform: str,
        notify_external_id: str,
        notify_channel_id: str = "",
    ) -> NotifyChannel | None:
        if not notify_platform or not notify_external_id:
            return None
        return NotifyChannel(
            platform=notify_platform,
            external_id=notify_external_id,
            channel_id=notify_channel_id or notify_external_id,
        )

    async def publish_task_result(self, task: BackgroundTask, context: GitHubTaskContext) -> None:
        metadata, task.result = parse_publish_metadata(task.result)
        update_pr = context.completion_mode == COMPLETION_UPDATE_PULL_REQUEST
        failure = "Could not inspect the GitHub task workspace."
        try:
            ref = await self._task_workspace(task, context)
            path = Path(ref.locator)
            if ref.backend == "local":
                has_changes = await self.workspace_manager.has_changes(path, initial_commit=context.initial_commit)
            else:
                has_changes = await remote_has_changes(ref, initial_commit=context.initial_commit)

            if not has_changes:
                failure = "Could not post the GitHub result for a task with no repository changes."
                comment = "Kai Agent finished running but did not produce any repository changes."
                if metadata.outcome == "already_resolved":
                    comment = "Kai Agent found that this task was already resolved. No repository changes were needed."
                if task.result:
                    comment += f"\n\n**Agent Summary:**\n\n{task.result}"
                await self._post_completion_comment(context, body=comment)
                task.result = f"{task.result}\n\nNo repository changes were produced.".strip()
                return

            fallback_message = f"Implement changes for issue #{context.issue_number}"
            if context.review_comment_id:
                fallback_message = f"Address review feedback on PR #{context.pull_request_number}"

            await self._publish_branch(
                ref, context, metadata.commit_message or fallback_message,
                backup_branch=f"backup/kai-{task.task_id}",
            )
            if update_pr:
                failure = "Changes were pushed to the existing PR. The completion comment could not be posted."
                task.result = f"{task.result}\n\nPull request updated: {context.pull_request_url}".strip()
                await self._post_completion_comment(context, body=_review_update_body(task.result))
                return

            failure = f"Changes were pushed to {context.branch}. GitHub could not create the pull request."
            pr = await self.client.create_pull_request(
                installation_id=context.installation_id,
                full_name=context.repository_full_name,
                title=metadata.pr_title or _pr_title(context.issue_number, context.issue_title),
                head=context.branch,
                base=context.base_branch,
                body=_pr_body(context, metadata.pr_body or task.result),
            )
            pr_url = str(pr.get("html_url") or "")
            if not pr_url:
                raise ValueError("GitHub did not return a pull request URL.")
            task.result = f"{task.result}\n\nPull request: {pr_url}".strip()
            await self._post_status_comment(context, body=f"Kai Agent opened a pull request: {pr_url}")
        except BackgroundTaskCompletionError:
            raise
        except Exception as exc:
            raise BackgroundTaskCompletionError(failure) from exc

    async def _publish_branch(
        self, ref: WorkspaceRef, context: GitHubTaskContext, message: str, *, backup_branch: str,
    ) -> None:
        update_pr = context.completion_mode == COMPLETION_UPDATE_PULL_REQUEST
        expected_head = context.initial_commit if update_pr else ""
        path = Path(ref.locator)
        try:
            if update_pr:
                pr = await self.client.get_pull_request(
                    installation_id=context.installation_id, full_name=context.repository_full_name,
                    pull_request_number=context.pull_request_number,
                )
                base = pr.get("base") or {}
                if (
                    pr.get("state") != "open"
                    or (pr.get("head") or {}).get("ref") != context.branch
                    or _head_repository(pr).casefold() != context.repository_full_name.casefold()
                    or base.get("ref") != context.base_branch
                    or context.branch == (base.get("repo") or {}).get("default_branch")
                ):
                    raise ValueError("The pull request changed or closed before publication.")
            token = await self.client.get_installation_token(context.installation_id)
            if ref.backend == "local":
                await self.workspace_manager.commit_all(path=path, message=message)
                await self.workspace_manager.push_branch(
                    path=path, branch=context.branch, token=token, expected_head=expected_head,
                )
            else:
                await remote_publish_branch(ref, message, context.branch, token, expected_head=expected_head)
        except Exception as exc:
            error = f"Could not push changes to GitHub branch {context.branch}."
            if ref.backend == "local":
                try:
                    await self.workspace_manager.preserve_worktree_changes(
                        full_name=context.repository_full_name, path=path, backup_branch=backup_branch,
                    )
                    error += f" A local backup is available on branch {backup_branch}."
                except Exception:
                    logger.warning("Could not preserve GitHub task changes for %s", context.branch, exc_info=True)
            raise BackgroundTaskCompletionError(error) from exc

    async def _post_status_comment(self, context: GitHubTaskContext, *, body: str) -> None:
        try:
            await self._post_completion_comment(context, body=body)
        except Exception as exc:
            logger.warning("Could not post GitHub status for #%s: %s", context.issue_number, exc)

    async def _post_completion_comment(self, context: GitHubTaskContext, *, body: str) -> None:
        if context.review_comment_id:
            await self.client.create_pull_request_review_comment_reply(
                installation_id=context.installation_id,
                full_name=context.repository_full_name,
                pull_request_number=context.pull_request_number,
                comment_id=context.review_comment_id,
                body=body,
            )
            return

        await self.client.create_issue_comment(
            installation_id=context.installation_id,
            full_name=context.repository_full_name,
            issue_number=context.issue_number,
            body=body,
        )


def _head_repository(pull_request: dict[str, Any]) -> str:
    head = pull_request.get("head") or {}
    return str((head.get("repo") or {}).get("full_name") or "")


def _find_automation_pull_request(
    pull_requests: list[dict[str, Any]],
    *,
    full_name: str,
    issue_number: int,
    branch_prefix: str,
    default_branch: str,
) -> dict[str, Any] | None:
    branch_pattern = re.compile(rf"{re.escape(branch_prefix)}/.+/issue-{issue_number}-[^/]+")
    for pr in pull_requests:
        branch = str((pr.get("head") or {}).get("ref") or "")
        base = pr.get("base") or {}
        base_repository = str((base.get("repo") or {}).get("full_name") or full_name)
        if (
            pr.get("state") == "open"
            and pr.get("number")
            and branch not in {default_branch, base.get("ref")}
            and _head_repository(pr).casefold() == full_name.casefold()
            and base_repository.casefold() == full_name.casefold()
            and branch_pattern.fullmatch(branch)
        ):
            return pr
    return None


def _pr_title(issue_number: int, issue_title: str) -> str:
    title = " ".join(issue_title.split()) or "GitHub automation task"
    return f"#{issue_number} {title}"


def _pr_body(context: GitHubTaskContext, result: str) -> str:
    reference = f"Closes #{context.issue_number}" if context.close_issue_on_merge else f"Automated changes for {context.issue_url}"
    summary = without_closing_references(result.strip())[:4_000] or "Kai Agent completed the requested changes."
    return f"{reference}\n\n{summary}\n"


def _review_update_body(result: str) -> str:
    summary = result.strip()
    if not summary:
        return "Kai Agent pushed updates to the pull request."
    return f"Kai Agent pushed updates to the pull request.\n\nAgent summary:\n\n{summary}"


def _repository_instructions(binding: Any) -> str:
    return str(getattr(binding, "repository_instructions", "") or "").strip()


def _provider_name(binding: Any) -> str | None:
    value = str(getattr(binding, "provider_name", "") or "").strip()
    return value or None


def _model_name(binding: Any) -> str | None:
    value = str(getattr(binding, "model_name", "") or "").strip()
    return value or None


def _context_compact_threshold(binding: Any) -> int | None:
    raw = getattr(binding, "context_compact_threshold", None)
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= 100 else None


def _allowed_tools_for_binding(binding: Any) -> list[str] | None:
    mode = str(getattr(binding, "tool_policy_mode", "") or "").strip().lower()
    if mode != "custom":
        return None
    tools = load_allowed_tools(str(getattr(binding, "allowed_tools_json", "") or "[]"))
    return tools or None


def _allowed_skills_for_binding(binding: Any) -> list[str]:
    return load_allowed_skills(str(getattr(binding, "allowed_skills_json", "") or "[]"))


async def _validate_allowed_global_skills(values: list[str]) -> list[str]:
    selected = load_allowed_skills(json.dumps(values))
    if not selected:
        return []
    from agent.modules.skills import list_available_skills

    available = {skill.name for skill in list_available_skills()}
    invalid = sorted(name for name in selected if name not in available)
    if invalid:
        raise ValueError(f"Unknown skill(s): {', '.join(invalid)}")
    return selected


def _branch_prefix(binding: Any) -> str:
    prefix = str(getattr(binding, "branch_prefix", "") or "").strip() or "k41"
    safe_prefix = sanitize_branch_name(prefix).strip("/.")
    return safe_prefix or "k41"


def get_github_automation_service(request: Any = None, container: Any = None) -> GitHubAutomationService:
    """Return container-scoped GitHub automation service."""
    from agent.bootstrap.container import require_active_container

    if request is not None:
        app = getattr(request, "app", None)
        if app is not None:
            state = getattr(app, "state", None)
            if state is not None:
                state_service = getattr(state, "github_automation_service", None)
                if state_service is not None:
                    return state_service
                state_container = getattr(state, "container", None)
                if state_container is not None:
                    container = state_container
                else:
                    runtime = getattr(state, "runtime", None)
                    if runtime is not None:
                        runtime_container = getattr(runtime, "container", None)
                        if runtime_container is not None:
                            container = runtime_container
    return require_active_container(container).github_service


__all__ = [
    "GitHubAutomationService",
    "GitHubTaskContext",
    "get_github_automation_service",
    "verify_webhook_signature",
]
