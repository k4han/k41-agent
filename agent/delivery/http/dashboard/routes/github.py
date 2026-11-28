from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field, model_validator
from agent.modules.agents import get_catalog_service
from agent.modules.agent_runtime import get_background_task_manager
from agent.delivery.http.dashboard.routes.helpers.agents import (
    agent_cards_payload,
    agent_provider_options_payload,
    agent_tools_payload,
)
from agent.delivery.http.dashboard.routes.helpers.identities import paired_identities
from agent.modules.github import (
    get_github_automation_service,
    get_github_settings,
)
from agent.modules.skills import get_repository_skill_dir, list_available_skills


router = APIRouter()
ACTIVE_TASK_STATUSES = {"pending", "running"}


def _repository_activity(
    repository: dict[str, Any],
    *,
    limit: int = 5,
) -> dict[str, Any]:
    full_name = str(repository.get("full_name") or "")
    if not full_name:
        return {"active_count": 0, "recent_count": 0, "tasks": []}

    manager = get_background_task_manager()
    matches = [
        task
        for task in manager.list_all(limit=None)
        if _task_repository_full_name(task) == full_name
    ]
    return {
        "active_count": sum(
            1 for task in matches if str(task.get("status") or "") in ACTIVE_TASK_STATUSES
        ),
        "recent_count": len(matches),
        "tasks": matches[:limit],
    }


def _repository_activity_map(repositories: list[dict[str, Any]]) -> dict[str, Any]:
    activity: dict[str, Any] = {}
    for repository in repositories:
        repository_id = repository.get("repository_id")
        if repository_id is None:
            continue
        activity[str(repository_id)] = _repository_activity(repository, limit=3)
    return activity


def _task_repository_full_name(task: dict[str, Any]) -> str:
    workspace = task.get("workspace") if isinstance(task, dict) else None
    if not isinstance(workspace, dict):
        return ""
    metadata = workspace.get("metadata")
    if isinstance(metadata, dict):
        value = metadata.get("repository_full_name") or metadata.get("repository")
        if value:
            return str(value)
    label = str(workspace.get("label") or "").strip()
    if "/" in label and "\\" not in label:
        return label
    return ""


@router.get("/dashboard-api/github")
async def get_dashboard_github(request: Request) -> dict[str, Any]:
    """Get GitHub integration overview including settings, repositories, and activity."""
    settings = get_github_settings()
    service = get_github_automation_service()
    cards = get_catalog_service().list_agent_cards()
    agent_names = sorted(
        card.name for card in cards if card.valid and not getattr(card, "internal", False)
    )
    webhook_url = f"{str(request.base_url).rstrip('/')}/channels/github/webhook"
    install_url = (
        f"https://github.com/apps/{settings.app_slug}/installations/new"
        if settings.app_slug
        else ""
    )
    repositories = await service.list_repository_bindings()
    platform_env_status = getattr(settings, "platform_env_status", {})
    missing_fn = getattr(settings, "missing_requirements", None)
    missing_requirements = missing_fn() if callable(missing_fn) else []
    return {
        "configured": settings.is_configured,
        "enabled": settings.enabled,
        "platform_managed": True,
        "platform_env_status": platform_env_status,
        "missing_requirements": missing_requirements,
        "app_slug": settings.app_slug,
        "webhook_url": webhook_url,
        "install_url": install_url,
        "default_agent": settings.default_agent,
        "trigger_label": settings.trigger_label,
        "mention_triggers": list(settings.mention_triggers),
        "repositories": repositories,
        "repository_activity": _repository_activity_map(repositories),
        "agent_names": agent_names,
    }

@router.post("/dashboard-api/github/sync")
async def sync_dashboard_github() -> dict[str, Any]:
    """Sync GitHub installations and repositories from the GitHub App."""
    service = get_github_automation_service()
    try:
        result = await service.sync_installations()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "synced", **result}


