from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError

from agent.modules.github.config import (
    DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS,
    DEFAULT_MENTION_TRIGGERS,
    DEFAULT_TRIGGER_LABEL,
    GITHUB_AUTHOR_ASSOCIATIONS,
)
from agent.modules.github.models import (
    GitHubInstallation,
    GitHubIssueTaskClaim,
    GitHubRepositoryBinding,
    GitHubWebhookDelivery,
    GitHubWorkspaceConnection,
)
from agent.shared.infrastructure.db.base import utcnow
from agent.shared.infrastructure.db.session import get_async_session

logger = logging.getLogger(__name__)


def _json_list(values: tuple[str, ...] | list[str]) -> str:
    return json.dumps([str(value).strip() for value in values if str(value).strip()])


def load_mention_triggers(raw: str) -> list[str]:
    try:
        parsed = json.loads(raw or "[]")
    except json.JSONDecodeError:
        parsed = []
    if not isinstance(parsed, list):
        parsed = []
    values = [str(value).strip() for value in parsed if str(value).strip()]
    return values or list(DEFAULT_MENTION_TRIGGERS)


def load_allowed_tools(raw: str) -> list[str]:
    try:
        parsed = json.loads(raw or "[]")
    except json.JSONDecodeError:
        parsed = []
    if not isinstance(parsed, list):
        parsed = []
    return sorted({str(value).strip() for value in parsed if str(value).strip()})


def load_allowed_skills(raw: str) -> list[str]:
    return load_allowed_tools(raw)


def load_allowed_author_associations(raw: str | None) -> list[str]:
    try:
        parsed = json.loads(raw) if raw is not None else None
    except json.JSONDecodeError:
        parsed = None
    if not isinstance(parsed, list):
        return list(DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS)
    return sorted({value for value in parsed if isinstance(value, str) and value in GITHUB_AUTHOR_ASSOCIATIONS})


def _tool_policy_mode(mode: str, allowed_tools: list[str]) -> str:
    normalized = str(mode or "").strip().lower()
    if normalized == "custom" and allowed_tools:
        return "custom"
    return "inherit"


def _context_compact_threshold(value: int | None, *, strict: bool = False) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 1 <= value <= 100:
        if strict:
            raise ValueError("Context compact threshold must be an integer between 1 and 100.")
        return None
    return value


def _serialize_binding(binding: GitHubRepositoryBinding) -> dict[str, Any]:
    allowed_tools = load_allowed_tools(binding.allowed_tools_json)
    tool_policy_mode = _tool_policy_mode(binding.tool_policy_mode, allowed_tools)
    return {
        "id": binding.id,
        "repository_id": binding.repository_id,
        "installation_id": binding.installation_id,
        "full_name": binding.full_name,
        "account_login": binding.account_login,
        "private": binding.private,
        "default_branch": binding.default_branch,
        "enabled": binding.enabled,
        "agent_name": binding.agent_name,
        "trigger_label": binding.trigger_label or DEFAULT_TRIGGER_LABEL,
        "mention_triggers": load_mention_triggers(binding.mention_triggers_json),
        "notify_platform": binding.notify_platform or "",
        "notify_external_id": binding.notify_external_id or "",
        "notify_channel_id": binding.notify_channel_id or "",
        "issue_label_enabled": getattr(binding, "issue_label_enabled", True),
        "issue_comment_enabled": getattr(binding, "issue_comment_enabled", True),
        "pr_review_comment_enabled": getattr(binding, "pr_review_comment_enabled", True),
        "allowed_author_associations": load_allowed_author_associations(binding.allowed_author_associations_json),
        "close_issue_on_merge": binding.close_issue_on_merge,
        "repository_instructions": binding.repository_instructions or "",
        "provider_name": binding.provider_name or "",
        "model_name": binding.model_name or "",
        "context_compact_threshold": _context_compact_threshold(binding.context_compact_threshold),
        "tool_policy_mode": tool_policy_mode,
        "allowed_tools": allowed_tools if tool_policy_mode == "custom" else [],
        "allowed_skills": load_allowed_skills(
            getattr(binding, "allowed_skills_json", "") or "[]"
        ),
        "branch_prefix": binding.branch_prefix or "k41",
        "workspace_backend": getattr(binding, "workspace_backend", "local") or "local",
        "last_synced_at": binding.last_synced_at.isoformat() if binding.last_synced_at else None,
        "created_at": binding.created_at.isoformat() if binding.created_at else None,
        "updated_at": binding.updated_at.isoformat() if binding.updated_at else None,
    }


