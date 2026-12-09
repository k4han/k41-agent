"""Dashboard terminals and their ticket-authenticated WebSocket transport."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.bootstrap.container import get_container
from agent.delivery.http.dashboard.routes.browser import origin_allowed
from agent.delivery.http.dashboard.routes.helpers.workspace import workspace_http_error, workspace_ref_for_thread
from agent.modules.admin_auth import AdminSession, get_current_admin, get_current_admin_session
from agent.modules.projects import get_project_workspace_service
from agent.modules.tools import CodingError
from agent.modules.workspaces import MAX_TERMINAL_FRAME, TerminalError, TerminalTarget, get_terminal_service, resolve_workspace_ref, root_thread_id

logger = logging.getLogger(__name__)
BASE_PATH = "/dashboard-api/workspace/terminals"
SEND_TIMEOUT = 5
AUTH_CHECK_INTERVAL = 1

router = APIRouter(prefix=BASE_PATH)
viewer_router = APIRouter()


class TerminalSelection(BaseModel):
    thread_id: str | None = None
    backend: str | None = None
    locator: str | None = None
    root: str | None = None
    project_id: int | None = Field(default=None, ge=1)
    project_workspace_id: int | None = Field(default=None, ge=1)
    runtime_generation: int | None = Field(default=None, ge=1)


class TerminalSize(BaseModel):
    cols: int = Field(default=80, ge=2, le=500, strict=True)
    rows: int = Field(default=24, ge=2, le=500, strict=True)
    model_config = ConfigDict(extra="forbid")


class TerminalResize(TerminalSize):
    type: Literal["resize"]
    cols: int = Field(ge=2, le=500, strict=True)
    rows: int = Field(ge=2, le=500, strict=True)


Selection = Annotated[TerminalSelection, Query()]
Admin = Annotated[str, Depends(get_current_admin)]
AuthenticatedAdmin = Annotated[AdminSession, Depends(get_current_admin_session)]

HTTP_STATUS = {
    "no_workspace": 400,
    "unsupported": 400,
    "read_only": 403,
    "not_found": 404,
    "stale_runtime": 409,
    "limit": 429,
    "unavailable": 503,
}


def _terminal_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, TerminalError):
        return HTTPException(HTTP_STATUS.get(exc.code, 400), detail={"code": exc.code, "message": str(exc)})
    return workspace_http_error(exc)


async def _target(selection: TerminalSelection, container) -> TerminalTarget:
    thread_id = root_thread_id(selection.thread_id)
    requested = None
    if selection.locator and selection.locator.strip():
        requested = resolve_workspace_ref({
            "backend": selection.backend or "local",
            "locator": selection.locator,
            "metadata": {"root": selection.root} if selection.root else {},
        })
    projects = get_project_workspace_service(container)
    binding = await projects.find_binding(
        None if thread_id else requested,
        thread_id=thread_id or None,
        project_id=selection.project_id,
        workspace_id=selection.project_workspace_id,
    ) if thread_id or selection.project_id or selection.project_workspace_id else None
    if binding is None:
        stored = await workspace_ref_for_thread(thread_id, include_default=False) if thread_id else None
        if stored is not None and stored.backend != "local":
            # A synchronized host checkout does not replace a thread's execution environment.
            requested = stored
        if requested is not None:
            binding = await projects.find_binding(requested, thread_id=thread_id or None)
        ref = binding.execution if binding is not None else requested or stored
    else:
        ref = binding.execution
    if ref is None:
        raise TerminalError("no_workspace", "Select a workspace before opening a terminal.")
    generation = binding.runtime_generation if binding is not None else None
    if selection.runtime_generation is not None and selection.runtime_generation != generation:
        raise TerminalError("stale_runtime", "The workspace runtime has changed. Reload the workspace.")
    return TerminalTarget(
        ref, thread_id,
        binding.project_id if binding else None,
        binding.project_workspace_id if binding else None,
        generation,
    )


@router.get("")
async def list_terminals(request: Request, selection: Selection, admin: Admin):
    try:
        container = get_container(request)
        target = await _target(selection, container)
        service = get_terminal_service(container)
        supported = service.supported(target)
        return {"supported": supported, "sessions": service.list(target, admin) if supported else []}
    except TerminalError as exc:
        if exc.code == "no_workspace":
            return {"supported": False, "sessions": []}
        raise _terminal_http_error(exc) from None
    except Exception as exc:
        raise _terminal_http_error(exc) from None


@router.post("")
async def start_terminal(request: Request, size: TerminalSize, selection: Selection, admin: Admin):
    try:
        container = get_container(request)
        target = await _target(selection, container)
        session = await get_terminal_service(container).start_user(target, admin, size.cols, size.rows)
        return session.summary()
    except Exception as exc:
        raise _terminal_http_error(exc) from None


def _background(operation):
    task = asyncio.create_task(operation)
    task.add_done_callback(_consume_exception)
    return asyncio.shield(task)


def _consume_exception(task) -> None:
    if not task.cancelled():
        task.exception()


@router.post("/{session_id}/stop")
async def stop_terminal(request: Request, session_id: str, selection: Selection, admin: Admin):
    try:
        container = get_container(request)
        target = await _target(selection, container)
        session = get_terminal_service(container).get(session_id, target, admin)
        await _background(session.stop())
        return session.summary()
    except Exception as exc:
        raise _terminal_http_error(exc) from None


@router.post("/{session_id}/ticket")
async def terminal_ticket(request: Request, session_id: str, selection: Selection, admin: AuthenticatedAdmin):
    try:
        container = get_container(request)
        target = await _target(selection, container)
        return {"ticket": get_terminal_service(container).issue_ticket(session_id, target, admin)}
    except Exception as exc:
        raise _terminal_http_error(exc) from None


@viewer_router.websocket(f"{BASE_PATH}/viewer")
async def viewer(websocket: WebSocket):
    container = get_container(websocket)
    if not origin_allowed(websocket, container.config_service):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    service = get_terminal_service(container)
    send_lock = asyncio.Lock()
    session = None
    tasks = ()
    close_code = 1000

    async def send(data: bytes | dict) -> None:
        async with send_lock:
            operation = websocket.send_bytes(data) if isinstance(data, bytes) else websocket.send_json(data)
            await asyncio.wait_for(operation, SEND_TIMEOUT)

    async def check_auth(admin: AdminSession) -> None:
        if not await admin.is_valid():
            raise TerminalError("auth_revoked", "The administrator session has ended.")

    async def watch_auth(admin: AdminSession) -> None:
        while True:
            await asyncio.sleep(AUTH_CHECK_INTERVAL)
            await check_auth(admin)

    async def read_input(admin: AdminSession) -> None:
        while (frame := await websocket.receive())["type"] != "websocket.disconnect":
            await check_auth(admin)
            try:
                data = frame.get("bytes")
                if data is not None:
                    if len(data) > MAX_TERMINAL_FRAME:
                        raise TerminalError("invalid_input", "Terminal input is too large.")
                    if data:
                        await _background(session.write(data))
                else:
                    raw = frame.get("text") or ""
                    if len(raw) > 1024:
                        raise TerminalError("invalid_input", "Terminal control message is too large.")
                    size = TerminalResize.model_validate_json(raw)
                    await _background(session.resize(size.cols, size.rows))
            except ValidationError:
                await send({"type": "error", "code": "invalid_input", "message": "Invalid terminal resize message."})
            except TerminalError as exc:
                await send({"type": "error", "code": exc.code, "message": str(exc)})
            except (CodingError, OSError, RuntimeError, ValueError):
                await send({"type": "error", "code": "input_failed", "message": "The terminal could not accept input."})

    async def stream_output() -> None:
        replay, cursor, truncated = session.snapshot()
        await send({"type": "ready", "session": session.summary(), "history_truncated": truncated,
                    "command": session.command})
        for start in range(0, len(replay), MAX_TERMINAL_FRAME):
            await send(replay[start:start + MAX_TERMINAL_FRAME])
        await send({"type": "replay_done"})
        while True:
            raw, cursor = await session.read_after(cursor)
            if not raw:
                break
            await send(raw)
        await send({"type": "status", "session": session.summary()})

    try:
        first = await asyncio.wait_for(websocket.receive(), timeout=8)
        if first["type"] == "websocket.disconnect":
            return
        payload = _ticket_payload(first.get("text"))
        ticket = service.consume_ticket(payload)
        await check_auth(ticket.admin)
        previous = ticket.target
        target = await _target(TerminalSelection(
            thread_id=previous.thread_id or None, backend=previous.ref.backend,
            locator=previous.ref.locator, root=previous.ref.metadata.get("root"),
            project_id=previous.project_id, project_workspace_id=previous.workspace_id,
            runtime_generation=previous.generation,
        ), container)
        authorized = service.get(ticket.session_id, target, str(ticket.admin.admin_id))
        if authorized.viewers >= service.max_viewers_per_session:
            raise TerminalError("limit", "Too many viewers are attached to this terminal.")
        authorized.viewers += 1
        session = authorized
        tasks = (
            asyncio.create_task(stream_output()),
            asyncio.create_task(read_input(ticket.admin)),
            asyncio.create_task(watch_auth(ticket.admin)),
        )
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except (WebSocketDisconnect, ConnectionError, TimeoutError):
        pass
    except TerminalError as exc:
        close_code = 1013 if exc.code == "viewer_slow" else 1008
        for task in tasks:
            task.cancel()
        with suppress(Exception):
            await send({"type": "error", "code": exc.code, "message": str(exc)})
    except Exception:
        close_code = 1011
        logger.warning("Workspace terminal connection ended unexpectedly.", exc_info=True)
        with suppress(Exception):
            await send({"type": "error", "code": "terminal_failed", "message": "The terminal connection ended."})
    finally:
        for task in tasks:
            task.cancel()
        if session is not None:
            session.viewers -= 1
        with anyio.CancelScope(shield=True):
            await asyncio.gather(*tasks, return_exceptions=True)
            with suppress(Exception):
                await asyncio.wait_for(websocket.close(code=close_code), SEND_TIMEOUT)


def _ticket_payload(raw: str | None) -> str:
    if raw is not None and len(raw) <= 1024:
        with suppress(ValueError):
            payload = json.loads(raw)
            if isinstance(payload, dict) and isinstance(payload.get("ticket"), str):
                return payload["ticket"]
    raise TerminalError("invalid_ticket", "The terminal connection ticket is invalid or expired.")
