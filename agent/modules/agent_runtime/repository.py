from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from agent.modules.agent_runtime.models import BackgroundTaskRecord
from agent.modules.workspaces import (
    WorkspaceRef,
    bind_workspace_ref,
    normalize_workspace_ref,
    workspace_ref_from_columns,
)
from agent.modules.workspaces import binding_from_record
from agent.shared.config.constants import DEFAULT_WORKSPACE_ROOT
from agent.shared.infrastructure.db.base import utcnow
from agent.shared.infrastructure.db.session import get_async_session


def _datetime_from_timestamp(value: float | int | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc)


def _timestamp_from_datetime(value: datetime | None) -> float | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _trim(value: str | None, max_length: int) -> str:
    return str(value or "").strip()[:max_length]


def _dump_json_list(values: list[str] | None) -> str:
    """Preserve the distinction between an unset whitelist and an empty one."""
    if values is None:
        return "null"
    return json.dumps([str(v) for v in values], ensure_ascii=False)


def serialize_background_task(record: BackgroundTaskRecord) -> dict[str, Any]:
    workspace = _binding_from_record(record)
    return {
        "task_id": record.task_id,
        "thread_id": record.thread_id,
        "request": record.request,
        "agent_name": record.agent_name,
        "workspace": workspace.model_dump() if workspace else None,
        "notify_platform": record.notify_platform,
        "notify_external_id": record.notify_external_id,
        "notify_channel_id": record.notify_channel_id,
        "allowed_tool_names": _parse_json_list(record.allowed_tool_names_json),
        "allowed_skill_names": _parse_json_list(record.allowed_skill_names_json),
        "github_webhook_repository_id": record.github_webhook_repository_id,
        "github_manual_repository_id": record.github_manual_repository_id,
        "status": record.status,
        "result": record.result,
        "error": record.error,
        "created_at": _timestamp_from_datetime(record.created_at),
        "started_at": _timestamp_from_datetime(record.started_at),
        "completed_at": _timestamp_from_datetime(record.completed_at),
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
        "task_timeout": record.task_timeout,
        "max_retries": record.max_retries,
        "retry_count": record.retry_count,
    }


def _parse_json_list(value: Any) -> list[str] | None:
    # None/missing means unrestricted. Legacy rows stored unrestricted as "[]"
    # (old _dump mapped None to "[]"); they now read as deny-all [] which is
    # fail-closed and safe for history. New rows use "null" for unrestricted.
    if value is None or value == "":
        return None
    if not value:
        return []
    try:
        data = json.loads(str(value))
    except (TypeError, ValueError):
        return []
    if data is None:
        return None
    if not isinstance(data, list):
        return []
    return [str(item) for item in data if item is not None]


def _workspace_from_record(record: BackgroundTaskRecord) -> WorkspaceRef | None:
    locator = record.execution_locator
    if not locator:
        return None
    return workspace_ref_from_columns(
        backend=record.execution_backend,
        locator=locator,
        label=record.execution_label,
        metadata_json=record.execution_metadata_json,
    )


def _binding_from_record(record: BackgroundTaskRecord):
    workspace = _workspace_from_record(record)
    return binding_from_record(record, workspace) if workspace else None


