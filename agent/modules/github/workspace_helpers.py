"""Prepare GitHub task workspaces and run backend-managed sandbox Git operations."""

from __future__ import annotations

import logging
import re
import shlex
from typing import TYPE_CHECKING

from agent.modules.github.workspace import git_push_args
from agent.modules.workspaces import WorkspaceRef, github_git_auth_args, workspace_ref_from_local_path

if TYPE_CHECKING:
    from agent.modules.github.client import GitHubAppClient
    from agent.modules.github.models import GitHubRepositoryBinding
    from agent.modules.github.workspace import GitHubWorkspaceManager

logger = logging.getLogger(__name__)


async def prepare_workspace_for_binding(
    binding: GitHubRepositoryBinding,
    *,
    workspace_manager: GitHubWorkspaceManager,
    client: GitHubAppClient,
    branch: str,
    default_branch: str | None = None,
    existing_branch: bool = False,
) -> WorkspaceRef:
    """Prepare a workspace based on the binding's backend choice.

    Local tasks use worktrees and remote tasks clone into their own sandbox.

    Existing PR tasks start from the head branch. New PR tasks start from the base branch.

    Returns a WorkspaceRef ready to be passed to BackgroundTaskManager.
    """
    backend = getattr(binding, "workspace_backend", "local") or "local"
    from agent.modules.workspaces import get_workspace_backend_registry

    if backend not in get_workspace_backend_registry().names():
        backend = "local"

    installation_id = int(getattr(binding, "installation_id", 0) or 0)
    repository_id = int(binding.repository_id)
    token = await client.get_repository_read_token(installation_id, repository_id)

    if backend == "local":
        workspace = await _prepare_local_workspace(
            binding=binding,
            workspace_manager=workspace_manager,
            token=token,
            branch=branch,
            default_branch=default_branch,
            existing_branch=existing_branch,
        )
    else:
        workspace = await _prepare_remote_workspace(
            binding=binding, backend=backend, token=token,
            branch=branch, default_branch=default_branch, existing_branch=existing_branch,
        )
        try:
            checkout_branch = branch if existing_branch else workspace.metadata["base_branch"]
            tracking_ref = f"refs/remotes/origin/{checkout_branch}"
            initial_commit = await _remote_git_output(
                workspace,
                shlex.join(["git", "checkout", "--quiet", "--detach", tracking_ref])
                + " && git rev-parse --verify HEAD",
            )
            if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", initial_commit):
                raise RuntimeError("Git did not return a starting commit for the task workspace.")
            workspace.metadata["initial_commit"] = initial_commit
        except BaseException:
            await discard_remote_workspace(workspace)
            raise
    workspace.metadata["workspace_kind"] = "github_task"
    workspace.metadata["repository_id"] = repository_id
    workspace.metadata["default_branch"] = str(getattr(binding, "default_branch", "main") or "main")
    return workspace


async def _prepare_local_workspace(
    *,
    binding: GitHubRepositoryBinding,
    workspace_manager: GitHubWorkspaceManager,
    token: str,
    branch: str,
    default_branch: str | None = None,
    existing_branch: bool = False,
) -> WorkspaceRef:
    """Clone repository to local filesystem and return WorkspaceRef."""
    if existing_branch:
        prepared = await workspace_manager.prepare_existing_branch(
            full_name=binding.full_name,
            branch=branch,
            base_branch=default_branch or binding.default_branch or "main",
            token=token,
        )
    else:
        prepared = await workspace_manager.prepare(
            full_name=binding.full_name,
            default_branch=default_branch or binding.default_branch or "main",
            branch=branch,
            token=token,
        )
    return workspace_ref_from_local_path(
        str(prepared.path),
        label=binding.full_name,
        metadata={
            "source": "github",
            "repository_full_name": binding.full_name,
            "installation_id": int(getattr(binding, "installation_id", 0) or 0),
            "branch": prepared.branch,
            "base_branch": prepared.base_branch,
            "initial_commit": prepared.initial_commit,
        },
    )


async def _prepare_remote_workspace(
    *,
    binding: GitHubRepositoryBinding,
    backend: str,
    token: str,
    branch: str,
    default_branch: str | None = None,
    existing_branch: bool = False,
) -> WorkspaceRef:
    """Clone repository inside a cloud sandbox and return WorkspaceRef."""
    from agent.modules.workspaces import (
        GitHubRepositorySelection,
        attach_github_repository_to_daytona_workspace,
        attach_github_repository_to_modal_workspace,
        attach_github_repository_to_sandbox_workspace,
        create_workspace_backend,
        get_workspace_backend_registry,
    )

    base_branch = default_branch or binding.default_branch or "main"
    selection = GitHubRepositorySelection(
        repository_id=int(getattr(binding, "repository_id", 0) or 0),
        full_name=binding.full_name,
        default_branch=branch if existing_branch else base_branch,
        installation_id=int(getattr(binding, "installation_id", 0) or 0),
        token=token,
    )

    if backend == "daytona":
        workspace_ref = await _create_daytona_workspace(binding.full_name)
        attach_repository = attach_github_repository_to_daytona_workspace
    elif backend == "modal":
        workspace_ref = await _create_modal_workspace(binding.full_name)
        attach_repository = attach_github_repository_to_modal_workspace
    else:
        descriptor = get_workspace_backend_registry().descriptor(backend)
        if descriptor is None or not descriptor.supports_repository_clone or not descriptor.create_loader:
            raise ValueError(f"Unsupported remote backend: {backend}")
        workspace_ref = await create_workspace_backend(backend, label=binding.full_name)
        attach_repository = attach_github_repository_to_sandbox_workspace

    try:
        ref = await attach_repository(workspace_ref, selection, token=token)
    except BaseException:
        await discard_remote_workspace(workspace_ref)
        raise

    metadata = dict(ref.metadata or {})
    metadata["source"] = "github"
    metadata["repository_full_name"] = binding.full_name
    metadata["installation_id"] = int(getattr(binding, "installation_id", 0) or 0)
    metadata["branch"] = branch
    metadata["base_branch"] = base_branch
    return WorkspaceRef(
        backend=ref.backend,
        locator=ref.locator,
        label=ref.label,
        metadata=metadata,
    )


