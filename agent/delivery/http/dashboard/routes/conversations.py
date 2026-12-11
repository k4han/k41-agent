from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, Any, Literal

from agent.shared.thread_ids import resolve_thread_id

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from agent.modules.admin_auth import get_current_admin

from agent.delivery.http.dashboard.routes.helpers.sse import (
    SSE_HEARTBEAT_SECONDS,
    active_session_for_thread,
    is_active_background_task,
    sse_event,
)
from agent.delivery.http.dashboard.routes.helpers.workspace import (
    NO_WORKSPACE_KEY,
    NO_WORKSPACE_LABEL,
    workspace_ref_for_thread,
)
from agent.modules.agent_runtime import (
    get_active_session_registry,
    get_background_task_manager,
    get_background_task_repository,
)
from agent.modules.conversations import (
    CheckpointNotFoundError,
    CompactionConflictError,
    CompactionSummaryError,
    ConversationHistoryUnavailableError,
    ConversationForkConflictError,
    THREAD_KIND_BACKGROUND,
    compact_conversation_thread,
    fork_conversation_thread,
    get_checkpoint_stats,
    get_conversation_thread,
    get_thread_message_actions_page,
    get_thread_messages,
    get_thread_messages_page,
    get_thread_resume_error,
    get_thread_tool_output,
    has_pending_interrupt,
    list_background_threads_with_stats,
    list_conversation_projects,
    list_project_threads,
    list_user_threads_with_stats,
    mark_conversation_thread_deleted,
    parse_thread_metadata,
    rename_conversation_thread,
)
from agent.modules.tools import stop_thread_processes
from agent.modules.workspaces import (
    bind_workspace_ref,
    delete_thread_workspace,
    get_thread_workspace_refs,
    is_temp_workspace,
    resolve_workspace_ref,
)
from agent.modules.workflows import delete_workflow_thread_tree

logger = logging.getLogger(__name__)

router = APIRouter()


class RenameThreadBody(BaseModel):
    """Request body for renaming a conversation thread."""

    title: str = Field(..., min_length=1, max_length=255, description="New title for the thread (1-255 characters).")


class CompactThreadBody(BaseModel):
    """Request body for compacting a conversation thread."""

    keep_recent_messages: int | None = Field(
        default=None,
        ge=2,
        le=50,
        description="Number of recent messages to keep intact (default: configured value or 6).",
    )


class ForkThreadBody(BaseModel):
    """Identify a persisted assistant answer to copy into a new conversation."""

    source_checkpoint_id: str = Field(min_length=1, max_length=255)
    message_index: int = Field(ge=0)


def _parse_thread_id_safe(thread_id: str) -> dict[str, str]:
    return parse_thread_metadata(thread_id)


def _workspace_summary(workspace: Any | None) -> dict[str, Any]:
    if workspace is None:
        return {
            "workspace": None,
            "workspace_key": NO_WORKSPACE_KEY,
            "workspace_label": NO_WORKSPACE_LABEL,
        }
    binding = bind_workspace_ref(workspace)
    if is_temp_workspace(workspace):
        # Group session-owned directories without sharing their bindings.
        return {
            "workspace": binding.model_dump(),
            "workspace_key": NO_WORKSPACE_KEY,
            "workspace_label": NO_WORKSPACE_LABEL,
        }
    return {
        "workspace": binding.model_dump(),
        "workspace_key": binding.scope.key,
        "workspace_label": binding.scope.label,
    }


