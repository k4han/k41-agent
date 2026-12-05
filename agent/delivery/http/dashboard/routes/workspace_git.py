"""Git operations on the persisted checkout of a dashboard conversation."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import logging
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Annotated, Literal
from urllib.parse import quote

import anyio
import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from agent.delivery.http.dashboard.routes.helpers.workspace import workspace_http_error
from agent.modules.agent_runtime import get_active_session_registry
from agent.modules.conversations import ConversationThread, THREAD_KIND_USER
from agent.modules.github import get_github_automation_service
from agent.modules.projects import ProjectWorkspaceError, get_project_workspace_service, source_key, transition_state
from agent.modules.workspaces import (
    GitCommitAttribution,
    GitRemoteState,
    GitState,
    ThreadWorkspace,
    WorkspaceBinding,
    WorkspaceGit,
    WorkspaceGitError,
    WorkspaceRef,
    WorkspaceUnavailableError,
    get_git_commit_preferences,
    github_repository,
    is_no_workspace,
    mirror_state,
    provider_read_error,
    thread_storage_key,
    transition_active,
    workspace_is_running,
)
from agent.shared.infrastructure.db.session import get_async_session
from agent.shared.thread_ids import resolve_thread_id

router = APIRouter(prefix="/dashboard-api/workspace/git")
logger = logging.getLogger(__name__)

RequiredText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096, pattern=r"^[^\x00]+$")]
OptionalText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4096, pattern=r"^[^\x00]*$")]


class GitAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: Annotated[RequiredText, Field(max_length=512)]
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    remote: OptionalText = ""


class GitStage(GitAction):
    action: Literal["stage", "unstage"]
    paths: list[Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"^[^\x00]+$")]] = Field(min_length=1, max_length=500)


class GitSimpleAction(GitAction):
    action: Literal["init", "stage_all", "unstage_all", "fetch", "pull", "push"]


class GitBranch(GitAction):
    action: Literal["branch"]
    branch: RequiredText


class GitSwitchBranch(GitAction):
    action: Literal["switch_branch"]
    branch: RequiredText
    track: bool = False


class GitAddRemote(GitAction):
    action: Literal["add_remote"]
    url: RequiredText


class GitCreateRepository(GitAction):
    action: Literal["create_repo"]
    installation_id: int = Field(gt=0)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")]
    visibility: Literal["private", "public"]


class GitCommit(GitAction):
    action: Literal["commit"]
    message: RequiredText
    author_name: OptionalText = ""
    author_email: OptionalText = ""
    attribution: GitCommitAttribution | None = None


class GitPullRequest(GitAction):
    action: Literal["create_pr"]
    base: OptionalText = ""
    title: OptionalText = ""
    body: OptionalText = ""


GitActionBody = Annotated[
    GitStage | GitSimpleAction | GitBranch | GitSwitchBranch | GitAddRemote | GitCreateRepository | GitCommit | GitPullRequest,
    Field(discriminator="action"),
]


@dataclass
class ThreadCheckout:
    thread_id: str
    ref: WorkspaceRef
    generation: str
    owner: int
    binding: WorkspaceBinding | None = None
    rows: list[ThreadWorkspace] = field(default_factory=list)
    read_only_reason: str = ""
    runtime_ready: bool = True

    @property
    def identity(self) -> str:
        return f"{self.thread_id}:{self.owner}:{source_key(self.ref)}:{self.generation}"


async def _checkout(thread_id: str) -> ThreadCheckout | None:
    thread_id = resolve_thread_id(thread_id)
    projects = get_project_workspace_service()
    async with await get_async_session() as session:
        exists = await session.scalar(select(ConversationThread.id).where(
            ConversationThread.thread_id == thread_id, ConversationThread.kind == THREAD_KIND_USER,
            ConversationThread.deleted_at.is_(None),
        ))
    if exists is None:
        return None
    binding = await projects.resolve_thread(thread_id)
    if binding:
        if is_no_workspace(binding.execution):
            return None
        project, workspace, runtime = await projects.rows(binding.project_id, binding.project_workspace_id)
        if runtime.generation != binding.runtime_generation:
            raise ProjectWorkspaceError("Execution runtime changed. Reload Git status.", "stale_runtime")
        reason = ""
        if project.migration_status != "ready":
            reason = "Choose the main workspace before making Git changes."
        elif workspace.persistence_status == "error":
            reason = "Retry saving this workspace before making Git changes."
        moving = workspace.id in projects.switcher.switching or transition_active(transition_state(runtime))
        return ThreadCheckout(thread_id, binding.execution, str(runtime.generation), workspace.id,
                              binding=binding, read_only_reason=reason, runtime_ready=runtime.status == "ready" and not moving)
    try:
        rows, _ = await projects.host_mirrors.thread_status(thread_id)
    except KeyError:
        return None
    ref = projects.host_mirrors.thread_ref(rows[0])
    if is_no_workspace(ref):
        return None
    state = mirror_state(rows[0])
    owner = -int(thread_storage_key(rows))
    ready = owner not in projects.switcher.switching and not transition_active(state.get("transition"))
    return ThreadCheckout(thread_id, ref, state.get("generation") or source_key(ref), owner, rows=rows, runtime_ready=ready)


async def _workspace_keys(checkout: ThreadCheckout) -> tuple[str, ...]:
    if not (binding := checkout.binding):
        return (source_key(checkout.ref),)
    return await get_project_workspace_service().chat_workspace_source_keys(SimpleNamespace(
        thread_id=checkout.thread_id, project_id=binding.project_id,
        project_workspace_id=binding.project_workspace_id, runtime_generation=binding.runtime_generation,
    ))


async def _app_binding(checkout: ThreadCheckout, repository: str):
    if not repository:
        return None
    github = get_github_automation_service()
    if not github.settings.enabled:
        return None
    repository_id = await github.store.workspace_repository_id(await _workspace_keys(checkout))
    if repository_id is None:
        return None
    candidate = await github.store.get_binding_by_repository_id(repository_id)
    # The binding's enabled flag controls webhook automation. Manual actions require the integration and a matching link.
    return candidate if candidate and candidate.full_name.casefold() == repository.casefold() else None


def _initial_revision(checkout: ThreadCheckout) -> str:
    return sha256(f"{checkout.identity}\0no-git-repository".encode()).hexdigest()


def _empty_status(reason: str = "", *, checkout: ThreadCheckout | None = None) -> dict:
    payload = {"is_git_repo": False, "work_pending": False, "read_only_reason": reason}
    if checkout and not reason:
        payload.update(can_init=True, revision=_initial_revision(checkout), data_source="live")
    return payload


def _compare_url(repository: str, base: str, head: str) -> str:
    if not repository or not base or not head or base == head:
        return ""
    comparison = f"{quote(base, safe='')}...{quote(head, safe='')}"
    return f"https://github.com/{repository}/compare/{comparison}?quick_pull=1"


def _status_payload(checkout: ThreadCheckout, state: GitState, app, *, saved: bool = False,
                    checked: GitRemoteState | None = None) -> dict:
    if checked is not None:
        default_branch = checked.default_branch if checked.heads else ""
    else:
        default_branch = state.default_branch
        if not default_branch and app and app.default_branch in state.remote_branches:
            default_branch = app.default_branch
    remote_head = checked.heads.get(state.branch) if checked is not None else (
        state.tracking_heads.get(state.branch) if state.same_destination else None
    )
    published = bool(state.head and remote_head == state.head)
    feature_branch = bool(state.branch and state.branch != default_branch)
    repository = github_repository(state.remote_url)
    attribution, bot_coauthor = get_git_commit_preferences()
    return {
        "is_git_repo": True, "data_source": "saved" if saved else "live",
        "read_only_reason": "Restore the live workspace to make Git changes." if saved else checkout.read_only_reason or state.read_only_reason,
        "revision": state.revision(checkout.identity),
        "branch": state.branch, "head": state.head, "upstream": state.upstream,
        "ahead": state.ahead, "behind": state.behind,
        "staged_count": sum(change.staged for change in state.changes.values()),
        "unstaged_count": sum(change.unstaged for change in state.changes.values()),
        "work_pending": bool(state.changes or state.pending_push or state.pr_candidate),
        "remote_names": state.remote_names, "remote": state.remote,
        "can_commit": feature_branch, "can_push": bool(feature_branch and state.head and state.remote_url),
        "can_fetch": bool(state.fetch_url), "can_pull": state.can_pull,
        "local_branches": sorted(state.local_heads), "tracking_branches": sorted(state.tracking_heads),
        "remote_branches": sorted(checked.heads) if checked else state.remote_branches,
        "default_branch": default_branch, "author_configured": state.author_configured,
        "commit_attribution": attribution, "bot_coauthor": bot_coauthor,
        "pr_mode": "app" if app else "browser" if repository else "", "repository": repository,
        "github_app_available": bool(repository and not saved and get_github_automation_service().settings.is_configured),
        "compare_url": _compare_url(repository, default_branch, state.branch) if published and not app else "",
        "published": published,
    }


async def _saved_status(checkout: ThreadCheckout) -> dict:
    projects = get_project_workspace_service()
    binding = checkout.binding
    reason = "Restore the live workspace to make Git changes."
    try:
        view = (projects.saved_view(binding.project_id, binding.project_workspace_id) if binding
                else projects.host_mirrors.saved_thread_view(checkout.thread_id))
        async with view as saved:
            if not (Path(saved.locator) / ".git").exists():
                return _empty_status(reason)
            state = await (await WorkspaceGit.open(saved)).status()
            return _status_payload(checkout, state, None, saved=True) if state else _empty_status(reason)
    except (KeyError, WorkspaceUnavailableError):
        return _empty_status(reason)


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, WorkspaceGitError):
        return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})
    if isinstance(exc, httpx.HTTPError):
        return HTTPException(502, detail={"code": "github_request_failed", "message": "GitHub denied the request or is unavailable. Check the repository connection and permissions."})
    return workspace_http_error(exc)


@router.get("/status")
async def git_status(thread_id: str = Query(min_length=1, max_length=512), remote: str = Query(default="", max_length=512),
                     check_remote: bool = False) -> dict:
    try:
        checkout = await _checkout(thread_id)
        if not checkout:
            return _empty_status()
        if not checkout.runtime_ready or not await workspace_is_running(checkout.ref):
            return await _saved_status(checkout)
        try:
            git = await WorkspaceGit.open(checkout.ref)
            state = await git.status(remote)
        except Exception as exc:
            normalized = await provider_read_error(checkout.ref, exc)
            if isinstance(normalized, (WorkspaceUnavailableError, TimeoutError, ConnectionError)) or (
                isinstance(exc, WorkspaceGitError) and exc.code == "git_unavailable"
            ):
                return await _saved_status(checkout)
            raise normalized
        app = await _app_binding(checkout, github_repository(state.remote_url)) if state else None
        checked = None
        if check_remote and state and state.remote_url:
            github = get_github_automation_service()
            token = await github.client.get_repository_read_token(app.installation_id, app.repository_id) if app else ""
            destination = await git.destination(state, token)
            checked = await destination.refs()
        current = await _checkout(thread_id)
        if not current or not current.runtime_ready or current.identity != checkout.identity:
            raise ProjectWorkspaceError("Execution runtime changed. Reload Git status.", "stale_runtime")
        if state is None:
            return _empty_status(current.read_only_reason, checkout=current)
        return _status_payload(current, state, app, checked=checked)
    except Exception as exc:
        raise _http_error(exc) from exc


def _creation_owner(installation: dict) -> tuple[str, str, str] | None:
    account = installation.get("account") or {}
    login, account_type = account.get("login", ""), account.get("type", "")
    if (installation.get("suspended_at") or account_type not in {"User", "Organization"}
            or not re.fullmatch(r"[A-Za-z0-9_-]+", login)):
        return None
    permissions = installation.get("permissions") or {}
    for permission in ("repository_creation", "administration"):
        if permissions.get(permission) == "write":
            return login, account_type, permission
    return None


@router.get("/github-owners")
async def git_github_owners(thread_id: str = Query(min_length=1, max_length=512)) -> dict:
    try:
        checkout = await _checkout(thread_id)
        if not checkout:
            raise WorkspaceGitError("This conversation has no Git workspace.", "git_unavailable", 404)
        github = get_github_automation_service()
        if not github.settings.is_configured:
            return {"owners": [], "reason": "Set up the GitHub App to create a repository."}
        owners = []
        for installation in await github.client.list_installations():
            if owner := _creation_owner(installation):
                login, account_type, _ = owner
                owners.append({"installation_id": int(installation["id"]), "login": login, "account_type": account_type})
        return {"owners": sorted(owners, key=lambda item: item["login"].casefold()),
                "reason": "" if owners else "Install the GitHub App on the owner account and grant it Repository creation write access."}
    except Exception as exc:
        raise _http_error(exc) from exc


async def _link_github_remote(checkout: ThreadCheckout, github, full_name: str, *, created: dict | None = None,
                              installation_id: int | None = None) -> None:
    installation = await github.client.get_repository_installation(full_name)
    active_id = int(installation["id"])
    if installation.get("suspended_at") or (installation_id and active_id != installation_id):
        raise WorkspaceGitError("The GitHub App installation does not have access to this repository.", "github_access_required", 403)
    repository = created or await github.client.get_installation_repository(active_id, full_name)
    if repository["full_name"].casefold() != full_name.casefold():
        raise WorkspaceGitError("The GitHub repository changed. Check the remote URL.", "stale_git_remote", 409)
    keys = await _workspace_keys(checkout)
    if not keys:
        raise WorkspaceGitError("The workspace connection changed. Reload Git status.", "stale_git_status", 409)
    repository_id = int(repository["id"])
    existing = await github.store.workspace_repository_id(keys)
    if existing is not None and existing != repository_id:
        raise WorkspaceGitError("This workspace already has a different GitHub App connection.", "github_connection_exists", 409)
    await github.store.upsert_installation(installation)
    settings = github.settings
    await github.store.upsert_repository(repository, installation_id=active_id, default_agent=settings.default_agent,
                                         default_trigger_label=settings.trigger_label, default_mention_triggers=settings.mention_triggers)
    await github.store.link_workspace(keys[0], repository_id)


async def _add_remote(checkout: ThreadCheckout, git: WorkspaceGit, state: GitState, action: GitAddRemote) -> dict:
    await git.add_origin(state, action.url)
    result = {"remote": "origin"}
    repository = github_repository(action.url)
    github = get_github_automation_service()
    if repository and github.settings.is_configured:
        try:
            await _link_github_remote(checkout, github, repository)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {403, 404}:
                result["warning"] = "Remote connected. Git will use workspace credentials until the GitHub App has repository access."
            else:
                result["warning"] = "Remote connected. Try connecting the repository again to link the GitHub App."
        except Exception:
            logger.warning("GitHub App connection could not be saved after adding a Git remote.")
            result["warning"] = "Remote connected. Try connecting the repository again to link the GitHub App."
    return result


async def _create_remote(checkout: ThreadCheckout, git: WorkspaceGit, state: GitState, action: GitCreateRepository) -> dict:
    if state.remote_names:
        raise WorkspaceGitError("This workspace already has a Git remote.", "git_remote_exists", 409)
    if action.name in {".", ".."}:
        raise WorkspaceGitError("Enter a valid repository name.", "invalid_github_repository")
    github = get_github_automation_service()
    if not github.settings.is_configured:
        raise WorkspaceGitError("Set up the GitHub App to create a repository.", "github_access_required", 403)
    keys = await _workspace_keys(checkout)
    if not keys or await github.store.workspace_repository_id(keys) is not None:
        raise WorkspaceGitError("This workspace already has a GitHub App connection or has changed. Reload Git status.", "github_connection_exists", 409)
    try:
        installation = await github.client.get_installation(action.installation_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in {401, 403, 404}:
            raise WorkspaceGitError("Select an active GitHub App installation with permission to create repositories.", "github_access_required", 403) from exc
        raise
    owner = _creation_owner(installation)
    if not owner or int(installation["id"]) != action.installation_id:
        raise WorkspaceGitError("The GitHub App installation needs Repository creation write access.", "github_access_required", 403)
    login, account_type, permission = owner
    full_name = f"{login}/{action.name}"
    url = f"https://github.com/{full_name}"
    try:
        repository = await github.client.create_repository(installation_id=action.installation_id, owner=login,
                                                            account_type=account_type, name=action.name,
                                                            private=action.visibility == "private", permission=permission)
    except httpx.HTTPError as exc:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else 0
        if status == 422:
            raise WorkspaceGitError("GitHub rejected the repository name or visibility. Check whether the repository already exists.", "github_repository_rejected", 409) from exc
        if status in {401, 403, 404}:
            raise WorkspaceGitError("GitHub denied repository creation. Check the App permissions and the owner's repository policy.", "github_access_required", 403) from exc
        raise WorkspaceGitError(f"GitHub did not confirm creation of {full_name}. Check GitHub and use Connect repository if it exists.", "github_creation_unconfirmed", 502) from exc
    if (str(repository.get("full_name", "")).casefold() != full_name.casefold()
            or repository.get("private") is not (action.visibility == "private")
            or repository.get("visibility", action.visibility) != action.visibility):
        raise WorkspaceGitError(f"GitHub returned an unexpected owner, name or visibility for {full_name}. Check the repository on GitHub.", "github_creation_unconfirmed", 502)
    result = {"repository_created": True, "repository": full_name, "url": url, "visibility": action.visibility}
    try:
        await git.add_origin(state, url + ".git")
    except Exception:
        logger.warning("GitHub repository created but its remote could not be added to the workspace.")
        return {**result, "warning": "Repository created. Use Connect repository to add its Git remote."}
    result["remote"] = "origin"
    try:
        await _link_github_remote(checkout, github, full_name, created=repository, installation_id=action.installation_id)
    except Exception:
        logger.warning("GitHub repository created but its App connection could not be saved.")
        result["warning"] = "Repository created and remote added. Check the GitHub App's repository access, then connect it again."
    return result


@asynccontextmanager
async def _reserve_checkout(checkout: ThreadCheckout):
    projects = get_project_workspace_service()
    with projects.switcher.checkout_write(checkout.ref):
        # Git work is a user action on files a paused run already produced. Nothing
        # writes while the reservation is held, so a checkpoint waiting for a resume
        # must not block staging, committing or publishing those changes.
        if binding := checkout.binding:
            async with projects.mutation(binding.project_id, binding.project_workspace_id,
                                         generation=binding.runtime_generation, require_idle=True,
                                         allow_paused=True):
                yield
        else:
            async with projects.switcher.reserve_unbound_mutation(checkout.rows, checkout.ref, allow_paused=True):
                yield


async def _save_checkout(checkout: ThreadCheckout) -> dict | None:
    projects = get_project_workspace_service()
    try:
        if binding := checkout.binding:
            return await projects._checkpoint(binding.project_id, binding.project_workspace_id, binding.runtime_generation)
        if checkout.ref.backend != "local":
            return await projects.host_mirrors.checkpoint_thread(checkout.rows, checkout.ref)
    except Exception:
        logger.warning("Git operation completed with workspace changes pending checkpoint.")
        return {"saved": False, "message": "Retry saving the workspace. Git changes have already been applied."}
    return None


async def _publish(checkout: ThreadCheckout, git: WorkspaceGit, state: GitState, action: GitSimpleAction | GitPullRequest, app) -> dict:
    github = get_github_automation_service()
    repository = github_repository(state.remote_url)
    if not state.branch or not state.head:
        raise WorkspaceGitError("Create a branch and at least one commit before publishing.")
    if isinstance(action, GitPullRequest) and (not repository or (app and not action.title)):
        raise WorkspaceGitError("Select a GitHub remote and enter a pull request title when using the GitHub App.")
    token = await github.client.get_repository_publish_token(app.installation_id, app.repository_id) if app else ""
    destination = await git.destination(state, token)
    remote = await destination.refs()
    base = ""
    if isinstance(action, GitPullRequest):
        base = action.base or remote.default_branch
        if not base or base not in remote.heads or base == state.branch or remote.heads[base] == state.head:
            raise WorkspaceGitError("Select a different base branch with changes to compare.")
        if not app:
            if remote.heads.get(state.branch) != state.head:
                raise WorkspaceGitError("Push the current commit before opening GitHub.", "git_branch_not_published", 409)
            return {"url": _compare_url(repository, base, state.branch), "published": True}
    try:
        await destination.push(state, remote)
    except WorkspaceGitError as exc:
        if not app or exc.code != "git_workflow_permission":
            raise
        try:
            token = await github.client.get_repository_publish_token(app.installation_id, app.repository_id, workflows=True)
        except httpx.HTTPError:
            raise exc from None
        destination = await git.destination(state, token)
        remote = await destination.refs()
        await destination.push(state, remote)
    default_branch = remote.default_branch
    warning = ""
    if state.same_destination:
        if not remote.heads:
            try:
                default_branch = (await destination.refs()).default_branch
            except WorkspaceGitError:
                warning = "Branch pushed. Fetch to refresh the default branch."
        try:
            await git.record_push(state, default_branch)
        except Exception:
            logger.warning("Git push succeeded but branch tracking could not be updated.")
            warning = "Branch pushed. Fetch to refresh its tracking information."
    if action.action == "push":
        return {"published": True, "head": state.head, "branch": state.branch, "warning": warning,
                "default_branch": default_branch, "remote_branches": sorted({*remote.heads, state.branch}),
                "url": _compare_url(repository, default_branch, state.branch) if not app else ""}

    try:
        if not await _app_binding(checkout, repository):
            raise WorkspaceGitError("The GitHub connection changed.")
        existing = await github.client.find_open_pull_request(full_name=app.full_name, head=state.branch, base=base, token=token)
        pr = existing or await github.client.create_pull_request(
            installation_id=app.installation_id, full_name=app.full_name, head=state.branch, base=base,
            title=action.title, body=action.body, token=token,
        )
        number = int(pr["number"])
        if number <= 0:
            raise ValueError("Invalid pull request number.")
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise WorkspaceGitError(
            f"Branch {state.branch} is published. GitHub could not open the pull request. Retry creating the pull request.",
            "git_pr_failed", 502,
        ) from exc
    return {"url": f"https://github.com/{app.full_name}/pull/{number}", "number": number, "published": True, "warning": warning}


async def _apply_action(checkout: ThreadCheckout, action: GitActionBody) -> dict:
    current = await _checkout(action.thread_id)
    if not current or current.identity != checkout.identity or not await workspace_is_running(checkout.ref):
        raise ProjectWorkspaceError("Execution runtime changed. Reload Git status.", "stale_runtime")
    git = await WorkspaceGit.open(checkout.ref)
    state = await git.status(action.remote)
    if isinstance(action, GitSimpleAction) and action.action == "init" and state is None:
        if _initial_revision(checkout) == action.revision:
            await git.initialize()
            return {"branch": "main"}
    if not state or state.revision(checkout.identity) != action.revision:
        raise WorkspaceGitError("Git status changed. Review the current branch and staged files before retrying.", "stale_git_status", 409)
    if state.read_only_reason:
        raise WorkspaceGitError(state.read_only_reason, "git_read_only", 409)
    if isinstance(action, GitStage):
        await git.stage(state, action.paths, unstage=action.action == "unstage")
        return {}
    if action.action in {"stage_all", "unstage_all"}:
        await git.stage(state, None, unstage=action.action == "unstage_all")
        return {}
    if isinstance(action, GitBranch):
        await git.create_branch(action.branch)
        return {"branch": action.branch}
    if isinstance(action, GitSwitchBranch):
        await git.switch_branch(state, action.branch, track=action.track)
        return {"branch": action.branch}
    if isinstance(action, GitAddRemote):
        return await _add_remote(checkout, git, state, action)
    if isinstance(action, GitCreateRepository):
        return await _create_remote(checkout, git, state, action)
    if action.action in {"fetch", "pull"}:
        app = await _app_binding(checkout, github_repository(state.fetch_url))
        github = get_github_automation_service()
        token = await github.client.get_repository_read_token(app.installation_id, app.repository_id) if app else ""
        destination = await git.destination(state, token, fetch=True)
        if action.action == "pull":
            return {"head": await git.pull(state, destination)}
        await destination.fetch(state)
        return {}
    app = await _app_binding(checkout, github_repository(state.remote_url))
    if isinstance(action, GitCommit):
        if app and not state.default_branch and state.branch == app.default_branch:
            github = get_github_automation_service()
            token = await github.client.get_repository_read_token(app.installation_id, app.repository_id)
            remote = await (await git.destination(state, token)).refs()
            if remote.heads:
                state.default_branch = remote.default_branch or app.default_branch
        attribution, bot_coauthor = get_git_commit_preferences()
        if (action.attribution or attribution) != "user_and_bot":
            bot_coauthor = ""
        return {"head": await git.commit(state, action.message, action.author_name, action.author_email, bot_coauthor=bot_coauthor)}
    if action.action == "init":
        raise WorkspaceGitError("This workspace is already a Git repository.", "git_already_initialized", 409)
    return await _publish(checkout, git, state, action, app)


@router.post("/actions")
async def git_action(action: GitActionBody) -> dict:
    try:
        checkout = await _checkout(action.thread_id)
        if not checkout:
            raise WorkspaceGitError("This conversation has no Git workspace.", "git_unavailable", 404)
        if not checkout.runtime_ready or checkout.read_only_reason:
            raise WorkspaceGitError(checkout.read_only_reason or "The live workspace is busy or unavailable.", "git_workspace_unavailable", 409)
        async with _reserve_checkout(checkout):
            # Keep the reservation through any accepted Git command and its checkpoint.
            with anyio.CancelScope(shield=True):
                try:
                    result = await _apply_action(checkout, action)
                finally:
                    saved = await _save_checkout(checkout)
                    identity = {"thread_id": checkout.thread_id, "backend": checkout.ref.backend, "locator": checkout.ref.locator}
                    if checkout.binding:
                        identity["project_workspace_id"] = checkout.binding.project_workspace_id
                    get_active_session_registry().publish("workspace_files_changed", identity)
        return {**result, "persistence": saved}
    except Exception as exc:
        raise _http_error(exc) from exc