@router.get("/dashboard-api/github/webhooks/failed")
async def list_failed_github_webhooks(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    service = get_github_automation_service()
    return {"deliveries": await service.store.list_failed_deliveries(limit=limit)}


@router.post("/dashboard-api/github/webhooks/{delivery_id}/retry", status_code=202)
async def retry_failed_github_webhook(delivery_id: str = Path(max_length=255)) -> dict[str, str]:
    service = get_github_automation_service()
    if not await service.webhook_queue.retry_failed(delivery_id):
        raise HTTPException(status_code=409, detail="This delivery is no longer available for retry.")
    return {"status": "queued", "delivery_id": delivery_id}


class GitHubRepositoryBindingBody(BaseModel):
    """Request body for updating a GitHub repository binding configuration."""

    enabled: bool = Field(default=False, description="Enable or disable the binding.")
    agent_name: str = Field(default="", description="Agent card name to use for this repository.")
    trigger_label: str = Field(default="", description="GitHub issue label that triggers the agent.")
    mention_triggers: list[str] = Field(default_factory=list, description="Keywords in issue comments that trigger the agent.")
    notify_platform: str = Field(default="", description="Notification platform (e.g. 'telegram', 'discord').")
    notify_external_id: str = Field(default="", description="External user/channel ID for notifications.")
    notify_channel_id: str = Field(default="", description="Channel ID for notifications.")
    issue_label_enabled: bool = Field(default=True, description="Whether to respond to issue label triggers.")
    issue_comment_enabled: bool = Field(default=True, description="Whether to respond to issue comment triggers.")
    pr_review_comment_enabled: bool = Field(default=True, description="Whether to respond to PR review comment triggers.")
    allowed_author_associations: list[str] | None = Field(default=None, description="GitHub author associations allowed to trigger automation.")
    close_issue_on_merge: bool | None = Field(default=None, description="Link new pull requests to close the issue on merge.")
    repository_instructions: str = Field(default="", description="Custom instructions appended to agent prompts for this repo.")
    provider_name: str = Field(default="", description="LLM provider name override.")
    model_name: str = Field(default="", description="LLM model name override.")
    context_compact_threshold: int | None = Field(default=None, ge=1, le=100, strict=True, description="Context compaction percentage; null inherits the agent card.")
    tool_policy_mode: str = Field(default="inherit", description="Tool policy mode ('inherit' or 'custom').")
    allowed_tools: list[str] = Field(default_factory=list, description="Allowed tools when tool_policy_mode is 'custom'.")
    allowed_skills: list[str] = Field(default_factory=list, description="Allowed skills for this repository.")
    branch_prefix: str = Field(default="k41", description="Branch name prefix for agent-created branches.")
    workspace_backend: str = Field(default="local", description="Workspace backend ('local', 'daytona', or 'modal').")

    @model_validator(mode="before")
    @classmethod
    def _reject_legacy_context_setting(cls, data: Any) -> Any:
        if isinstance(data, dict) and "context_trim_threshold" in data:
            raise ValueError("Replace context_trim_threshold with context_compact_threshold (1-100 percent).")
        return data

class SubmitGitHubRepositoryTaskBody(BaseModel):
    """Request body for submitting a manual task to a GitHub repository."""

    request: str = Field(..., description="Task description or instruction for the agent.")
    notify_platform: str = Field(default="", description="Notification platform override.")
    notify_external_id: str = Field(default="", description="External user/channel ID for notifications.")
    notify_channel_id: str = Field(default="", description="Channel ID for notifications.")


@router.get("/dashboard-api/github/repositories/{repository_id}")
async def get_dashboard_github_repository(repository_id: int) -> dict[str, Any]:
    """Get detailed information for a specific GitHub repository binding."""
    service = get_github_automation_service()
    try:
        repository = await service.get_repository_binding(repository_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    cards_options = await agent_cards_payload()
    tools_options = await agent_tools_payload()
    provider_options = await agent_provider_options_payload()
    return {
        "repository": repository,
        "activity": _repository_activity(repository, limit=10),
        "identities": await paired_identities(),
        "agent_names": cards_options["agent_names"],
        "tools": tools_options["tools"],
        "tool_groups": tools_options["tool_groups"],
        "skills": [
            {
                "name": skill.name,
                "description": skill.description,
                "path": str(skill.path),
            }
            for skill in list_available_skills()
        ],
        "repository_skill_dir": get_repository_skill_dir(),
        "provider_names": provider_options["provider_names"],
        "default_provider": provider_options["default_provider"],
        "default_model": provider_options["default_model"],
        "model_catalogs": provider_options["model_catalogs"],
        "model_catalog_error": provider_options["model_catalog_error"],
    }


@router.put("/dashboard-api/github/repositories/{repository_id}/binding")
async def update_dashboard_github_repository_binding(
    repository_id: int,
    body: GitHubRepositoryBindingBody,
) -> dict[str, Any]:
    """Update the binding configuration for a GitHub repository."""
    service = get_github_automation_service()
    try:
        binding = await service.update_repository_binding(
            repository_id,
            enabled=body.enabled,
            agent_name=body.agent_name,
            trigger_label=body.trigger_label,
            mention_triggers=body.mention_triggers,
            notify_platform=body.notify_platform,
            notify_external_id=body.notify_external_id,
            notify_channel_id=body.notify_channel_id,
            issue_label_enabled=body.issue_label_enabled,
            issue_comment_enabled=body.issue_comment_enabled,
            pr_review_comment_enabled=body.pr_review_comment_enabled,
            allowed_author_associations=body.allowed_author_associations,
            close_issue_on_merge=body.close_issue_on_merge,
            repository_instructions=body.repository_instructions,
            provider_name=body.provider_name,
            model_name=body.model_name,
            context_compact_threshold=body.context_compact_threshold,
            tool_policy_mode=body.tool_policy_mode,
            allowed_tools=body.allowed_tools,
            allowed_skills=body.allowed_skills,
            branch_prefix=body.branch_prefix,
            workspace_backend=body.workspace_backend,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "updated", "repository": binding}


@router.post("/dashboard-api/github/repositories/{repository_id}/tasks")
async def submit_dashboard_github_repository_task(
    repository_id: int,
    body: SubmitGitHubRepositoryTaskBody,
) -> dict[str, Any]:
    """Submit a manual coding task to a GitHub repository. The agent will work on the repository and open or update a PR."""
    service = get_github_automation_service()
    try:
        task_id = await service.submit_repository_task(
            repository_id,
            request=body.request,
            notify_platform=body.notify_platform,
            notify_external_id=body.notify_external_id,
            notify_channel_id=body.notify_channel_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "submitted", "task_id": task_id}
