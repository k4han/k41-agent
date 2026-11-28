from sqlalchemy import BigInteger, Column, DateTime, Float, Integer, String, Text, UniqueConstraint

from agent.shared.infrastructure.db import BaseModel, utcnow


class BackgroundTaskRecord(BaseModel):
    __tablename__ = "background_tasks"

    task_id = Column(String(64), nullable=False, index=True)
    thread_id = Column(String(512), nullable=False, index=True)
    request = Column(Text, nullable=False, default="")
    agent_name = Column(String(255), nullable=False, default="default")
    working_dir = Column(Text, nullable=True)
    project_id = Column(Integer, nullable=True, index=True)
    project_workspace_id = Column(Integer, nullable=True, index=True)
    scope_key = Column(Text, nullable=True, index=True)
    scope_kind = Column(String(50), nullable=True)
    scope_label = Column(Text, nullable=True)
    scope_metadata_json = Column(Text, nullable=True)
    execution_backend = Column(String(50), nullable=True)
    execution_locator = Column(Text, nullable=True)
    execution_label = Column(Text, nullable=True)
    execution_metadata_json = Column(Text, nullable=True)
    workspace_backend = Column(String(50), nullable=True)
    workspace_locator = Column(Text, nullable=True)
    workspace_label = Column(Text, nullable=True)
    workspace_metadata_json = Column(Text, nullable=True)
    notify_platform = Column(String(50), nullable=False, default="")
    notify_external_id = Column(String(255), nullable=False, default="")
    notify_channel_id = Column(String(255), nullable=False, default="")
    allowed_tool_names_json = Column(Text, nullable=False, default="null")
    allowed_skill_names_json = Column(Text, nullable=False, default="null")
    github_webhook_repository_id = Column(BigInteger, nullable=True)
    github_manual_repository_id = Column(BigInteger, nullable=True)
    status = Column(String(50), nullable=False, default="pending", index=True)
    result = Column(Text, nullable=False, default="")
    error = Column(Text, nullable=False, default="")
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False, index=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True, index=True)
    task_timeout = Column(Float, nullable=True)
    max_retries = Column(Integer, nullable=False, default=0)
    retry_count = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("task_id", name="uq_background_tasks_task_id"),
        UniqueConstraint("thread_id", name="uq_background_tasks_thread_id"),
    )


__all__ = ["BackgroundTaskRecord"]