class GitHubRepositoryStore:
    async def link_workspace(self, workspace_key: str, repository_id: int) -> None:
        session = await get_async_session()
        async with session:
            insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
            await session.execute(
                insert(GitHubWorkspaceConnection)
                .values(workspace_key=workspace_key, repository_id=repository_id)
                .on_conflict_do_nothing(index_elements=["workspace_key"])
            )
            linked_id = await session.scalar(
                select(GitHubWorkspaceConnection.repository_id).where(
                    GitHubWorkspaceConnection.workspace_key == workspace_key,
                )
            )
            if linked_id != repository_id:
                raise ValueError("This workspace is already connected to a different GitHub repository.")
            await session.commit()

    async def workspace_repository_id(self, workspace_keys: tuple[str, ...]) -> int | None:
        if not workspace_keys:
            return None
        session = await get_async_session()
        async with session:
            repository_ids = (await session.scalars(
                select(GitHubWorkspaceConnection.repository_id)
                .where(GitHubWorkspaceConnection.workspace_key.in_(workspace_keys))
                .distinct()
            )).all()
        return repository_ids[0] if len(repository_ids) == 1 else None

    async def list_bindings(self) -> list[dict[str, Any]]:
        session = await get_async_session()
        async with session:
            stmt = select(GitHubRepositoryBinding).order_by(GitHubRepositoryBinding.full_name)
            result = await session.execute(stmt)
            return [_serialize_binding(item) for item in result.scalars().all()]

    async def get_binding_by_repository_id(
        self,
        repository_id: int,
    ) -> GitHubRepositoryBinding | None:
        session = await get_async_session()
        async with session:
            stmt = select(GitHubRepositoryBinding).where(
                GitHubRepositoryBinding.repository_id == repository_id
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def get_binding_by_full_name(
        self,
        full_name: str,
    ) -> dict[str, Any] | None:
        session = await get_async_session()
        async with session:
            stmt = select(GitHubRepositoryBinding).where(
                GitHubRepositoryBinding.full_name == full_name
            )
            result = await session.execute(stmt)
            binding = result.scalar_one_or_none()
            return _serialize_binding(binding) if binding else None

    async def get_serialized_binding_by_repository_id(
        self,
        repository_id: int,
    ) -> dict[str, Any] | None:
        session = await get_async_session()
        async with session:
            stmt = select(GitHubRepositoryBinding).where(
                GitHubRepositoryBinding.repository_id == repository_id
            )
            result = await session.execute(stmt)
            binding = result.scalar_one_or_none()
            return _serialize_binding(binding) if binding else None

    async def update_binding(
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
        session = await get_async_session()
        async with session:
            stmt = select(GitHubRepositoryBinding).where(
                GitHubRepositoryBinding.repository_id == repository_id
            )
            result = await session.execute(stmt)
            binding = result.scalar_one_or_none()
            if binding is None:
                raise KeyError(f"GitHub repository '{repository_id}' is not synced.")

            binding.enabled = enabled
            binding.agent_name = agent_name.strip()
            binding.trigger_label = trigger_label.strip() or DEFAULT_TRIGGER_LABEL
            binding.mention_triggers_json = _json_list(mention_triggers or list(DEFAULT_MENTION_TRIGGERS))
            binding.notify_platform = notify_platform.strip()
            binding.notify_external_id = notify_external_id.strip()
            binding.notify_channel_id = notify_channel_id.strip()
            binding.issue_label_enabled = bool(issue_label_enabled)
            binding.issue_comment_enabled = bool(issue_comment_enabled)
            binding.pr_review_comment_enabled = bool(pr_review_comment_enabled)
            if allowed_author_associations is not None:
                associations = {value.strip().upper() for value in allowed_author_associations}
                invalid = sorted(associations - GITHUB_AUTHOR_ASSOCIATIONS)
                if invalid:
                    raise ValueError(f"Unknown GitHub author association(s): {', '.join(invalid)}")
                binding.allowed_author_associations_json = _json_list(sorted(associations))
            if close_issue_on_merge is not None:
                binding.close_issue_on_merge = close_issue_on_merge
            binding.repository_instructions = repository_instructions.strip()
            binding.provider_name = provider_name.strip()
            binding.model_name = model_name.strip()
            binding.context_compact_threshold = _context_compact_threshold(
                context_compact_threshold, strict=True
            )
            normalized_allowed_tools = load_allowed_tools(
                _json_list(allowed_tools or [])
            )
            binding.tool_policy_mode = _tool_policy_mode(
                tool_policy_mode,
                normalized_allowed_tools,
            )
            binding.allowed_tools_json = _json_list(
                normalized_allowed_tools if binding.tool_policy_mode == "custom" else []
            )
            binding.allowed_skills_json = _json_list(
                load_allowed_skills(_json_list(allowed_skills or []))
            )
            binding.branch_prefix = branch_prefix.strip() or "k41"
            normalized_backend = (workspace_backend or "local").strip().lower()
            if normalized_backend not in ("local", "daytona", "modal", "instabox"):
                normalized_backend = "local"
            binding.workspace_backend = normalized_backend
            await session.commit()
            await session.refresh(binding)
            return _serialize_binding(binding)

    async def mark_delivery_seen(
        self,
        delivery_id: str,
        *,
        event: str,
        action: str,
        repository_full_name: str,
        payload: dict[str, Any] | None = None,
        subject_number: int = 0,
    ) -> bool:
        session = await get_async_session()
        async with session:
            insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
            stmt = (
                insert(GitHubWebhookDelivery)
                .values(
                    delivery_id=delivery_id,
                    event=event,
                    action=action,
                    repository_full_name=repository_full_name,
                    payload_json=json.dumps(payload) if payload is not None else None,
                    subject_number=subject_number,
                    available_at=utcnow() if payload is not None else None,
                )
                .on_conflict_do_nothing(index_elements=["delivery_id"])
            )
            result = await session.execute(stmt)
            await session.commit()
            return result.rowcount == 1

    async def ready_deliveries(
        self, *, limit: int, active: set[str], claim_cutoff: datetime | None = None,
    ) -> list[GitHubWebhookDelivery]:
        delivery = GitHubWebhookDelivery
        ranked = select(
            delivery.id,
            func.row_number().over(
                partition_by=(delivery.repository_full_name, delivery.subject_number),
                order_by=delivery.id,
            ).label("position"),
        ).where(delivery.payload_json.is_not(None), delivery.available_at.is_not(None)).subquery()
        stmt = (
            select(delivery).join(ranked, delivery.id == ranked.c.id)
            .where(
                ranked.c.position == 1, delivery.available_at <= utcnow(),
                delivery.lease_token.is_(None), delivery.delivery_id.not_in(active),
            )
            .order_by(delivery.id).limit(limit)
        )
        if claim_cutoff is not None:
            claim = GitHubIssueTaskClaim
            blocked = select(claim.id).where(
                claim.repository_full_name == delivery.blocked_repository_full_name,
                claim.issue_number == delivery.blocked_issue_number,
                claim.claimed_at >= claim_cutoff,
            ).exists()
            stmt = stmt.where(~blocked)
        session = await get_async_session()
        async with session:
            return list((await session.scalars(stmt)).all())

    async def claim_delivery(self, delivery_id: str, token: str, *, lease_seconds: int) -> GitHubWebhookDelivery | None:
        delivery = GitHubWebhookDelivery
        now = utcnow()
        async with await get_async_session() as session:
            claimed = await session.scalar(update(delivery).where(
                delivery.delivery_id == delivery_id, delivery.payload_json.is_not(None),
                delivery.available_at <= now, delivery.lease_token.is_(None),
            ).values(lease_token=token, lease_until=now + timedelta(seconds=lease_seconds)).returning(delivery))
            await session.commit()
            return claimed

    async def renew_delivery_leases(self, tokens: set[str], *, lease_seconds: int) -> None:
        if not tokens:
            return
        delivery = GitHubWebhookDelivery
        now = utcnow()
        async with await get_async_session() as session:
            renewed = await session.scalars(update(delivery).where(
                delivery.lease_token.in_(tokens), delivery.lease_until > now,
            ).values(lease_until=now + timedelta(seconds=lease_seconds)).returning(delivery.lease_token))
            await session.execute(update(GitHubIssueTaskClaim).where(
                GitHubIssueTaskClaim.delivery_id.in_(renewed.all()),
            ).values(claimed_at=now))
            await session.commit()

    async def finish_delivery(self, delivery_id: str, token: str, *, keep: bool) -> None:
        delivery = GitHubWebhookDelivery
        stmt = (
            update(delivery).values(
                payload_json=None, available_at=None, received_at=utcnow(),
                lease_token=None, lease_until=None, last_error=None,
            )
            if keep else delete(delivery)
        )
        session = await get_async_session()
        async with session:
            await session.execute(stmt.where(*_owned_delivery(delivery_id, token), delivery.task_id.is_(None)))
            await session.commit()

    async def forget_delivery_marker(self, delivery_id: str) -> None:
        delivery = GitHubWebhookDelivery
        session = await get_async_session()
        async with session:
            await session.execute(delete(delivery).where(delivery.delivery_id == delivery_id, delivery.payload_json.is_(None)))
            await session.commit()

    async def defer_delivery(
        self, delivery_id: str, token: str, *, seconds: int, error: str | None = None,
        blocked_by: tuple[str, int] | None = None,
    ) -> None:
        delivery = GitHubWebhookDelivery
        stmt = update(delivery).where(*_owned_delivery(delivery_id, token), delivery.task_id.is_(None))
        repository, number = blocked_by or (None, None)
        stmt = stmt.values(
            available_at=utcnow() + timedelta(seconds=seconds),
            blocked_repository_full_name=repository,
            blocked_issue_number=number,
            lease_token=None,
            lease_until=None,
        )
        if error:
            stmt = stmt.values(attempts=delivery.attempts + 1, last_error=error)
        session = await get_async_session()
        async with session:
            await session.execute(stmt)
            await session.commit()

    async def fail_delivery(self, delivery_id: str, token: str, *, error: str) -> None:
        delivery = GitHubWebhookDelivery
        async with await get_async_session() as session:
            await session.execute(update(delivery).where(
                *_owned_delivery(delivery_id, token), delivery.task_id.is_(None),
            ).values(
                available_at=None, failed_at=utcnow(), attempts=delivery.attempts + 1,
                last_error=error, lease_token=None, lease_until=None,
            ))
            await session.commit()

    async def mark_delivery_publishing(self, delivery_id: str, token: str) -> bool:
        delivery = GitHubWebhookDelivery
        async with await get_async_session() as session:
            result = await session.execute(update(delivery).where(
                *_owned_delivery(delivery_id, token), delivery.task_id.is_not(None),
            ).values(publishing=True))
            await session.commit()
            return result.rowcount == 1

    async def settle_delivery_task(self, delivery_id: str, token: str, *, error: str | None) -> None:
        delivery = GitHubWebhookDelivery
        async with await get_async_session() as session:
            await session.execute(update(delivery).where(
                *_owned_delivery(delivery_id, token), delivery.task_id.is_not(None),
            ).values(**_settled_delivery_values(error)))
            await session.commit()

    async def owned_delivery_task_ids(self, task_ids: list[str] | set[str]) -> set[str]:
        if not task_ids:
            return set()
        delivery = GitHubWebhookDelivery
        now = utcnow()
        async with await get_async_session() as session:
            rows = await session.scalars(select(delivery.task_id).where(
                delivery.task_id.in_(task_ids),
                delivery.lease_token.is_not(None),
                delivery.lease_until > now,
            ))
            return {task_id for task_id in rows.all() if task_id}

    async def delivery_owns_task(self, delivery_id: str, token: str) -> bool:
        delivery = GitHubWebhookDelivery
        async with await get_async_session() as session:
            row = await session.scalar(select(delivery.id).where(
                *_owned_delivery(delivery_id, token), delivery.task_id.is_not(None),
            ))
            return row is not None

    async def recover_expired_deliveries(self) -> list[dict[str, Any]]:
        from agent.modules.agent_runtime import BackgroundTaskRecord

        delivery = GitHubWebhookDelivery
        task = BackgroundTaskRecord
        now = utcnow()
        recovered_tasks: list[dict[str, Any]] = []
        async with await get_async_session() as session:
            expired = (await session.execute(select(delivery.id, delivery.lease_token, delivery.task_id).where(
                delivery.lease_token.is_not(None),
                delivery.lease_until <= now,
            ))).all()
            for delivery_id, token, task_id in expired:
                released = await session.execute(update(delivery).where(
                    delivery.id == delivery_id, delivery.lease_token == token, delivery.lease_until <= now,
                ).values(lease_token=None, lease_until=None))
                if released.rowcount != 1:
                    continue
                await session.execute(delete(GitHubIssueTaskClaim).where(GitHubIssueTaskClaim.delivery_id == token))
                if task_id:
                    error = "GitHub automation task was interrupted by a server restart or lost worker."
                    updated_task = await session.execute(update(task).where(
                        task.task_id == task_id, task.status.in_(("pending", "running", "waiting")),
                    ).values(status="failed", error=error, completed_at=now))
                    row = (await session.execute(select(task.status, task.error).where(task.task_id == task_id))).one_or_none()
                    if row and row.status == "completed":
                        error = None
                    elif row and row.error:
                        error = row.error
                    if updated_task.rowcount == 1:
                        recovered_tasks.append({
                            "task_id": task_id,
                            "error": error or "GitHub automation task was interrupted.",
                            "completed_at": now.timestamp(),
                        })
                    await session.execute(update(delivery).where(delivery.id == delivery_id).values(
                        **_settled_delivery_values(error),
                    ))
            await session.commit()
        return recovered_tasks

    async def list_failed_deliveries(self, *, limit: int) -> list[dict[str, Any]]:
        delivery = GitHubWebhookDelivery
        async with await get_async_session() as session:
            rows = await session.execute(select(
                delivery.delivery_id, delivery.event, delivery.action, delivery.repository_full_name,
                delivery.subject_number, delivery.task_id, delivery.attempts, delivery.failed_at,
                delivery.last_error, delivery.publishing,
            ).where(delivery.failed_at.is_not(None)).order_by(delivery.failed_at.desc(), delivery.id.desc()).limit(limit))
            deliveries: list[dict[str, Any]] = []
            for row in rows.mappings():
                item = dict(row)
                failed_at = item.get("failed_at")
                if isinstance(failed_at, datetime) and failed_at.tzinfo is None:
                    item["failed_at"] = failed_at.replace(tzinfo=timezone.utc)
                deliveries.append(item)
            return deliveries

    async def retry_failed_delivery(self, delivery_id: str) -> bool:
        delivery = GitHubWebhookDelivery
        async with await get_async_session() as session:
            result = await session.execute(update(delivery).where(
                delivery.delivery_id == delivery_id, delivery.failed_at.is_not(None), delivery.payload_json.is_not(None),
            ).values(
                available_at=utcnow(), failed_at=None, last_error=None, attempts=0,
                blocked_repository_full_name=None, blocked_issue_number=None, task_id=None, publishing=False,
            ))
            await session.commit()
            return result.rowcount == 1

    async def prune_deliveries(self, *, max_age: timedelta) -> None:
        delivery = GitHubWebhookDelivery
        cutoff = utcnow() - max_age
        session = await get_async_session()
        async with session:
            await session.execute(delete(delivery).where(
                (delivery.payload_json.is_(None) & (delivery.received_at < cutoff)) | (delivery.failed_at < cutoff),
            ))
            await session.commit()

    async def try_claim_issue_task(
        self,
        repository_full_name: str,
        issue_number: int,
        *,
        delivery_id: str,
        action: str,
        ttl_seconds: int,
        webhook_delivery_id: str = "",
    ) -> bool:
        """Claim the right to submit a task for an issue or pull request.

        Returns True for the first claim (or when the previous claim is older
        than ``ttl_seconds``), and False when a fresh claim already exists.
        This collapses duplicate triggers such as the ``issues/opened`` +
        ``issues/labeled`` delivery pair GitHub sends for a newly created
        labeled issue.
        """
        now = utcnow()
        cutoff = now - timedelta(seconds=max(0, int(ttl_seconds)))
        session = await get_async_session()
        async with session:
            if webhook_delivery_id and not await lock_webhook_delivery(session, webhook_delivery_id, delivery_id):
                return False
            takeover = (
                update(GitHubIssueTaskClaim)
                .where(
                    GitHubIssueTaskClaim.repository_full_name == repository_full_name,
                    GitHubIssueTaskClaim.issue_number == issue_number,
                    GitHubIssueTaskClaim.claimed_at < cutoff,
                )
                .values(claimed_at=now, delivery_id=delivery_id, action=action)
            )
            result = await session.execute(takeover)
            if result.rowcount:
                await session.commit()
                return True

            session.add(
                GitHubIssueTaskClaim(
                    repository_full_name=repository_full_name,
                    issue_number=issue_number,
                    delivery_id=delivery_id,
                    action=action,
                    claimed_at=now,
                )
            )
            try:
                await session.commit()
                return True
            except IntegrityError:
                await session.rollback()
                return False

    async def release_issue_task_claim(
        self,
        repository_full_name: str,
        issue_number: int,
        *,
        delivery_id: str,
    ) -> None:
        """Release a claim only while it still belongs to this delivery."""
        session = await get_async_session()
        async with session:
            stmt = delete(GitHubIssueTaskClaim).where(
                GitHubIssueTaskClaim.repository_full_name == repository_full_name,
                GitHubIssueTaskClaim.issue_number == issue_number,
                GitHubIssueTaskClaim.delivery_id == delivery_id,
            )
            await session.execute(stmt)
            await session.commit()

    async def upsert_installation(self, installation: dict[str, Any]) -> None:
        session = await get_async_session()
        async with session:
            installation_id = int(installation.get("id") or installation.get("installation_id"))
            account = installation.get("account") or {}
            stmt = select(GitHubInstallation).where(
                GitHubInstallation.installation_id == installation_id
            )
            result = await session.execute(stmt)
            row = result.scalar_one_or_none()
            if row is None:
                row = GitHubInstallation(installation_id=installation_id)
                session.add(row)

            row.account_login = str(account.get("login") or "")
            row.account_type = str(account.get("type") or "")
            row.repository_selection = str(installation.get("repository_selection") or "")
            await session.commit()

    async def remove_unlisted_installations(self, installation_ids: set[int]) -> None:
        session = await get_async_session()
        async with session:
            await session.execute(update(GitHubRepositoryBinding).where(
                GitHubRepositoryBinding.installation_id.not_in(installation_ids),
                GitHubRepositoryBinding.enabled.is_(True),
            ).values(enabled=False))
            await session.execute(delete(GitHubInstallation).where(GitHubInstallation.installation_id.not_in(installation_ids)))
            await session.commit()

    async def disable_installation(self, installation_id: int, *, removed: bool = False) -> None:
        session = await get_async_session()
        async with session:
            await session.execute(update(GitHubRepositoryBinding).where(
                GitHubRepositoryBinding.installation_id == installation_id,
                GitHubRepositoryBinding.enabled.is_(True),
            ).values(enabled=False))
            if removed:
                await session.execute(delete(GitHubInstallation).where(GitHubInstallation.installation_id == installation_id))
            await session.commit()

    async def disable_repositories(
        self, installation_id: int, *, removed_ids: set[int] | None = None, listed_ids: set[int] | None = None,
    ) -> None:
        binding = GitHubRepositoryBinding
        stmt = update(binding).where(binding.installation_id == installation_id, binding.enabled.is_(True))
        if removed_ids is not None:
            stmt = stmt.where(binding.repository_id.in_(removed_ids))
        if listed_ids is not None:
            stmt = stmt.where(binding.repository_id.not_in(listed_ids))
        session = await get_async_session()
        async with session:
            await session.execute(stmt.values(enabled=False))
            await session.commit()

    async def upsert_repository(
        self,
        repository: dict[str, Any],
        *,
        installation_id: int,
        default_agent: str,
        default_trigger_label: str,
        default_mention_triggers: tuple[str, ...],
    ) -> None:
        session = await get_async_session()
        async with session:
            repository_id = int(repository["id"])
            owner = repository.get("owner") or {}
            stmt = select(GitHubRepositoryBinding).where(
                GitHubRepositoryBinding.repository_id == repository_id
            )
            result = await session.execute(stmt)
            binding = result.scalar_one_or_none()
            if binding is None:
                binding = GitHubRepositoryBinding(
                    repository_id=repository_id,
                    enabled=False,
                    agent_name=default_agent,
                    trigger_label=default_trigger_label,
                    mention_triggers_json=_json_list(default_mention_triggers),
                    branch_prefix="k41",
                )
                session.add(binding)

            full_name = str(repository["full_name"])
            binding.installation_id = int(installation_id)
            binding.full_name = full_name
            binding.account_login = str(owner.get("login") or full_name.split("/", 1)[0])
            binding.private = bool(repository.get("private", False))
            binding.default_branch = str(repository.get("default_branch") or "main")
            binding.last_synced_at = utcnow()
            await session.commit()


def get_github_repository_store() -> GitHubRepositoryStore:
    """Return the GitHub repository store owned by the active container."""
    from agent.bootstrap.container import require_active_container

    return require_active_container().github_repository_store


def _owned_delivery(delivery_id: str, token: str) -> tuple:
    delivery = GitHubWebhookDelivery
    return delivery.delivery_id == delivery_id, delivery.lease_token == token, delivery.lease_until > utcnow()


def _settled_delivery_values(error: str | None) -> dict[str, Any]:
    now = utcnow()
    values = {"lease_token": None, "lease_until": None, "available_at": None}
    if error is None:
        return {**values, "payload_json": None, "received_at": now, "last_error": None, "publishing": False}
    return {
        **values, "failed_at": now, "last_error": error[:2000],
        "attempts": GitHubWebhookDelivery.attempts + 1,
    }


async def lock_webhook_delivery(session, delivery_id: str, token: str, *, task_id: str | None = None) -> bool:
    delivery = GitHubWebhookDelivery
    result = await session.execute(update(delivery).where(
        *_owned_delivery(delivery_id, token), delivery.task_id == task_id,
    ).values(lease_until=delivery.lease_until))
    return result.rowcount == 1


async def consume_webhook_delivery(session, delivery_id: str, token: str, task_id: str) -> None:
    """Record submission in the same transaction as the background task."""
    delivery = GitHubWebhookDelivery
    result = await session.execute(update(delivery).where(
        *_owned_delivery(delivery_id, token), delivery.available_at.is_not(None), delivery.task_id.is_(None),
    ).values(task_id=task_id, available_at=None, blocked_repository_full_name=None, blocked_issue_number=None))
    if result.rowcount != 1:
        raise RuntimeError("GitHub webhook delivery is no longer pending.")


__all__ = [
    "GitHubRepositoryStore",
    "consume_webhook_delivery",
    "get_github_repository_store",
    "load_allowed_skills",
    "load_allowed_tools",
    "load_mention_triggers",
]