async def _create_daytona_workspace(label: str) -> WorkspaceRef:
    """Create a new Daytona sandbox and return its WorkspaceRef."""
    from agent.modules.workspaces import DAYTONA_BACKEND, create_workspace_backend

    return await create_workspace_backend(DAYTONA_BACKEND, label=label)


async def _create_modal_workspace(label: str) -> WorkspaceRef:
    """Create a new Modal sandbox and return its WorkspaceRef."""
    from agent.modules.workspaces import MODAL_BACKEND, create_workspace_backend

    return await create_workspace_backend(MODAL_BACKEND, label=label)


async def _remote_git_output(ref: WorkspaceRef, command: str) -> str:
    from agent.modules.workspaces import create_workspace_runtime_backend

    backend = await create_workspace_runtime_backend(ref)
    result = await backend.execute(command)
    if result.exit_code != 0:
        raise RuntimeError(f"Git command failed in the task workspace: {result.output.strip()}")
    return result.output.partition("\n[stderr]:")[0].strip()


async def discard_remote_workspace(ref: WorkspaceRef) -> bool:
    from agent.modules.workspaces import get_workspace_lifecycle_manager

    try:
        lifecycle = await get_workspace_lifecycle_manager(ref)
        await lifecycle.delete_workspace()
        return True
    except Exception:
        logger.warning("Could not delete GitHub task sandbox backend=%s locator=%s", ref.backend, ref.locator, exc_info=True)
        return False


async def remote_has_changes(ref: WorkspaceRef, *, initial_commit: str = "") -> bool:
    state = await _remote_git_output(
        ref, "status=$(git status --porcelain) && "
        "if [ -n \"$status\" ]; then printf 'dirty\\n'; else git rev-parse --verify HEAD; fi",
    )
    return state == "dirty" or bool(initial_commit and state != initial_commit)


async def reset_remote_workspace(ref: WorkspaceRef, *, initial_commit: str) -> None:
    from agent.modules.workspaces import get_workspace_command_executor

    executor = await get_workspace_command_executor(ref)
    checkout = shlex.join(["git", "-c", "core.hooksPath=/dev/null", "checkout", "--detach", "--force", initial_commit])
    result = await executor.execute(f"{checkout} && git clean -ffdx -e .k41-agent/", timeout=120)
    if result.exit_code != 0:
        raise RuntimeError(f"Failed to reset the task workspace: {result.output.strip()}")


async def remote_publish_branch(
    ref: WorkspaceRef, message: str, branch: str, token: str, *, expected_head: str = "",
) -> None:
    """Commit and push under one managed mutation and checkpoint."""
    from agent.modules.workspaces import get_workspace_command_executor

    executor = await get_workspace_command_executor(ref)
    commit = shlex.join([
        "git", "-c", "user.email=bot@k41-agent.local", "-c", "user.name=Kai Agent",
        "-c", "core.hooksPath=/dev/null", "commit", "-m", message,
    ])
    commands = [
        "git add -A",
        f"(git diff --cached --quiet || {commit})",
    ]
    if expected_head:
        commands.append(shlex.join(["git", "merge-base", "--is-ancestor", expected_head, "HEAD"]))
    repo_full_name = str(ref.metadata.get("repository_full_name") or "").strip()
    if not repo_full_name:
        raise ValueError("Repository full name not found in workspace metadata")
    auth_args = github_git_auth_args(token)
    commands.extend([
        shlex.join(["git", "remote", "set-url", "origin", f"https://github.com/{repo_full_name}.git"]),
        shlex.join(["git", *auth_args, *git_push_args(branch, expected_head)]),
    ])
    try:
        result = await executor.execute(" && ".join(commands), timeout=180)
    except Exception as exc:
        logger.warning("Remote Git operation failed with %s", type(exc).__name__)
        raise RuntimeError("Git commit/push could not be executed in the task workspace.") from None
    if result.exit_code != 0:
        detail = result.output or ""
        if auth_args:
            detail = detail.replace(auth_args[-1].rsplit(" ", 1)[-1], "[REDACTED]").replace(token, "[REDACTED]")
        raise RuntimeError(f"Git commit/push failed: {detail.strip()}")
    if result.persistence and not result.persistence["saved"]:
        logger.warning("Published branch has unsaved project changes: %s", result.persistence.get("message", ""))


__all__ = [
    "prepare_workspace_for_binding",
    "remote_has_changes",
    "remote_publish_branch",
    "reset_remote_workspace",
]