class BackgroundTaskRepository:
    async def upsert(
        self,
        *,
        task_id: str,
        thread_id: str,
        request: str,
        agent_name: str,
        working_dir: str | None,
        notify_platform: str,
        notify_external_id: str,
        notify_channel_id: str,
        status: str,
        result: str,
        error: str,
        created_at: float,
        started_at: float | None,
        completed_at: float | None,
        allowed_tool_names: list[str] | None = None,
        allowed_skill_names: list[str] | None = None,
        github_webhook_repository_id: int | None = None,
        github_manual_repository_id: int | None = None,
        workspace: WorkspaceRef | dict[str, Any] | str | None = None,
        task_timeout: float | None = None,
        max_retries: int = 0,
        retry_count: int = 0,
        github_delivery_id: str | None = None,
        github_delivery_token: str = "",
    ) -> dict[str, Any]:
        now = utcnow()
        normalized_task_id = _trim(task_id, 64)
        from agent.shared.config.service import get_config_service
        default_locator = str(
            get_config_service().get_path("workspace.root", DEFAULT_WORKSPACE_ROOT)
        )
        workspace_ref = (
            normalize_workspace_ref(
                workspace if workspace is not None else working_dir,
                default_locator=default_locator,
            )
            if workspace is not None or working_dir
            else None
        )
        workspace_binding = bind_workspace_ref(workspace_ref) if workspace_ref else None
        session = await get_async_session()
        async with session:
            if github_delivery_id:
                from agent.modules.github.repository import consume_webhook_delivery

                await consume_webhook_delivery(session, github_delivery_id, github_delivery_token, normalized_task_id)
            stmt = select(BackgroundTaskRecord).where(
                BackgroundTaskRecord.task_id == normalized_task_id
            )
            query_result = await session.execute(stmt)
            record = query_result.scalar_one_or_none()
            if record is None:
                record = BackgroundTaskRecord(task_id=normalized_task_id)
                session.add(record)
            elif record.project_id and workspace_ref:
                workspace_binding = binding_from_record(record, workspace_ref)

            record.thread_id = _trim(thread_id, 512)
            record.request = str(request or "")
            record.agent_name = _trim(agent_name or "default", 255) or "default"
            record.working_dir = workspace_ref.locator if workspace_ref else None
            record.scope_key = workspace_binding.scope.key if workspace_binding else None
            record.scope_kind = workspace_binding.scope.kind if workspace_binding else None
            record.scope_label = workspace_binding.scope.label if workspace_binding else None
            record.scope_metadata_json = (
                json.dumps(workspace_binding.scope.metadata, ensure_ascii=False, sort_keys=True)
                if workspace_binding
                else None
            )
            record.execution_backend = workspace_ref.backend if workspace_ref else None
            record.execution_locator = workspace_ref.locator if workspace_ref else None
            record.execution_label = workspace_ref.label if workspace_ref else None
            record.execution_metadata_json = (
                json.dumps(workspace_ref.metadata, ensure_ascii=False, sort_keys=True)
                if workspace_ref
                else None
            )
            record.workspace_backend = None
            record.workspace_locator = None
            record.workspace_label = None
            record.workspace_metadata_json = None
            record.notify_platform = _trim(notify_platform, 50)
            record.notify_external_id = _trim(notify_external_id, 255)
            record.notify_channel_id = _trim(notify_channel_id, 255)
            record.allowed_tool_names_json = _dump_json_list(allowed_tool_names)
            record.allowed_skill_names_json = _dump_json_list(allowed_skill_names)
            record.github_webhook_repository_id = github_webhook_repository_id
            record.github_manual_repository_id = github_manual_repository_id
            record.status = _trim(status or "pending", 50) or "pending"
            record.result = str(result or "")
            record.error = str(error or "")
            record.created_at = _datetime_from_timestamp(created_at) or now
            record.started_at = _datetime_from_timestamp(started_at)
            record.completed_at = _datetime_from_timestamp(completed_at)
            record.updated_at = now
            record.deleted_at = None
            record.task_timeout = task_timeout
            record.max_retries = max(0, max_retries)
            record.retry_count = max(0, retry_count)

            if workspace_binding:
                from agent.modules.projects import register_thread_project

                owned = await register_thread_project(session, record.thread_id, workspace_binding)
                record.project_id, record.project_workspace_id = owned.project_id, owned.project_workspace_id
                record.scope_key, record.scope_kind, record.scope_label = owned.scope.key, owned.scope.kind, owned.scope.label
                record.scope_metadata_json = json.dumps(owned.scope.metadata)
            if github_delivery_id:
                await session.flush()
                serialized = serialize_background_task(record)
                await session.commit()
                return serialized
            await session.commit()
            await session.refresh(record)
            return serialize_background_task(record)

    async def list(
        self,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        stmt = select(BackgroundTaskRecord).where(
            BackgroundTaskRecord.deleted_at.is_(None)
        )
        stmt = stmt.order_by(
            BackgroundTaskRecord.created_at.desc(),
            BackgroundTaskRecord.id.desc(),
        )
        if offset:
            stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)

        session = await get_async_session()
        async with session:
            query_result = await session.execute(stmt)
            return [
                serialize_background_task(record)
                for record in query_result.scalars().all()
            ]

    async def mark_deleted(self, task_id: str) -> bool:
        return await self._mark_deleted(
            BackgroundTaskRecord.task_id == task_id,
            BackgroundTaskRecord.deleted_at.is_(None),
        )

    async def mark_deleted_by_thread_id(self, thread_id: str) -> bool:
        return await self._mark_deleted(
            BackgroundTaskRecord.thread_id == thread_id,
            BackgroundTaskRecord.deleted_at.is_(None),
        )

    async def _mark_deleted(self, *where_clauses: Any) -> bool:
        session = await get_async_session()
        async with session:
            stmt = select(BackgroundTaskRecord).where(*where_clauses)
            query_result = await session.execute(stmt)
            record = query_result.scalar_one_or_none()
            if record is None:
                return False

            now = utcnow()
            record.deleted_at = now
            record.updated_at = now
            await session.commit()
            return True


def get_background_task_repository(container=None) -> BackgroundTaskRepository:
    """Return container-scoped background task repository."""
    from agent.bootstrap.container import require_active_container

    return require_active_container(container).background_task_repository


__all__ = [
    "BackgroundTaskRepository",
    "get_background_task_repository",
    "serialize_background_task",
]
