from sqlalchemy import BigInteger, Boolean, Column, DateTime, Integer, String, Text, UniqueConstraint

from agent.modules.github.config import DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS_JSON
from agent.shared.infrastructure.db import BaseModel, utcnow


class GitHubInstallation(BaseModel):
    __tablename__ = "github_installations"

    installation_id = Column(BigInteger, unique=True, nullable=False, index=True)
    account_login = Column(String(255), nullable=False)
    account_type = Column(String(50), nullable=False, default="")
    repository_selection = Column(String(50), nullable=False, default="")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class GitHubRepositoryBinding(BaseModel):
    __tablename__ = "github_repository_bindings"

    repository_id = Column(BigInteger, unique=True, nullable=False, index=True)
    installation_id = Column(BigInteger, nullable=False, index=True)
    full_name = Column(String(255), unique=True, nullable=False, index=True)
    account_login = Column(String(255), nullable=False, default="")
    private = Column(Boolean, default=False, nullable=False)
    default_branch = Column(String(255), nullable=False, default="main")
    enabled = Column(Boolean, default=False, nullable=False)
    agent_name = Column(String(255), nullable=False, default="")
    trigger_label = Column(String(255), nullable=False, default="")
    mention_triggers_json = Column(Text, nullable=False, default="[]")
    notify_platform = Column(String(50), nullable=False, default="")
    notify_external_id = Column(String(255), nullable=False, default="")
    notify_channel_id = Column(String(255), nullable=False, default="")
    issue_label_enabled = Column(Boolean, default=True, nullable=False)
    issue_comment_enabled = Column(Boolean, default=True, nullable=False)
    pr_review_comment_enabled = Column(Boolean, default=True, nullable=False)
    allowed_author_associations_json = Column(Text, nullable=False, default=DEFAULT_ALLOWED_AUTHOR_ASSOCIATIONS_JSON)
    close_issue_on_merge = Column(Boolean, default=True, nullable=False)
    repository_instructions = Column(Text, nullable=False, default="")
    provider_name = Column(String(255), nullable=False, default="")
    model_name = Column(String(255), nullable=False, default="")
    context_compact_threshold = Column(Integer, nullable=True)
    tool_policy_mode = Column(String(50), nullable=False, default="inherit")
    allowed_tools_json = Column(Text, nullable=False, default="[]")
    allowed_skills_json = Column(Text, nullable=False, default="[]")
    branch_prefix = Column(String(80), nullable=False, default="k41")
    workspace_backend = Column(String(50), nullable=False, default="local")
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class GitHubWebhookDelivery(BaseModel):
    __tablename__ = "github_webhook_deliveries"

    delivery_id = Column(String(255), nullable=False)
    event = Column(String(100), nullable=False, default="")
    action = Column(String(100), nullable=False, default="")
    repository_full_name = Column(String(255), nullable=False, default="")
    received_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    payload_json = Column(Text, nullable=True)
    subject_number = Column(Integer, nullable=False, default=0)
    available_at = Column(DateTime(timezone=True), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    blocked_repository_full_name = Column(String(255), nullable=True)
    blocked_issue_number = Column(Integer, nullable=True)
    lease_token = Column(String(32), nullable=True)
    lease_until = Column(DateTime(timezone=True), nullable=True)
    task_id = Column(String(64), nullable=True)
    failed_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)
    publishing = Column(Boolean, default=False, nullable=False)

    __table_args__ = (
        UniqueConstraint("delivery_id", name="uq_github_webhook_delivery_id"),
    )


class GitHubWorkspaceConnection(BaseModel):
    """A workspace linked to a GitHub App repository by the workspace resolver."""

    __tablename__ = "github_workspace_connections"

    workspace_key = Column(String(64), nullable=False, unique=True)
    repository_id = Column(BigInteger, nullable=False)


class GitHubIssueTaskClaim(BaseModel):
    __tablename__ = "github_issue_task_claims"

    repository_full_name = Column(String(255), nullable=False)
    issue_number = Column(Integer, nullable=False)
    delivery_id = Column(String(255), nullable=False, default="")
    action = Column(String(100), nullable=False, default="")
    claimed_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "repository_full_name",
            "issue_number",
            name="uq_github_issue_task_claim",
        ),
    )


__all__ = [
    "GitHubInstallation",
    "GitHubIssueTaskClaim",
    "GitHubRepositoryBinding",
    "GitHubWebhookDelivery",
    "GitHubWorkspaceConnection",
]
