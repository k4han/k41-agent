"""Helpers for registering ORM models on shared metadata."""

from __future__ import annotations


def load_orm_models() -> tuple[type[object], ...]:
    """Import ORM models so they are attached to ``Base.metadata``."""
    from agent.modules.admin_auth import AdminCredential, AdminKeyboardShortcuts
    from agent.modules.browser import BrowserAccountProfile, BrowserArtifact, BrowserBinding, BrowserInvocation, BrowserProfile, BrowserProjectProfile
    from agent.modules.agent_runtime import BackgroundTaskRecord
    from agent.modules.agent_runtime import (
        SubagentExecutionRecord, SubagentNotificationRecord, SubagentTaskRecord,
    )
    from agent.modules.channels import BotSettings
    from agent.modules.channels.models import CustomWebhook, WebhookChat
    from agent.modules.conversations import ConversationRunError, ConversationThread
    from agent.modules.github import (
        GitHubInstallation,
        GitHubIssueTaskClaim,
        GitHubRepositoryBinding,
        GitHubWebhookDelivery,
        GitHubWorkspaceConnection,
    )
    from agent.modules.mcp import (
        AgentMCPInstall,
        MCPCredential,
        MCPServerInstall,
    )
    from agent.modules.prompt_variables import PromptVariable
    from agent.modules.projects import Project, ProjectSecret, ProjectSkillOverride, ProjectWorkspace, WorkspaceRuntime
    from agent.modules.scheduler import SchedulerJobRun
    from agent.modules.usage import LLMUsageEvent
    from agent.modules.workspaces import ThreadMachine, ThreadWorkspace
    from agent.modules.users import User
    from agent.modules.google_calendar import GoogleCalendarAccount
    from agent.modules.instabox import InstaboxOperation, InstaboxPortToken
    from agent.modules.notifications import InterruptionRecord, NotificationDelivery
    from agent.shared.infrastructure.db.runtime_settings import RuntimeSetting
    from agent.shared.infrastructure.db.user_preferences import UserPreferences

    return (
        AdminCredential,
        AdminKeyboardShortcuts,
        BrowserProfile,
        BrowserAccountProfile,
        BrowserProjectProfile,
        BrowserBinding,
        BrowserInvocation,
        BrowserArtifact,
        BackgroundTaskRecord,
        SubagentTaskRecord,
        SubagentExecutionRecord,
        SubagentNotificationRecord,
        ConversationThread,
        ConversationRunError,
        User,
        BotSettings,
        CustomWebhook,
        WebhookChat,
        UserPreferences,
        GitHubInstallation,
        GitHubIssueTaskClaim,
        GitHubRepositoryBinding,
        GitHubWebhookDelivery,
        GitHubWorkspaceConnection,
        MCPCredential,
        MCPServerInstall,
        AgentMCPInstall,
        ThreadWorkspace,
        ThreadMachine,
        PromptVariable,
        Project,
        ProjectSecret,
        ProjectSkillOverride,
        ProjectWorkspace,
        WorkspaceRuntime,
        LLMUsageEvent,
        SchedulerJobRun,
        RuntimeSetting,
        GoogleCalendarAccount,
        InstaboxOperation,
        InstaboxPortToken,
        InterruptionRecord,
        NotificationDelivery,
    )


__all__ = ["load_orm_models"]
