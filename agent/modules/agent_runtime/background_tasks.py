"""In-memory registry for background agent tasks.

Background tasks are long-running agent executions that:
- Are submitted via dashboard or adapters (Telegram /task, etc.)
- Run asynchronously in the background
- Track their lifecycle: pending -> running -> completed/failed
- Store results for later retrieval
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from enum import Enum
from html import escape as escape_html
from typing import Any, Awaitable, Callable

from agent.modules.agent_runtime.active_sessions import (
    SESSION_STEP_FINALIZING,
    current_session_id_var,
    get_active_session_registry,
)
from agent.modules.agent_runtime.protocol import EventSequence, application_event, protocol_event
from agent.modules.notifications import send_notification as _send_notification
from agent.modules.notifications import background_scope, report_failure
from agent.modules.workspaces import (
    WorkspaceRef,
    bind_workspace_ref,
    remember_thread_workspace_ref,
    resolve_workspace_ref,
)
logger = logging.getLogger(__name__)

MAX_COMPLETED_TASKS = 100
MAX_STORED_TEXT_LENGTH = 20_000
TASK_EVENT_QUEUE_SIZE = 100
BACKGROUND_THREAD_PREFIX = "task"


def _parse_timestamp(value: float | str | None) -> float:
    """Convert a timestamp value to float seconds since epoch."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        from datetime import datetime, timezone

        dt = datetime.fromisoformat(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except (ValueError, TypeError):
        return 0.0


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING = "waiting"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class BackgroundTaskCompletionError(RuntimeError):
    """A completion failure that must not rerun the agent."""


@dataclass
class NotifyChannel:
    """Destination for task completion notification."""

    platform: str  # e.g. "telegram" or "discord"
    external_id: str  # chat_id or Discord user_id
    channel_id: str = ""  # channel/chat ID for thread matching


@dataclass
class BackgroundTask:
    """A background agent task with lifecycle tracking."""

    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    request: str = ""
    agent_name: str = "default"
    workspace: WorkspaceRef | None = None
    context_compact_threshold: int | None = None
    allowed_tool_names: list[str] | None = None
    allowed_skill_names: list[str] | None = None
    github_webhook_repository_id: int | None = field(default=None, repr=False, kw_only=True)
    github_manual_repository_id: int | None = field(default=None, repr=False, kw_only=True)
    provider: str | None = None
    model: str | None = None
    notify_channel: NotifyChannel | None = None
    completion_hook: Callable[["BackgroundTask"], Awaitable[None]] | None = field(
        default=None,
        repr=False,
    )
    cleanup_hook: Callable[["BackgroundTask"], Awaitable[None]] | None = field(
        default=None,
        repr=False,
    )
    retry_hook: Callable[["BackgroundTask"], Awaitable[None]] | None = field(default=None, repr=False, kw_only=True)
    status: TaskStatus = TaskStatus.PENDING
    result: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    completed_at: float | None = None
    thread_id: str = ""
    task_timeout: float | None = None
    max_retries: int = 0
    retry_count: int = 0
    _async_task: asyncio.Task | None = field(default=None, repr=False)
    _event_sequence: EventSequence = field(default_factory=EventSequence, repr=False)

    def elapsed_seconds(self) -> float:
        """Return elapsed time since creation."""
        end = self.completed_at if self.completed_at is not None else time.time()
        start = self.started_at if self.started_at is not None else self.created_at
        if start == 0.0:
            return 0.0
        return end - start

    def to_dict(self) -> dict[str, Any]:
        elapsed = self.elapsed_seconds()
        notify_info = None
        if self.notify_channel:
            notify_info = {
                "platform": self.notify_channel.platform,
                "external_id": self.notify_channel.external_id,
                "channel_id": self.notify_channel.channel_id,
            }
        return {
            "task_id": self.task_id,
            "request": self.request,
            "agent_name": self.agent_name,
            "workspace": (
                bind_workspace_ref(self.workspace).model_dump()
                if self.workspace
                else None
            ),
            "status": self.status.value,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "elapsed_seconds": round(elapsed, 1),
            "elapsed_display": _format_elapsed(elapsed),
            "thread_id": self.thread_id,
            "notify_channel": notify_info,
            "allowed_tool_names": list(self.allowed_tool_names) if self.allowed_tool_names is not None else None,
            "allowed_skill_names": list(self.allowed_skill_names) if self.allowed_skill_names is not None else None,
            "task_timeout": self.task_timeout,
            "max_retries": self.max_retries,
            "retry_count": self.retry_count,
        }


def _format_elapsed(seconds: float) -> str:
    """Format elapsed seconds into a human-readable string."""
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes = int(seconds) // 60
    secs = int(seconds) % 60
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours = minutes // 60
    mins = minutes % 60
    return f"{hours}h {mins}m"


def _truncate_stored_text(text: str) -> str:
    if len(text) <= MAX_STORED_TEXT_LENGTH:
        return text
    return text[:MAX_STORED_TEXT_LENGTH] + "\n...[truncated]"


def _apply_paused_outcome(task: BackgroundTask, status: str, *, result: str, error: str, completed_at: float) -> None:
    task.status = TaskStatus(status) if status in {"completed", "cancelled"} else TaskStatus.FAILED
    task.result = _truncate_stored_text(result)
    task.error = _truncate_stored_text(error)
    task.completed_at = completed_at


def _task_usage_context(task: BackgroundTask) -> dict[str, str]:
    if task.thread_id:
        try:
            from agent.shared.thread_ids import SessionManager

            platform, user_id, channel_id = SessionManager.parse_thread_id(task.thread_id)
            return {
                "platform": platform,
                "user_id": user_id,
                "channel_id": channel_id,
            }
        except ValueError:
            pass
    return {
        "platform": BACKGROUND_THREAD_PREFIX,
        "user_id": "dashboard",
        "channel_id": task.task_id,
    }


class BackgroundTaskManager:
    """Thread-safe manager for background agent tasks."""

    def __init__(self) -> None:
        self._tasks: dict[str, BackgroundTask] = {}
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._lock = threading.Lock()

    async def restore_from_persistence(self) -> None:
        """Restore task history from the background task table."""
        from agent.modules.agent_runtime.repository import get_background_task_repository
        from agent.modules.notifications import active_manager

        try:
            repository = get_background_task_repository()
            notifications = active_manager()
            records = await repository.list(limit=MAX_COMPLETED_TASKS, offset=0)
            github_task_ids = [
                record["task_id"] for record in records
                if record.get("github_webhook_repository_id") is not None
                and record.get("status") in {"pending", "running", "waiting"}
            ]
            owned_github_tasks = set()
            if github_task_ids:
                from agent.modules.github.repository import get_github_repository_store

                owned_github_tasks = await get_github_repository_store().owned_delivery_task_ids(github_task_ids)
            new_tasks: dict[str, BackgroundTask] = {}
            for record in records:
                task = self._task_from_record(record)
                if task.task_id in self._tasks:
                    continue

                if task.task_id not in owned_github_tasks and task.status in (
                    TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.WAITING,
                ):
                    if notifications and await notifications.has_paused_run(task.thread_id):
                        if task.status != TaskStatus.WAITING:
                            task.status = TaskStatus.WAITING
                            await self._persist_task(task, repository=repository)
                    else:
                        outcome = await notifications.paused_run_outcome(task.thread_id) if notifications else None
                        if outcome is not None:
                            _apply_paused_outcome(task, **outcome)
                        else:
                            task.status = TaskStatus.FAILED
                            task.error = "Interrupted by server restart"
                            task.completed_at = time.time()
                        await self._persist_task(task, repository=repository)
                        if outcome is None:
                            await report_failure(task.task_id, "Background worker", task.thread_id)

                new_tasks[task.task_id] = task

            with self._lock:
                self._tasks.update(new_tasks)
                self._trim_completed()
            logger.info("Restored %d background tasks from persistence.", len(new_tasks))
        except Exception as exc:
            logger.warning("Failed to restore background tasks: %s", exc)

    def _task_from_record(self, record: dict[str, Any]) -> BackgroundTask:
        status_value = str(record.get("status") or TaskStatus.FAILED.value)
        try:
            status = TaskStatus(status_value)
        except ValueError:
            status = TaskStatus.FAILED

        notify_channel = None
        notify_platform = str(record.get("notify_platform") or "")
        notify_external_id = str(record.get("notify_external_id") or "")
        if notify_platform and notify_external_id:
            notify_channel = NotifyChannel(
                platform=notify_platform,
                external_id=notify_external_id,
                channel_id=str(record.get("notify_channel_id") or notify_external_id),
            )

        return BackgroundTask(
            task_id=str(record.get("task_id") or ""),
            request=str(record.get("request") or ""),
            agent_name=str(record.get("agent_name") or "default"),
            workspace=(
                resolve_workspace_ref(record.get("workspace"))
                if record.get("workspace")
                else None
            ),
            notify_channel=notify_channel,
            status=status,
            result=str(record.get("result") or ""),
            error=str(record.get("error") or ""),
            thread_id=str(record.get("thread_id") or ""),
            allowed_tool_names=(
                list(record.get("allowed_tool_names"))
                if record.get("allowed_tool_names") is not None
                else None
            ),
            allowed_skill_names=(
                list(record.get("allowed_skill_names"))
                if record.get("allowed_skill_names") is not None
                else None
            ),
            github_webhook_repository_id=record.get("github_webhook_repository_id"),
            github_manual_repository_id=record.get("github_manual_repository_id"),
            created_at=_parse_timestamp(record.get("created_at")),
            started_at=_parse_timestamp(record.get("started_at")) or None,
            completed_at=_parse_timestamp(record.get("completed_at")) or None,
            task_timeout=record.get("task_timeout"),
            max_retries=int(record.get("max_retries") or 0),
            retry_count=int(record.get("retry_count") or 0),
        )

    async def _persist_task(
        self, task: BackgroundTask, repository: Any | None = None, *, github_delivery_id: str | None = None,
        github_delivery_token: str = "",
    ) -> None:
        from agent.modules.agent_runtime.repository import get_background_task_repository

        notify_channel = task.notify_channel
        repo = repository or get_background_task_repository()
        await repo.upsert(
            task_id=task.task_id,
            thread_id=task.thread_id,
            request=task.request,
            agent_name=task.agent_name,
            working_dir=task.workspace.locator if task.workspace else None,
            workspace=task.workspace,
            notify_platform=notify_channel.platform if notify_channel else "",
            notify_external_id=notify_channel.external_id if notify_channel else "",
            notify_channel_id=notify_channel.channel_id if notify_channel else "",
            status=task.status.value,
            result=task.result,
            error=task.error,
            created_at=task.created_at,
            started_at=task.started_at,
            completed_at=task.completed_at,
            allowed_tool_names=task.allowed_tool_names,
            allowed_skill_names=task.allowed_skill_names,
            github_webhook_repository_id=task.github_webhook_repository_id,
            github_manual_repository_id=task.github_manual_repository_id,
            task_timeout=task.task_timeout,
            max_retries=task.max_retries,
            retry_count=task.retry_count,
            **({
                "github_delivery_id": github_delivery_id, "github_delivery_token": github_delivery_token,
            } if github_delivery_id else {}),
        )

    async def submit(
        self,
        request: str,
        agent_name: str = "default",
        workspace: WorkspaceRef | dict[str, Any] | str | None = None,
        working_dir: str | None = None,
        notify_channel: NotifyChannel | None = None,
        completion_hook: Callable[[BackgroundTask], Awaitable[None]] | None = None,
        cleanup_hook: Callable[[BackgroundTask], Awaitable[None]] | None = None,
        context_compact_threshold: int | None = None,
        allowed_tool_names: list[str] | None = None,
        allowed_skill_names: list[str] | None = None,
        provider: str | None = None,
        model: str | None = None,
        task_timeout: float | None = None,
        max_retries: int = 0,
        github_webhook_repository_id: int | None = None,
        github_manual_repository_id: int | None = None,
        retry_hook: Callable[[BackgroundTask], Awaitable[None]] | None = None,
        github_delivery_id: str | None = None,
        github_delivery_token: str = "",
    ) -> str:
        """Submit a new background task and start it.

        Returns the task_id.
        """
        from agent.modules.agent_runtime.protocol import run_agent_protocol_stream

        if workspace is not None:
            from agent.modules.projects import get_project_workspace_service
            projects = get_project_workspace_service()
            owned = await projects.find_binding(workspace)
            if owned:
                workspace = owned.execution

        task = BackgroundTask(
            request=request,
            agent_name=agent_name,
            workspace=(
                resolve_workspace_ref(workspace if workspace is not None else working_dir)
                if workspace is not None or working_dir
                else None
            ),
            context_compact_threshold=context_compact_threshold,
            allowed_tool_names=list(allowed_tool_names) if allowed_tool_names is not None else None,
            allowed_skill_names=(
                list(allowed_skill_names) if allowed_skill_names is not None else None
            ),
            provider=provider.strip() if provider else None,
            model=model.strip() if model else None,
            notify_channel=notify_channel,
            completion_hook=completion_hook,
            cleanup_hook=cleanup_hook,
            retry_hook=retry_hook,
            task_timeout=task_timeout,
            max_retries=max(0, max_retries),
            github_webhook_repository_id=github_webhook_repository_id,
            github_manual_repository_id=github_manual_repository_id,
        )
        from agent.shared.thread_ids import SessionManager

        task.thread_id = SessionManager.make_thread_id(BACKGROUND_THREAD_PREFIX, "dashboard", task.task_id)

        from agent.modules.conversations import (
            THREAD_KIND_BACKGROUND,
            schedule_conversation_title_generation,
            upsert_conversation_thread,
        )

        if not github_delivery_id:
            await self._persist_task(task)
            await self._remember_task_workspace(task)
        await upsert_conversation_thread(
            thread_id=task.thread_id,
            agent_name=task.agent_name,
            provider=task.provider,
            model=task.model,
            title=task.request,
            kind=THREAD_KIND_BACKGROUND,
            **_task_usage_context(task),
        )
        if github_delivery_id:
            await self._persist_task(
                task, github_delivery_id=github_delivery_id, github_delivery_token=github_delivery_token,
            )
        schedule_conversation_title_generation(
            thread_id=task.thread_id,
            title=task.request,
        )

        with self._lock:
            self._tasks[task.task_id] = task
            self._trim_completed()
        self._publish_task_event(task)

        async_task = asyncio.create_task(
            self._execute(task, run_agent_protocol_stream, remember_workspace=bool(github_delivery_id)),
            name=f"bg-task-{task.task_id}",
        )
        task._async_task = async_task

        logger.info(
            "Background task %s submitted: agent=%s notify=%s request=%r",
            task.task_id,
            agent_name,
            notify_channel.platform if notify_channel else "none",
            request[:80],
        )
        return task.task_id

    async def _remember_task_workspace(self, task: BackgroundTask) -> None:
        if task.workspace is not None:
            try:
                await remember_thread_workspace_ref(task.thread_id, task.workspace)
            except Exception as exc:
                logger.warning("Failed to remember workspace for background task %s: %s", task.task_id, exc)

    async def _execute(self, task: BackgroundTask, run_fn: Any, *, remember_workspace: bool = False) -> None:
        async with AsyncExitStack() as admission:
            await self._execute_attempt(task, run_fn, admission, remember_workspace=remember_workspace)

    async def _execute_attempt(
        self, task: BackgroundTask, run_fn: Any, admission: AsyncExitStack, *, remember_workspace: bool = False,
    ) -> None:
        """Execute the task in the background with timeout and retry support."""
        from agent.modules.agent_runtime.chat_stream_manager import get_chat_stream_manager
        from agent.modules.agent_runtime.runner import track_active_session
        from agent.modules.agent_runtime.workspace_admission import workspace_run
        from agent.modules.conversations import THREAD_KIND_BACKGROUND, upsert_conversation_thread
        from agent.modules.projects import ProjectWorkspaceError

        task.status = TaskStatus.RUNNING
        task.started_at = time.time()
        task._event_sequence = EventSequence()
        try:
            await self._persist_task(task)
        except Exception as exc:
            logger.warning("Failed to persist background task %s start: %s", task.task_id, exc)
        self._publish_task_event(task)

        retrying = False
        failure: BaseException | None = None
        cleanup_ran = False
        terminal_persisted = False

        async def stream(**stream_params):
            nonlocal retrying, failure, cleanup_ran, terminal_persisted
            task._event_sequence = EventSequence(stream_params.get("_run_id"))
            # Track one active session for the whole task lifecycle so the
            # dashboard running state stays stable through the agent run, the
            # completion hook (e.g. GitHub push/PR publishing), and cleanup.
            with track_active_session(task.thread_id, task.agent_name, usage_context=_task_usage_context(task)), background_scope(
                task.task_id, "Background worker", task.thread_id,
            ):
                try:
                    if remember_workspace:
                        await self._remember_task_workspace(task)
                    await admission.enter_async_context(workspace_run({"workspace": task.workspace, "thread_id": task.thread_id}))
                    if task.retry_count and task.retry_hook is not None:
                        await task.retry_hook(task)

                    message_chunks: list[str] = []
                    final_content = ""
                    timeout = task.task_timeout if task.task_timeout and task.task_timeout > 0 else None
                    async with asyncio.timeout(timeout):
                        async for event in self._iter_streamed_task(
                            task, run_fn, stream_run_id=task._event_sequence.run_id,
                        ):
                            self._publish_protocol_event(task, event)
                            projected = application_event(event)
                            if projected is not None:
                                event_type = str(projected.get("type") or "")
                                content = projected.get("content")
                                if event_type == "message" and isinstance(content, str):
                                    message_chunks.append(content)
                                elif event_type == "final" and isinstance(content, str):
                                    final_content = content
                            yield event

                    result = final_content or "".join(message_chunks)
                    task.result = _truncate_stored_text(result)
                    from agent.modules.notifications import active_manager

                    manager = active_manager()
                    if manager and await manager.has_paused_run(task.thread_id):
                        task.status = TaskStatus.WAITING
                        return
                    if task.completion_hook is not None:
                        session_id = current_session_id_var.get()
                        if session_id:
                            get_active_session_registry().update_step(
                                session_id,
                                SESSION_STEP_FINALIZING,
                            )
                        await task.completion_hook(task)
                    task.status = TaskStatus.COMPLETED
                    logger.info("Background task %s completed successfully.", task.task_id)
                except asyncio.TimeoutError as exc:
                    task.retry_count += 1
                    if task.retry_count <= task.max_retries:
                        logger.warning(
                            "Background task %s timed out (attempt %d/%d), retrying...",
                            task.task_id,
                            task.retry_count,
                            task.max_retries,
                        )
                        task.status = TaskStatus.PENDING
                        task.started_at = None
                        task.error = ""
                        retrying = True
                        return

                    task.status = TaskStatus.FAILED
                    failure = exc
                    task.error = f"Task timed out after {task.task_timeout}s"
                    error_payload = {"type": "error", "content": task.error}
                    self._publish_error_event(task, error_payload)
                    yield protocol_event("custom:k41", {**error_payload, "projection": "ui"})
                    logger.error(
                        "Background task %s timed out after %d retries.",
                        task.task_id,
                        task.max_retries,
                    )
                except asyncio.CancelledError:
                    task.status = TaskStatus.CANCELLED
                    task.error = "Task was cancelled."
                    self._publish_error_event(task, {"type": "error", "content": task.error})
                    logger.info("Background task %s was cancelled.", task.task_id)
                    raise
                except BaseException as exc:
                    from agent.shared.infrastructure.errors import classify_agent_error

                    completion_failed = isinstance(exc, BackgroundTaskCompletionError)
                    if completion_failed:
                        error_code = "completion_failed"
                        error_message = str(exc)
                    elif isinstance(exc, ProjectWorkspaceError):
                        error_code = exc.code
                        error_message = str(exc)
                    else:
                        agent_error = classify_agent_error(exc)
                        error_code = agent_error.code
                        error_message = agent_error.message
                    if not completion_failed:
                        task.retry_count += 1
                    if not completion_failed and task.retry_count <= task.max_retries:
                        logger.warning(
                            "Background task %s failed (attempt %d/%d), retrying: %s",
                            task.task_id,
                            task.retry_count,
                            task.max_retries,
                            exc,
                        )
                        task.status = TaskStatus.PENDING
                        task.started_at = None
                        task.error = ""
                        retrying = True
                        return

                    task.status = TaskStatus.FAILED
                    failure = exc
                    task.error = _truncate_stored_text(error_message)
                    error_payload = {
                        "type": "error",
                        "code": error_code,
                        "content": error_message,
                    }
                    self._publish_error_event(task, error_payload)
                    yield protocol_event("custom:k41", {**error_payload, "projection": "ui"})
                    logger.error(
                        "Background task %s failed: %s",
                        task.task_id,
                        exc,
                        exc_info=True,
                    )
                    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                        raise
                finally:
                    if retrying:
                        try:
                            await self._persist_task(task)
                        except Exception:
                            pass
                    elif task.status == TaskStatus.WAITING:
                        await self._persist_task(task)
                        self._publish_done_event(task)
                    else:
                        task.completed_at = time.time()
                        try:
                            await self._persist_task(task)
                            await upsert_conversation_thread(
                                thread_id=task.thread_id,
                                agent_name=task.agent_name,
                                provider=task.provider,
                                model=task.model,
                                title=task.request,
                                kind=THREAD_KIND_BACKGROUND,
                            )
                        except Exception as exc:
                            logger.warning("Failed to persist background task %s completion: %s", task.task_id, exc)
                        terminal_persisted = True
                        self._publish_done_event(task)
                        try:
                            covered = False
                            if failure is not None:
                                destination = task.notify_channel
                                covered = await report_failure(
                                    task.task_id, "Background worker", task.thread_id, error=failure,
                                    destination=(destination.platform, destination.external_id) if destination else None,
                                )
                            if not covered:
                                await self._notify_completion(task)
                        except Exception:
                            logger.warning("Failed to notify completion for background task %s.", task.task_id, exc_info=True)
                        finally:
                            if task.cleanup_hook is not None:
                                cleanup_ran = True
                                try:
                                    await task.cleanup_hook(task)
                                except Exception as exc:
                                    logger.warning(
                                        "Cleanup hook for background task %s failed: %s",
                                        task.task_id,
                                        exc,
                                    )

        session = None
        try:
            session = await get_chat_stream_manager().start_if_idle(
                task.thread_id,
                {
                    "thread_id": task.thread_id,
                    "agent_name": task.agent_name,
                    "usage_context": _task_usage_context(task),
                },
                run_fn=stream,
            )
            if session is None:
                raise RuntimeError(f"Background task thread '{task.thread_id}' is already running.")
            await asyncio.shield(session.task)
        except asyncio.CancelledError:
            if session is not None and not session.done:
                session.cancel(force=True)
                await asyncio.gather(session.task, return_exceptions=True)
            if not terminal_persisted and task.status not in (
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.WAITING,
            ):
                task.status = TaskStatus.CANCELLED
                task.error = task.error or "Task was cancelled."
                task.completed_at = task.completed_at or time.time()
                try:
                    await self._persist_task(task)
                except Exception:
                    pass
                self._publish_done_event(task)
            if not cleanup_ran and task.cleanup_hook is not None:
                try:
                    await task.cleanup_hook(task)
                except Exception as exc:
                    logger.warning("Cleanup hook for background task %s failed: %s", task.task_id, exc)
        except BaseException as exc:
            task.status = TaskStatus.FAILED
            task.error = _truncate_stored_text(str(exc))
            task.completed_at = time.time()
            try:
                await self._persist_task(task)
            except Exception:
                pass
            self._publish_done_event(task)
            if not cleanup_ran and task.cleanup_hook is not None:
                try:
                    await task.cleanup_hook(task)
                except Exception as hook_exc:
                    logger.warning("Cleanup hook for background task %s failed: %s", task.task_id, hook_exc)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
        finally:
            if retrying and task.status == TaskStatus.PENDING:
                await admission.aclose()
            with self._lock:
                self._trim_completed()
                if retrying and task.status == TaskStatus.PENDING:
                    # Start the next attempt only after this attempt has settled.
                    task._async_task = asyncio.create_task(
                        self._execute(task, run_fn, remember_workspace=remember_workspace),
                        name=f"bg-task-{task.task_id}-retry-{task.retry_count}",
                    )
                elif task._async_task is asyncio.current_task():
                    task._async_task = None
            self._publish_task_event(task)

    async def settle_paused(self, thread_id, status, *, result="", error="", failure=None) -> bool:
        with self._lock:
            task = next((value for value in self._tasks.values()
                         if value.thread_id == thread_id and value.status == TaskStatus.WAITING), None)
            if task is None or status == "waiting":
                return False
            _apply_paused_outcome(task, status, result=result, error=error, completed_at=time.time())
        try:
            if task.status == TaskStatus.COMPLETED and task.completion_hook is not None:
                await task.completion_hook(task)
        except Exception as exc:
            task.status = TaskStatus.FAILED
            task.error = str(exc)
            failure = exc
        finally:
            try:
                await self._persist_task(task)
                self._publish_done_event(task)
                self._publish_task_event(task)
                destination = task.notify_channel
                covered = task.status == TaskStatus.FAILED and await report_failure(
                    task.task_id, "Background worker", task.thread_id, error=failure or RuntimeError(task.error),
                    destination=(destination.platform, destination.external_id) if destination else None,
                )
                if not covered:
                    await self._notify_completion(task)
            finally:
                if task.cleanup_hook is not None:
                    try:
                        await task.cleanup_hook(task)
                    except Exception:
                        logger.warning("Failed to clean up resumed background task %s.", task.task_id, exc_info=True)
        return True

    def mark_recovered_failure(self, task_id: str, *, error: str, completed_at: float) -> None:
        """Sync an externally recovered task failure into the in-memory registry."""
        with self._lock:
            task = self._tasks.get(task_id)
            if (
                task is None
                or task._async_task is not None
                or task.status not in (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.WAITING)
            ):
                return
            task.status = TaskStatus.FAILED
            task.error = _truncate_stored_text(error)
            task.completed_at = completed_at
            self._trim_completed()
        self._publish_done_event(task)
        self._publish_task_event(task)

    async def _iter_streamed_task(
        self, task: BackgroundTask, run_fn: Any, *, stream_run_id: str | None = None,
    ):
        from contextlib import aclosing

        from agent.modules.projects import get_project_workspace_service

        projects = get_project_workspace_service()
        binding = await projects.find_binding(task.workspace, thread_id=task.thread_id)
        if binding:
            task.workspace = binding.execution

        async with aclosing(
            run_fn(
                _run_id=stream_run_id or task._event_sequence.run_id,
                user_input=task.request,
                thread_id=task.thread_id,
                agent_name=task.agent_name,
                workspace=task.workspace,
                context_compact_threshold=task.context_compact_threshold,
                allowed_tool_names=task.allowed_tool_names,
                allowed_skill_names=task.allowed_skill_names,
                provider=task.provider,
                model=task.model,
                usage_context=_task_usage_context(task),
            )
        ) as events:
            async for event in events:
                yield event

    async def _notify_completion(self, task: BackgroundTask) -> None:
        """Inject results into the user's thread and send a push notification."""
        if task.notify_channel is None:
            return

        # Inject message pair into user's conversation thread so they can
        # continue chatting from the task context.
        if task.status == TaskStatus.COMPLETED and task.result:
            await self._inject_into_user_thread(task)

        request_preview = task.request[:200]
        notification_mode = "html"
        if task.status == TaskStatus.COMPLETED:
            message = (
                f"**\u2705 Task completed**\n"
                f"**Request:** {request_preview}\n\n"
                f"**Result:**\n{task.result[:1000]}"
            )
            notification_mode = "markdown"
        elif task.status == TaskStatus.FAILED:
            message = (
                f"<b>\u274c Task failed</b>\n"
                f"<b>Request:</b> {escape_html(request_preview)}\n\n"
                f"<b>Error:</b> {escape_html(task.error[:500])}"
            )
        elif task.status == TaskStatus.CANCELLED:
            message = (
                f"<b>\u26a0\ufe0f Task cancelled</b>\n"
                f"<b>Request:</b> {escape_html(request_preview)}"
            )
        else:
            return

        await _send_notification(
            platform=task.notify_channel.platform,
            external_id=task.notify_channel.external_id,
            message=message,
            mode=notification_mode,
        )

    async def _inject_into_user_thread(self, task: BackgroundTask) -> None:
        """Inject the task request/result as a message pair into the user's thread.

        This allows the user to continue chatting from the task context
        on their preferred channel (Telegram, Discord, etc.).
        """
        from agent.shared.thread_ids import SessionManager
        from agent.modules.conversations import inject_agent_message_pair

        channel = task.notify_channel
        user_thread_id = SessionManager.make_thread_id(
            channel.platform, channel.external_id, channel.channel_id
        )

        try:
            await inject_agent_message_pair(
                thread_id=user_thread_id,
                human_content=f"[Background Task]\n{task.request}",
                ai_content=task.result,
            )
            logger.info(
                "Injected background task %s results into thread %s.",
                task.task_id,
                user_thread_id,
            )
        except Exception as exc:
            logger.error(
                "Failed to inject task %s results into thread %s: %s",
                task.task_id,
                user_thread_id,
                exc,
            )

    def get(self, task_id: str) -> dict[str, Any] | None:
        """Return a single task as a dict, or None."""
        with self._lock:
            task = self._tasks.get(task_id)
        return task.to_dict() if task else None

    def get_by_thread_id(self, thread_id: str) -> dict[str, Any] | None:
        """Return a task by its conversation thread ID, or None."""
        with self._lock:
            task = next(
                (task for task in self._tasks.values() if task.thread_id == thread_id),
                None,
            )
        return task.to_dict() if task else None

    def get_active_github_repository(self, thread_id: str) -> tuple[int, bool] | None:
        """Return the repository ID and whether the active task came from a webhook."""
        with self._lock:
            for task in self._tasks.values():
                if task.thread_id != thread_id or task.status not in (TaskStatus.RUNNING, TaskStatus.WAITING):
                    continue
                if task.github_webhook_repository_id is not None:
                    return task.github_webhook_repository_id, True
                if task.github_manual_repository_id is not None:
                    return task.github_manual_repository_id, False
        return None

    def subscribe(self, thread_id: str) -> asyncio.Queue[dict[str, Any]]:
        """Subscribe to live events for a background task thread."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=TASK_EVENT_QUEUE_SIZE)
        with self._lock:
            self._subscribers.setdefault(thread_id, set()).add(queue)
        return queue

    def unsubscribe(self, thread_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a live event subscription."""
        with self._lock:
            subscribers = self._subscribers.get(thread_id)
            if subscribers is None:
                return
            subscribers.discard(queue)
            if not subscribers:
                self._subscribers.pop(thread_id, None)

    def list_all(self, *, limit: int | None = 50, offset: int = 0) -> list[dict[str, Any]]:
        """Serialize a page, newest first; None is reserved for internal aggregates."""
        if (limit is not None and limit < 1) or offset < 0:
            raise ValueError("Limit must be positive and offset must be non-negative.")
        with self._lock:
            tasks = list(self._tasks.values())
        tasks.sort(key=lambda t: t.created_at, reverse=True)
        end = offset + limit if limit is not None else None
        return [t.to_dict() for t in tasks[offset:end]]

    def count(self) -> int:
        """Return the number of tasks currently held in memory."""
        with self._lock:
            return len(self._tasks)

    def cancel(self, task_id: str) -> str:
        """Cancel a running task and return the outcome."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return "not_found"
            if task._async_task and not task._async_task.done():
                task._async_task.cancel()
                return "cancelled"
        return "not_running"

    async def remove(self, task_id: str) -> bool:
        """Remove a completed/failed task from history."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False
            if task.status in (TaskStatus.RUNNING, TaskStatus.PENDING, TaskStatus.WAITING):
                return False
            thread_id = task.thread_id

        from agent.modules.agent_runtime.repository import get_background_task_repository
        from agent.modules.conversations import mark_conversation_thread_deleted
        from agent.modules.tools import stop_thread_processes
        from agent.modules.workspaces import delete_thread_workspace
        from agent.modules.workflows import delete_workflow_thread_tree

        await get_background_task_repository().mark_deleted(task_id)
        if thread_id:
            stop_thread_processes(thread_id)
            await delete_thread_workspace(thread_id)
            await mark_conversation_thread_deleted(thread_id)
            await delete_workflow_thread_tree(thread_id)

        with self._lock:
            current = self._tasks.get(task_id)
            if current is task and current.status not in (TaskStatus.RUNNING, TaskStatus.PENDING):
                del self._tasks[task_id]
        return True

    def count_by_status(self) -> dict[str, int]:
        """Return counts grouped by status."""
        counts: dict[str, int] = {}
        with self._lock:
            for task in self._tasks.values():
                key = task.status.value
                counts[key] = counts.get(key, 0) + 1
        return counts

    def _trim_completed(self) -> None:
        """Trim old completed/failed tasks to keep memory bounded."""
        completed = [
            t
            for t in self._tasks.values()
            if t.status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED)
        ]
        if len(completed) <= MAX_COMPLETED_TASKS:
            return
        completed.sort(key=lambda t: t.completed_at or 0)
        excess = len(completed) - MAX_COMPLETED_TASKS
        for task in completed[:excess]:
            self._tasks.pop(task.task_id, None)

    def _publish_error_event(self, task: BackgroundTask, event: dict[str, Any]) -> None:
        self._publish_protocol_event(task, protocol_event(
            "custom:k41", {**event, "projection": "ui"},
        ))

    def _publish_protocol_event(self, task: BackgroundTask, event: dict[str, Any]) -> None:
        self._publish_event(task.thread_id, "agent", task._event_sequence.stamp(event))

    def _publish_task_event(self, task: BackgroundTask) -> None:
        self._publish_event(task.thread_id, "task", {"task": task.to_dict()})

    def _publish_done_event(self, task: BackgroundTask) -> None:
        self._publish_event(task.thread_id, "done", {"task": task.to_dict()})

    def _publish_event(self, thread_id: str, event_name: str, data: dict[str, Any]) -> None:
        if not thread_id:
            return
        with self._lock:
            subscribers = list(self._subscribers.get(thread_id, ()))

        payload = {"event": event_name, "data": data}
        for queue in subscribers:
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(payload)
                except asyncio.QueueFull:
                    pass


def get_background_task_manager(container=None) -> BackgroundTaskManager:
    """Return container-scoped background task manager."""
    from agent.bootstrap.container import require_active_container

    return require_active_container(container).task_manager


__all__ = [
    "BackgroundTask",
    "BackgroundTaskManager",
    "NotifyChannel",
    "TASK_EVENT_QUEUE_SIZE",
    "TaskStatus",
    "get_background_task_manager",
]
