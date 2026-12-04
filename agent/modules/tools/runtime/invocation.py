"""Build workspace and permission context at the tool boundary."""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from agent.modules.tools.permissions.models import PermissionRule
from agent.modules.tools.runtime.context import get_context_value, get_thread_id
from agent.modules.tools.runtime.contracts import CodingError, InvocationContext
from agent.modules.workspaces import WorkspaceRef, normalize_workspace_ref
from agent.shared.config.constants import DEFAULT_WORKSPACE_ROOT


logger = logging.getLogger(__name__)

_GITHUB_CLI_COMMAND = re.compile(r'''^\s*(?:&\s*)?(["']?)gh(?:\.exe)?\1(?:\s|$)''', re.IGNORECASE)


def get_workspace(runtime: Any) -> WorkspaceRef:
    """Return the effective workspace reference from tool runtime context."""
    context = getattr(runtime, "context", None)
    raw_workspace = get_context_value(context, "workspace", None)
    raw_working_dir = get_context_value(context, "working_dir", None)
    from agent.shared.config.service import get_config_service
    default_locator = str(
        get_config_service().get_path("workspace.root", DEFAULT_WORKSPACE_ROOT)
    )
    return normalize_workspace_ref(
        raw_workspace if raw_workspace is not None else raw_working_dir,
        default_locator=default_locator,
    )


def get_working_dir(runtime: Any) -> str:
    """Return the physical workspace path for prompt rendering.

    For cloud sandboxes the workspace ``locator`` is a sandbox ID and
    is not a usable filesystem path. Prefer ``metadata["root"]`` so the value
    reflects the actual cwd used by the backend (which may sit inside a
    cloned repository).
    """
    workspace = get_workspace(runtime)
    if workspace.backend != "local":
        root = str(workspace.metadata.get("root") or "").strip()
        if root:
            return root
    return workspace.locator


def invocation_context(runtime: Any, *, skill_overrides=None) -> InvocationContext:
    from agent.modules.agents import get_catalog_service
    from agent.shared.config.service import get_config_service

    from agent.modules.tools.permissions.modes import resolve_mode

    raw = getattr(runtime, "context", None)
    workspace = get_workspace(runtime)
    agent_name = get_context_value(raw, "agent_name", "default")
    agent = get_catalog_service().get_agent(agent_name)
    rules = get_config_service().get("tools.permissions", []) or []
    if agent is not None and getattr(agent, "tool_permissions", None) is not None:
        rules = agent.tool_permissions
    configurable = (getattr(runtime, "config", None) or {}).get("configurable", {})
    root = os.path.realpath(workspace.locator) if workspace.backend == "local" else str(workspace.metadata.get("root") or "")
    from agent.modules.skills import get_skill_packages
    packages = get_skill_packages()
    state = getattr(runtime, "state", None) or {}
    active = [item for item in state.get("active_skills", {}).values()
              if packages.authorize_active(item, workspace=workspace, agent_name=agent_name,
                                           allowed_names=get_context_value(raw, "allowed_skill_names", None),
                                           overrides=skill_overrides)]
    skill_roots = tuple(item["skill_root"] for item in active)
    skill_environment = tuple((item["environment_variable"], item["skill_root"]) for item in active if item.get("environment_variable"))
    if len(active) == 1:
        skill_environment += (("K41_SKILL_ROOT", active[0]["skill_root"]),)
    return InvocationContext(agent_name=agent_name, workspace=root,
        backend=workspace.backend, locator=workspace.locator,
        thread_id=get_thread_id(getattr(runtime, "config", None)) or "",
        message_id=str(configurable.get("coding_message_id", "")),
        tool_call_id=str(getattr(runtime, "tool_call_id", "") or ""),
        approval_supported=bool(get_context_value(raw, "approval_supported", configurable.get("approval_supported", False))),
        permission_mode=resolve_mode(get_context_value(raw, "permission_mode", None), agent, get_config_service()),
        permission_rules=tuple(PermissionRule.model_validate(rule) for rule in rules),
        skill_roots=skill_roots, skill_environment=skill_environment,
        skill_cache_root=str(packages.cache_root) if workspace.backend == "local" else "")


async def runtime_skill_overrides(runtime: Any):
    if not (getattr(runtime, "state", None) or {}).get("active_skills"):
        return {}
    from agent.modules.projects import resolve_skill_overrides

    _, overrides = await resolve_skill_overrides(get_workspace(runtime), thread_id=get_thread_id(runtime.config))
    return overrides


async def resolve_invocation_context(runtime: Any, *, skill_overrides=None) -> InvocationContext:
    if skill_overrides is None:
        skill_overrides = await runtime_skill_overrides(runtime)
    if not skill_overrides:
        return invocation_context(runtime)
    return invocation_context(runtime, skill_overrides=skill_overrides)


async def resolve_process_secrets(context: InvocationContext, *, command: str = "") -> dict[str, str]:
    from agent.bootstrap.container import get_active_container
    from agent.modules.projects import resolve_execution_secrets

    secrets = await resolve_execution_secrets(context)
    container = get_active_container()
    if container is None or not container._persistence_ready or context.auxiliary or not context.thread_id:
        return secrets
    repository_id, webhook = container.task_manager.get_active_github_repository(context.thread_id) or (None, False)
    try:
        if repository_id is not None:
            secrets["GH_TOKEN"] = await container.github_service.resolve_task_cli_token(repository_id, webhook=webhook)
        elif context.project_workspace_id and "GH_TOKEN" not in secrets and "GITHUB_TOKEN" not in secrets:
            token = await container.github_service.resolve_chat_cli_token(
                context, allow_host_token=bool(_GITHUB_CLI_COMMAND.match(command)),
            )
            if token:
                secrets["GH_TOKEN"] = token
    except Exception as exc:
        logger.warning("Could not resolve GitHub CLI credentials (%s).", type(exc).__name__)
        if webhook:
            raise CodingError(
                "secret_unavailable", "GitHub CLI credentials are unavailable for this webhook task."
            ) from None
    return secrets


async def resolve_project_secrets(context: InvocationContext) -> dict[str, str]:
    """Resolve the project environment for a non-process tool."""
    from agent.modules.projects import get_project_workspace_service, resolve_execution_secrets

    if not context.auxiliary:
        context = await get_project_workspace_service().resolve_context(context, allow_unready=False)
    return await resolve_execution_secrets(context)