async def _attach_workspace_summaries(
    threads: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not threads:
        return threads

    thread_ids = [str(thread.get("thread_id") or "") for thread in threads]
    try:
        workspaces = await get_thread_workspace_refs(thread_ids)
    except Exception as exc:
        logger.warning("Failed to list thread workspaces: %s", exc)
        workspaces = {}

    workspaces = dict(workspaces)
    for thread_id in thread_ids:
        if thread_id in workspaces:
            continue
        try:
            task = get_background_task_manager().get_by_thread_id(thread_id)
        except Exception as exc:
            logger.debug(
                "Failed to load background task workspace for thread %s: %s",
                thread_id,
                exc,
            )
            continue
        task_workspace = (task or {}).get("workspace")
        if task_workspace:
            workspaces[thread_id] = resolve_workspace_ref(task_workspace)

    return [
        {
            **thread,
            **_workspace_summary(workspaces.get(str(thread.get("thread_id") or ""))),
        }
        for thread in threads
    ]


async def _list_threads_from_db(
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    threads = await list_user_threads_with_stats(limit=limit, offset=offset)
    return await _attach_workspace_summaries(threads)


async def _list_background_threads_from_db(
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    return await list_background_threads_with_stats(limit=limit, offset=offset)


@router.get("/dashboard-api/nav-projects")
async def get_nav_projects(
    limit: int = Query(default=20, ge=1, le=100, description="Max projects to return."),
    after: str | None = Query(default=None, max_length=16384, description="Project cursor from the previous page."),
    active_thread_id: str = Query(default="", max_length=512),
) -> dict[str, Any]:
    """List projects with four conversation previews each for navigation."""
    try:
        running_thread_ids = [session["thread_id"] for session in get_active_session_registry().list_active()]
        return await list_conversation_projects(
            limit=limit, after=after, active_thread_id=active_thread_id, running_thread_ids=running_thread_ids,
        )
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        logger.exception("Failed to load navigation projects")
        raise HTTPException(status_code=503, detail="Project navigation is temporarily unavailable.") from exc


@router.get("/dashboard-api/nav-projects/threads")
async def get_nav_project_threads(
    project_key: str = Query(min_length=1, max_length=4096),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Load more conversations inline for a navigation project."""
    try:
        return await list_project_threads(project_key=project_key, limit=limit, offset=offset)
    except Exception as exc:
        logger.exception("Failed to load project conversations")
        raise HTTPException(status_code=503, detail="Project conversations are temporarily unavailable.") from exc


@router.get("/dashboard-api/chat-history")
async def get_chat_history(
    limit: int | None = Query(default=None, ge=1, le=100, description="Max threads to return."),
    offset: int = Query(default=0, ge=0, description="Number of threads to skip."),
) -> dict[str, Any]:
    """List conversation threads with pagination."""
    started = time.perf_counter()
    fetch_limit = limit + 1 if limit is not None else None
    threads = await _list_threads_from_db(limit=fetch_limit, offset=offset)
    has_more = limit is not None and len(threads) > limit

    if limit is not None:
        threads = threads[:limit]

    payload = {
        "threads": threads,
        "has_more": has_more,
        "next_offset": offset + len(threads),
    }
    logger.debug(
        "Dashboard chat history loaded in %.1fms (limit=%s, offset=%s, rows=%d, has_more=%s)",
        (time.perf_counter() - started) * 1000,
        limit,
        offset,
        len(threads),
        has_more,
    )
    return payload


@router.get("/dashboard-api/chat-history/{thread_id:path}")
async def get_chat_thread_messages(
    thread_id: str,
    checkpoint_id: str | None = Query(default=None, min_length=1, description="Specific checkpoint ID to load."),
    admin: str = Depends(get_current_admin),
    limit: Annotated[int, Query(ge=1, le=500, description="Max messages to return.")] = 100,
    before: Annotated[int | None, Query(ge=0, description="Load messages before this absolute index.")] = None,
    view: Annotated[Literal["full", "messages", "actions"], Query()] = "full",
    tool_output: Annotated[Literal["inline", "preview"], Query()] = "inline",
) -> dict[str, Any]:
    """Get recent messages and metadata, with older pages pinned to a checkpoint."""
    if view == "actions" and not checkpoint_id:
        raise HTTPException(status_code=422, detail="checkpoint_id is required when loading message actions.")
    if before is not None and not checkpoint_id:
        raise HTTPException(status_code=422, detail="checkpoint_id is required when loading earlier messages.")
    thread_id = resolve_thread_id(thread_id)
    try:
        if view == "actions" and checkpoint_id:
            actions = await get_thread_message_actions_page(thread_id, checkpoint_id=checkpoint_id, limit=limit, before=before)
            return {"thread_id": thread_id, **actions}
        if view == "messages" and tool_output == "preview" and before is not None:
            page = await get_thread_messages_page(
                thread_id, checkpoint_id=checkpoint_id, limit=limit, before=before, preview_tool_outputs=True,
            )
            return {"thread_id": thread_id, **page}
        page, metadata, workspace = await asyncio.gather(
            get_thread_messages_page(
                thread_id,
                checkpoint_id=checkpoint_id,
                include_branch_metadata=view == "full",
                limit=limit,
                before=before,
                **({"preview_tool_outputs": True} if tool_output == "preview" else {}),
            ),
            get_conversation_thread(thread_id),
            workspace_ref_for_thread(thread_id, include_default=False),
        )
    except CheckpointNotFoundError:
        raise HTTPException(status_code=404, detail="Checkpoint not found.") from None
    except ConversationHistoryUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    active_checkpoint_id = page["active_checkpoint_id"]
    parsed = metadata or _parse_thread_id_safe(thread_id)
    agent_name = str(parsed.get("agent_name") or "default")
    from agent.modules.agent_runtime import get_pending_chat_requests
    from agent.bootstrap.container import require_active_container
    container = require_active_container()
    # Permission and continuation state must use the checkpoint selected above.
    lookups = [
        get_pending_chat_requests(thread_id, checkpoint_id=active_checkpoint_id, agent_name=agent_name),
        get_thread_resume_error(
            thread_id,
            agent_name=agent_name,
            checkpoint_id=active_checkpoint_id,
        ),
    ]
    if container.persistence_ready:
        # Browser control belongs to the live thread, even when viewing an older checkpoint.
        lookups.append(container.browser_service.owned_handoff(thread_id, f"admin:{admin}"))
    pending_requests, resume_error, *handoffs = await asyncio.gather(*lookups)
    handoff = handoffs[0] if handoffs else None
    return {
        "thread_id": thread_id,
        "pending_requests": pending_requests,
        **({"pending_browser_handoffs": [handoff]} if handoff else {}),
        "resume_error": resume_error,
        "workspace": workspace.model_dump() if workspace else None,
        **parsed,
        **page,
    }


@router.get("/dashboard-api/chat-tool-output/{thread_id:path}")
async def get_chat_tool_output(
    thread_id: str,
    checkpoint_id: Annotated[str, Query(min_length=1)],
    message_index: Annotated[int, Query(ge=0)],
    admin: str = Depends(get_current_admin),
) -> dict[str, str]:
    try:
        content = await get_thread_tool_output(thread_id, checkpoint_id=checkpoint_id, message_index=message_index)
    except CheckpointNotFoundError:
        content = None
    except ConversationHistoryUnavailableError as exc:
        raise HTTPException(503, detail=str(exc)) from None
    if content is None:
        raise HTTPException(404, detail="Tool output not found.")
    return {"content": content}


@router.patch("/dashboard-api/chat-history/{thread_id:path}")
async def rename_chat_thread(
    thread_id: str,
    body: RenameThreadBody,
) -> dict[str, Any]:
    """Rename a conversation thread."""
    thread_id = resolve_thread_id(thread_id)
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Thread title cannot be empty.")

    metadata = await rename_conversation_thread(thread_id, title)
    stats = await get_checkpoint_stats(thread_id)
    workspace = await workspace_ref_for_thread(thread_id, include_default=False)
    return {
        **metadata,
        **stats,
        **_workspace_summary(workspace),
    }


@router.delete("/dashboard-api/chat-history/{thread_id:path}")
async def delete_chat_thread(thread_id: str) -> dict[str, str]:
    """Delete a conversation thread and all its checkpoints."""
    thread_id = resolve_thread_id(thread_id)
    from agent.bootstrap.container import get_active_container
    from agent.modules.notifications import active_manager

    container = get_active_container()
    if container is not None:
        await container.chat_stream_manager.discard_message_queue(thread_id)
    manager = active_manager()
    if manager:
        await manager.invalidate(thread_id)
    stop_thread_processes(thread_id)
    await delete_thread_workspace(thread_id)
    await mark_conversation_thread_deleted(thread_id)
    await delete_workflow_thread_tree(thread_id)
    return {"status": "deleted", "thread_id": thread_id}


@router.post("/dashboard-api/chat-history/{thread_id:path}/fork", status_code=201)
async def fork_chat_thread(thread_id: str, body: ForkThreadBody) -> dict[str, Any]:
    """Create an independent conversation ending at a saved assistant answer."""
    try:
        return await fork_conversation_thread(
            thread_id, source_checkpoint_id=body.source_checkpoint_id, message_index=body.message_index,
        )
    except CheckpointNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConversationForkConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ConversationHistoryUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except OSError as exc:
        logger.exception("Failed to copy files while forking conversation %s", thread_id)
        raise HTTPException(status_code=503, detail="Conversation files could not be copied. Please try again.") from exc
    except Exception as exc:
        from agent.modules.projects import ProjectWorkspaceError
        from agent.delivery.http.dashboard.routes.helpers.workspace import workspace_http_error

        if isinstance(exc, ProjectWorkspaceError):
            raise workspace_http_error(exc) from exc
        logger.exception("Failed to fork conversation %s", thread_id)
        raise HTTPException(status_code=503, detail="The conversation could not be forked. Please try again.") from exc


@router.post("/dashboard-api/chat-history/{thread_id:path}/compact")
async def compact_chat_thread(
    thread_id: str,
    body: CompactThreadBody = CompactThreadBody(),
) -> dict[str, Any]:
    """Compact older messages in a conversation thread into a summary."""
    thread_id = resolve_thread_id(thread_id)
    if active_session_for_thread(thread_id) is not None:
        raise HTTPException(status_code=409, detail="Cannot compact while agent is running.")
    try:
        running_task = get_background_task_manager().get_by_thread_id(thread_id)
    except Exception:
        running_task = None
    if is_active_background_task(running_task):
        raise HTTPException(status_code=409, detail="Cannot compact while agent is running.")
    try:
        if await has_pending_interrupt(thread_id):
            raise HTTPException(
                status_code=409,
                detail="Cannot compact while conversation is awaiting user input.",
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.debug("Failed to check pending interrupt for thread %s: %s", thread_id, exc)
    try:
        result = await compact_conversation_thread(
            thread_id,
            keep_recent_messages=body.keep_recent_messages,
        )
    except CompactionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CompactionSummaryError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to compact conversation thread %s: %s", thread_id, exc)
        raise HTTPException(status_code=500, detail="Failed to compact conversation thread.") from exc

    try:
        metadata = await get_conversation_thread(thread_id)
        parsed = metadata or _parse_thread_id_safe(thread_id)
        workspace = await workspace_ref_for_thread(thread_id, include_default=False)
    except Exception as exc:
        logger.warning("Failed to load thread metadata after compaction for %s: %s", thread_id, exc)
        parsed = _parse_thread_id_safe(thread_id)
        workspace = None

    return {
        **result,
        "workspace": workspace.model_dump() if workspace else None,
        **parsed,
    }


# --- background task conversation endpoints -------------------------------------------


@router.get("/dashboard-api/background-tasks")
async def list_background_task_threads(
    limit: int | None = Query(default=None, ge=1, le=100, description="Max tasks to return."),
    offset: int = Query(default=0, ge=0, description="Number of tasks to skip."),
) -> dict[str, Any]:
    """List background task threads with pagination."""
    fetch_limit = limit + 1 if limit is not None else None
    threads = await _list_background_threads_from_db(limit=fetch_limit, offset=offset)
    has_more = limit is not None and len(threads) > limit

    if limit is not None:
        threads = threads[:limit]

    return {
        "tasks": threads,
        "has_more": has_more,
        "next_offset": offset + len(threads),
    }


@router.get("/dashboard-api/background-tasks/{thread_id:path}")
async def get_background_task_messages(thread_id: str) -> dict[str, Any]:
    """Get all messages for a specific background task thread."""
    thread_id = resolve_thread_id(thread_id)
    try:
        messages = await get_thread_messages(thread_id)
    except ConversationHistoryUnavailableError:
        messages = []

    metadata = await get_conversation_thread(thread_id)
    parsed = metadata or _parse_thread_id_safe(thread_id)
    workspace = await workspace_ref_for_thread(thread_id, include_default=False)
    return {
        "thread_id": thread_id,
        "messages": messages,
        "workspace": workspace.model_dump() if workspace else None,
        **parsed,
    }


async def _get_background_task_stream_metadata(
    thread_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    thread_id = resolve_thread_id(thread_id)
    manager = get_background_task_manager()
    task = manager.get_by_thread_id(thread_id)
    metadata = await get_conversation_thread(thread_id)
    if task is None and (
        metadata is None or metadata.get("kind") != THREAD_KIND_BACKGROUND
    ):
        raise HTTPException(
            status_code=404,
            detail=f"Background task thread '{thread_id}' not found.",
        )
    return task, metadata


async def _get_thread_messages_for_stream(thread_id: str) -> list[dict[str, Any]]:
    thread_id = resolve_thread_id(thread_id)
    try:
        return await get_thread_messages(thread_id)
    except ConversationHistoryUnavailableError:
        return []


async def _background_task_snapshot(
    thread_id: str,
    *,
    task: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    thread_id = resolve_thread_id(thread_id)
    manager = get_background_task_manager()
    current_task = task if task is not None else manager.get_by_thread_id(thread_id)
    parsed = metadata or _parse_thread_id_safe(thread_id)
    if current_task is not None:
        parsed = {**parsed, "kind": THREAD_KIND_BACKGROUND}

    workspace = await workspace_ref_for_thread(thread_id)
    return {
        "thread_id": thread_id,
        "messages": await _get_thread_messages_for_stream(thread_id),
        "task": current_task,
        "active_session": active_session_for_thread(thread_id),
        "workspace": workspace.model_dump() if workspace else None,
        **parsed,
    }


@router.get("/dashboard-api/background-task-events")
async def stream_background_task_events(
    thread_id: str = Query(..., min_length=1, description="Background task thread ID to stream events for."),
) -> StreamingResponse:
    """Stream real-time events (messages, status updates) for a background task via SSE."""
    thread_id = resolve_thread_id(thread_id)
    manager = get_background_task_manager()
    task, metadata = await _get_background_task_stream_metadata(thread_id)
    queue = manager.subscribe(thread_id)
    try:
        initial_snapshot = await _background_task_snapshot(
            thread_id,
            task=task,
            metadata=metadata,
        )
    except Exception:
        manager.unsubscribe(thread_id, queue)
        raise

    async def event_generator():
        try:
            yield sse_event("snapshot", initial_snapshot)
            latest_task = initial_snapshot.get("task")
            if not is_active_background_task(latest_task):
                yield sse_event("done", {"task": latest_task})
                return

            while True:
                try:
                    event = await asyncio.wait_for(
                        queue.get(),
                        timeout=SSE_HEARTBEAT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    latest_task = manager.get_by_thread_id(thread_id)
                    yield sse_event("heartbeat", {})
                    if not is_active_background_task(latest_task):
                        yield sse_event("done", {"task": latest_task})
                        return
                    continue

                event_name = str(event.get("event") or "message")
                event_data = event.get("data")
                yield sse_event(
                    event_name,
                    event_data if isinstance(event_data, dict) else {},
                )
                if event_name == "done":
                    return
        finally:
            manager.unsubscribe(thread_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.delete("/dashboard-api/background-tasks/{thread_id:path}")
async def delete_background_task_thread(thread_id: str) -> dict[str, str]:
    """Delete a background task thread and its associated resources."""
    thread_id = resolve_thread_id(thread_id)
    stop_thread_processes(thread_id)
    await delete_thread_workspace(thread_id)
    await get_background_task_repository().mark_deleted_by_thread_id(thread_id)
    await mark_conversation_thread_deleted(thread_id)
    await delete_workflow_thread_tree(thread_id)
    return {"status": "deleted", "thread_id": thread_id}
