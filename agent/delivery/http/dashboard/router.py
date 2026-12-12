from __future__ import annotations

from fastapi import APIRouter, Depends

from agent.modules.admin_auth import get_current_admin

from agent.delivery.http.dashboard.routes import (
    agents as agents_routes,
    acp as acp_routes,
    browser as browser_routes,
    catalog as catalog_routes,
    channels as channels_routes,
    computers as computers_routes,
    conversations as conversations_routes,
    custom_webhooks as custom_webhooks_routes,
    dashboard as dashboard_routes,
    generated_images as generated_images_routes,
    github as github_routes,
    google_calendar as google_calendar_routes,
    keyboard_shortcuts as keyboard_shortcuts_routes,
    mcp as mcp_routes,
    logs as logs_routes,
    providers as providers_routes,
    projects as projects_routes,
    project_secrets as project_secrets_routes,
    model_pools as model_pools_routes,
    decision_providers as decision_providers_routes,
    sandboxes as sandboxes_routes,
    scheduler as scheduler_routes,
    settings as settings_routes,
    notifications as notifications_routes,
    skills as skills_routes,
    skill_packages as skill_packages_routes,
    spa as spa_routes,
    system as system_routes,
    tasks as tasks_routes,
    usage as usage_routes,
    workspace as workspace_routes,
    workspace_git as workspace_git_routes,
    workspace_terminals as workspace_terminal_routes,
    instabox as instabox_routes,
    web_connections as web_connections_routes,
)

router = APIRouter(tags=["dashboard"], dependencies=[Depends(get_current_admin)])
router.include_router(notifications_routes.router)

for child_router in (
    catalog_routes.router,
    generated_images_routes.router,
    dashboard_routes.router,
    providers_routes.router,
    model_pools_routes.router,
    decision_providers_routes.router,
    web_connections_routes.router,
    github_routes.router,
    google_calendar_routes.router,
    workspace_routes.router,
    workspace_git_routes.router,
    workspace_terminal_routes.router,
    projects_routes.router,
    project_secrets_routes.router,
    agents_routes.router,
    acp_routes.router,
    browser_routes.router,
    channels_routes.router,
    custom_webhooks_routes.router,
    settings_routes.router,
    keyboard_shortcuts_routes.router,
    logs_routes.router,
    scheduler_routes.router,
    system_routes.router,
    tasks_routes.router,
    usage_routes.router,
    conversations_routes.router,
    mcp_routes.router,
    sandboxes_routes.router,
    instabox_routes.router,
    computers_routes.router,
    skills_routes.router,
    skill_packages_routes.router,
    # Keep the SPA fallback after all concrete dashboard endpoints.
    spa_routes.router,
):
    router.include_router(child_router)

__all__ = ["router"]
