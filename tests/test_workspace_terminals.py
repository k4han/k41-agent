from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent.bootstrap.app import ContainerActivationMiddleware
from agent.delivery.http.dashboard.auth_router import router as auth_router
from agent.delivery.http.dashboard.routes import providers, settings
from agent.delivery.http.dashboard.routes import workspace_terminals as routes
from agent.modules.admin_auth import AdminCredential, create_access_token, get_current_admin
from agent.modules.projects import ProjectWorkspaceError, get_project_workspace_service
from agent.modules.tools import InvocationContext
from agent.modules.workspaces import TerminalError, TerminalTarget, WorkspaceRef, bind_workspace_ref, get_terminal_service
from agent.modules.workspaces import terminal as terminals
from agent.modules.workspaces.models import ThreadWorkspace
from agent.shared.config import DatabaseConfigSource
from agent.shared.config.constants import TERMINAL_TWO_LINE_PROMPT_KEY
from agent.shared.infrastructure.csrf_protection import CSRFProtectionMiddleware
from agent.shared.infrastructure.db.engine import close_async_engine, initialize_async_engine
from agent.shared.infrastructure.db.session import get_async_session

BASE = "/dashboard-api/workspace/terminals"
VIEWER = f"{BASE}/viewer"
ORIGIN = {"origin": "http://testserver"}


def admin_token(admin_id: int, version: int = 0) -> str:
    return create_access_token({"sub": str(admin_id), "ver": version})


class FakeTerminalProcess:
    def __init__(self, *, two_line_prompt=False):
        self.output = asyncio.Queue()
        self.exited = asyncio.Event()
        self.size = None
        self.inputs = []
        self.two_line_prompt = two_line_prompt
        self.output.put_nowait(b"initial output\r\n")

    async def read(self):
        return await self.output.get()

    async def write(self, data):
        self.inputs.append(data)
        self.output.put_nowait(b"input: " + data)

    async def resize(self, cols, rows):
        self.size = cols, rows
        self.output.put_nowait(b"resized")

    async def wait(self):
        await self.exited.wait()
        return 7

    async def close(self):
        if not self.exited.is_set():
            self.exited.set()
            self.output.put_nowait(b"")


@pytest.fixture
def terminal_client(isolated_container, monkeypatch, tmp_path):
    processes = []

    async def open_terminal(ref, **options):
        assert ref.locator == str(tmp_path.resolve())
        assert options["cols"] >= 2 and options["rows"] >= 2
        process = FakeTerminalProcess(two_line_prompt=options["two_line_prompt"])
        processes.append(process)
        return process

    monkeypatch.setattr(terminals, "open_local_workspace_terminal", open_terminal)
    monkeypatch.setattr("agent.modules.admin_auth.auth.get_secret_key", lambda: "test-terminal-signing-key-for-admin-sessions")

    @asynccontextmanager
    async def lifespan(app):
        await initialize_async_engine(container=isolated_container)
        try:
            async with await get_async_session() as session:
                session.add_all([
                    AdminCredential(id=1, username="owner", password_hash="unused"),
                    AdminCredential(id=2, username="other", password_hash="unused"),
                ])
                await session.commit()
            yield
            await get_terminal_service(isolated_container).close()
        finally:
            await close_async_engine(container=isolated_container)

    app = FastAPI(lifespan=lifespan)
    app.state.container = isolated_container
    app.add_middleware(ContainerActivationMiddleware, container=isolated_container)
    app.add_middleware(CSRFProtectionMiddleware)
    app.include_router(auth_router)
    app.include_router(routes.router)
    app.include_router(routes.viewer_router)
    app.include_router(settings.router, dependencies=[Depends(get_current_admin)])
    app.include_router(providers.router, dependencies=[Depends(get_current_admin)])

    with TestClient(app) as client:
        client.cookies.set("admin_token", admin_token(1))
        assert client.get(BASE).json() == {"supported": False, "sessions": []}
        client.headers["X-CSRF-Token"] = client.cookies["csrf_token"]
        yield client, {"backend": "local", "locator": str(tmp_path)}, processes, isolated_container


def ticket(client, session_id, scope):
    response = client.post(f"{BASE}/{session_id}/ticket", params=scope, json={})
    assert response.status_code == 200, response.text
    return response.json()["ticket"]


def read_replay(ws, session_id, *, command=None):
    ready = ws.receive_json()
    assert ready["type"] == "ready"
    assert ready["session"]["id"] == session_id
    assert ready.get("command") == command
    replay = bytearray()
    while True:
        message = ws.receive()
        if "bytes" not in message:
            assert message["text"] == '{"type":"replay_done"}'
            break
        replay.extend(message["bytes"])
    return bytes(replay)


def test_user_terminal_round_trip_and_reconnect(terminal_client):
    client, scope, processes, _ = terminal_client
    response = client.post(BASE, params=scope, json={"cols": 90, "rows": 27})
    assert response.status_code == 200, response.text
    opened = response.json()
    assert opened["source"] == "user" and opened["status"] == "running"
    assert client.get(BASE, params={**scope, "thread_id": "next-chat"}).json()["sessions"] == [opened]
    session_id = opened["id"]

    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": ticket(client, session_id, scope)})
        assert read_replay(ws, session_id) == b"initial output\r\n"
        ws.send_bytes("test á\r".encode())
        assert ws.receive_bytes() == "input: test á\r".encode()
        ws.send_json({"type": "resize", "cols": 90, "rows": 25})
        assert ws.receive_bytes() == b"resized"

    assert processes[0].size == (90, 25)
    assert not processes[0].exited.is_set()
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": ticket(client, session_id, scope)})
        replay = read_replay(ws, session_id)
        assert replay == b"initial output\r\n" + "input: test á\r".encode() + b"resized"
        stopped = client.post(f"{BASE}/{session_id}/stop", params=scope).json()
        assert stopped["status"] == "cancelled"
        assert ws.receive_json() == {"type": "status", "session": stopped}
        assert stopped["exit_code"] == 7


def test_server_prompt_setting_applies_to_new_terminals(terminal_client):
    client, scope, processes, container = terminal_client
    key = TERMINAL_TWO_LINE_PROMPT_KEY
    config = "/dashboard-api/config"
    setting = f"/settings/{key}"
    assert client.get(config).json()["settings"][key]["value"] is False
    assert client.put(setting, json={"value": True}).status_code == 503

    source = DatabaseConfigSource(container.database_url)
    container.config_service.add_source(source)
    try:
        first = client.post(BASE, params=scope, json={})
        assert first.status_code == 200
        assert client.put(setting, json={"value": "true"}).status_code == 400
        assert client.put(setting, json={"value": True}).json()["value"] is True
        assert source.get_fresh(key) is True

        second_client = TestClient(client.app, cookies={"admin_token": admin_token(2)})
        try:
            assert second_client.get(config).json()["settings"][key]["value"] is True
        finally:
            second_client.close()
        client.cookies.set("admin_token", admin_token(2))
        assert client.post(BASE, params=scope, json={}).status_code == 200
        client.cookies.set("admin_token", admin_token(1))

        assert client.put(setting, json={"value": False}).json()["value"] is False
        assert client.post(BASE, params=scope, json={}).status_code == 200
        assert [process.two_line_prompt for process in processes] == [False, True, False]
        assert all(not process.exited.is_set() for process in processes)
    finally:
        source.close()


def test_auth_csrf_origin_and_tickets(terminal_client):
    client, scope, _, container = terminal_client
    csrf = client.headers.pop("X-CSRF-Token")
    assert client.post(BASE, params=scope, json={}).status_code == 403
    client.headers["X-CSRF-Token"] = csrf
    client.cookies.delete("admin_token")
    assert client.get(BASE, params=scope).status_code == 401
    client.cookies.set("admin_token", admin_token(1))
    session_id = client.post(BASE, params=scope, json={}).json()["id"]
    client.cookies.set("admin_token", admin_token(2))
    assert client.get(BASE, params=scope).json()["sessions"] == []
    assert client.post(f"{BASE}/{session_id}/ticket", params=scope).status_code == 404
    client.cookies.set("admin_token", admin_token(1))
    without_origin = client.websocket_connect(VIEWER, headers={"origin": "https://elsewhere.invalid"})
    with pytest.raises(WebSocketDisconnect) as exc:
        with without_origin:
            pass
    assert exc.value.code == 1008

    token = ticket(client, session_id, scope)
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": token})
        read_replay(ws, session_id)
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": token})
        assert ws.receive_json()["code"] == "invalid_ticket"

    expired = ticket(client, session_id, scope)

    async def expire():
        store = get_terminal_service(container)._tickets
        store[expired] = replace(store[expired], expires_at=0)

    client.portal.call(expire)
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": expired})
        assert ws.receive_json()["code"] == "invalid_ticket"


@pytest.mark.parametrize("send_input", [False, True], ids=["idle-viewer", "input-after-logout"])
def test_logout_revokes_terminal_viewers_and_unused_tickets(terminal_client, monkeypatch, send_input):
    client, scope, processes, _ = terminal_client
    monkeypatch.setattr(routes, "AUTH_CHECK_INTERVAL", 60 if send_input else 0.02)
    session_id = client.post(BASE, params=scope, json={}).json()["id"]
    unused = ticket(client, session_id, scope)
    connected = ticket(client, session_id, scope)
    revoked_token = client.cookies["admin_token"]
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": connected})
        read_replay(ws, session_id)
        assert client.post("/logout", headers={"Accept": "application/json"}).status_code == 200
        if send_input:
            ws.send_bytes(b"rejected")
        assert ws.receive_json()["code"] == "auth_revoked"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1008
    assert not processes[0].inputs

    client.cookies.set("admin_token", revoked_token)
    assert client.post(f"{BASE}/{session_id}/ticket", params=scope).status_code == 401
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": unused})
        assert ws.receive_json()["code"] == "auth_revoked"

    client.cookies.set("admin_token", admin_token(1, version=1))
    reconnect = ticket(client, session_id, scope)
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": reconnect})
        read_replay(ws, session_id)
        ws.send_bytes(b"accepted")
        assert ws.receive_bytes() == b"input: accepted"


def test_agent_terminal_scope_and_read_only_input(terminal_client):
    client, scope, _, container = terminal_client
    writes = []
    command = "echo first\necho second"

    async def register(secret):
        context = InvocationContext(agent_name="Example agent", workspace=scope["locator"], thread_id="root:sub:worker")
        job = SimpleNamespace(context=context, id="secret-agent-terminal" if secret else "agent-terminal")

        async def write(data):
            writes.append(data)
            session.append("received")

        async def stop():
            session.finish("cancelled", 1)

        session = get_terminal_service(container).register_agent(
            job, cwd=scope["locator"], tty=False, has_secrets=secret, send=write, resize=None, stop=stop,
            command=command,
        )
        session.append("process output")
        return session

    public = client.portal.call(register, False)
    secret = client.portal.call(register, True)
    public_id, secret_id = public.id, secret.id
    root_scope = {**scope, "thread_id": "root"}
    assert client.get(BASE, params=root_scope).json()["sessions"] == []
    assert client.post(f"{BASE}/{public_id}/ticket", params=root_scope, json={}).status_code == 404
    client.portal.call(public.publish)
    client.portal.call(secret.publish)

    assert client.get(BASE, params={**scope, "thread_id": "other"}).json()["sessions"] == []
    listed = client.get(BASE, params=root_scope).json()["sessions"]
    assert {item["id"]: item["writable"] for item in listed} == {public_id: True, secret_id: False}
    assert client.post(f"{BASE}/{secret_id}/stop", params=root_scope).status_code == 403

    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": ticket(client, secret_id, root_scope)})
        assert read_replay(ws, secret_id, command=command) == b"process output"
        ws.send_bytes(b"blocked")
        assert ws.receive_json()["code"] == "read_only"
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": ticket(client, public_id, root_scope)})
        assert read_replay(ws, public_id, command=command) == b"process output"
        ws.send_bytes(b"answer\n")
        assert ws.receive_bytes() == b"received"
        assert client.post(f"{BASE}/{public_id}/stop", params=root_scope).status_code == 200
        assert ws.receive_json()["type"] == "status"
    assert writes == [b"answer\n"]


def test_sandbox_never_opens_a_host_terminal(terminal_client, monkeypatch):
    client, scope, processes, _ = terminal_client
    sandbox = WorkspaceRef(backend="daytona", locator="remote", metadata={"root": "/work"})

    async def stored_thread_workspace(*args, **kwargs):
        return sandbox

    monkeypatch.setattr(routes, "workspace_ref_for_thread", stored_thread_workspace)
    local_mirror = {**scope, "thread_id": "remote-chat"}
    assert client.get(BASE, params=local_mirror).json() == {"supported": False, "sessions": []}
    response = client.post(BASE, params=local_mirror, json={})
    assert response.status_code == 400 and response.json()["detail"]["code"] == "unsupported"
    assert not processes


def test_runtime_generation_changes_invalidate_ticket(terminal_client, monkeypatch):
    client, scope, _, container = terminal_client
    ref = WorkspaceRef(backend="local", locator=scope["locator"])
    generation = 1

    async def find_binding(*args, **kwargs):
        return bind_workspace_ref(ref, project_id=2, project_workspace_id=3, runtime_generation=generation)

    monkeypatch.setattr(routes, "get_project_workspace_service", lambda _: SimpleNamespace(find_binding=find_binding))

    async def register():
        context = InvocationContext(
            agent_name="Agent", workspace=ref.locator, thread_id="root",
            project_id=2, project_workspace_id=3, runtime_generation=generation,
        )

        async def no_op(*args):
            pass

        session = get_terminal_service(container).register_agent(
            SimpleNamespace(context=context, id="binding-agent"), cwd=ref.locator, tty=True,
            has_secrets=False, send=no_op, resize=no_op, stop=no_op,
        )
        session.publish()

    client.portal.call(register)
    current_scope = {**scope, "thread_id": "root", "runtime_generation": generation}
    token = ticket(client, "binding-agent", current_scope)
    generation = 2
    assert client.get(BASE, params=current_scope).status_code == 409
    with client.websocket_connect(VIEWER, headers=ORIGIN) as ws:
        ws.send_json({"ticket": token})
        assert ws.receive_json()["code"] == "stale_runtime"
    assert client.get(BASE, params={**current_scope, "runtime_generation": 2}).json()["sessions"] == []


@pytest.mark.asyncio
async def test_output_history_has_a_bound_and_detects_slow_readers(tmp_path):
    async def no_op(*args):
        pass

    ref = WorkspaceRef(backend="local", locator=str(tmp_path))
    session = terminals.TerminalSession(
        identifier="id", target=TerminalTarget(ref), owner=None, title="Agent", mode="pipe",
        cwd=ref.locator, writable=True, send=no_op, resize=None, stop=no_op, notify=lambda: None,
    )
    await asyncio.to_thread(session.append, b"a" * terminals.HISTORY_BYTES)
    await asyncio.to_thread(session.append, b"end")
    history, cursor, truncated = session.snapshot()
    assert truncated and len(history) == terminals.HISTORY_BYTES
    assert history.endswith(b"end")
    with pytest.raises(TerminalError, match="exceeded"):
        await session.read_after(0)
    session.append(b"more")
    assert await session.read_after(cursor) == (b"more", cursor + 4)


@pytest.mark.asyncio
@pytest.mark.parametrize("matching_workspace", [True, False])
async def test_user_terminal_preserves_size_with_stored_thread_workspace(
    isolated_container, monkeypatch, tmp_path, matching_workspace,
):
    target = TerminalTarget(WorkspaceRef(locator=str(tmp_path)), thread_id="saved-thread")
    stored_path = tmp_path if matching_workspace else tmp_path / "other"
    stored_rows = [ThreadWorkspace(
        id=11, thread_id=target.thread_id, execution_backend="local", execution_locator=str(stored_path),
    )]
    projects = get_project_workspace_service(isolated_container)
    poll_threads = AsyncMock()

    async def open_terminal(ref, *, cols, rows, shell, two_line_prompt):
        assert (cols, rows) == (96, 32)
        return FakeTerminalProcess()

    monkeypatch.setattr(isolated_container, "_persistence_ready", True)
    monkeypatch.setattr(projects.host_mirrors, "thread_status", AsyncMock(return_value=(stored_rows, None)))
    monkeypatch.setattr(projects.host_mirrors, "_poll_threads", poll_threads)
    monkeypatch.setattr(terminals, "open_local_workspace_terminal", open_terminal)
    service = get_terminal_service(isolated_container)
    try:
        session = await service.start_user(target, "1", 96, 32)
        assert projects.switcher.runs == ({-11: 1} if matching_workspace else {})
        await session.stop()
    finally:
        await service.close()

    assert not projects.switcher.runs
    if matching_workspace:
        poll_threads.assert_awaited_once_with(stored_rows, force=True)
    else:
        poll_threads.assert_not_awaited()


@pytest.mark.asyncio
async def test_user_terminal_keeps_project_runtime_reserved(isolated_container, monkeypatch, tmp_path):
    target = TerminalTarget(WorkspaceRef(locator=str(tmp_path)), project_id=2, workspace_id=3, generation=1)
    projects = get_project_workspace_service(isolated_container)
    checkpointed = []

    @asynccontextmanager
    async def mutation(project_id, workspace_id, *, generation):
        assert (project_id, workspace_id, generation) == (2, 3, 1)
        assert projects.switcher.runs[workspace_id] == 1
        yield

    async def checkpoint(project_id, workspace_id, *, generation):
        assert projects.switcher.runs[workspace_id] == 1
        checkpointed.append((project_id, workspace_id, generation))

    async def open_terminal(ref, **options):
        return FakeTerminalProcess()

    monkeypatch.setattr(projects, "mutation", mutation)
    monkeypatch.setattr(projects, "checkpoint", checkpoint)
    monkeypatch.setattr(terminals, "open_local_workspace_terminal", open_terminal)
    service = get_terminal_service(isolated_container)
    session = await service.start_user(target, "1", 80, 24)
    runtime = SimpleNamespace(generation=1, transition_json=None)
    try:
        with pytest.raises(ProjectWorkspaceError, match="Finish or stop workspace operations"):
            projects.switcher._reserve(target.workspace_id, runtime, 1)
    finally:
        await session.stop()
        await service.close()
    assert checkpointed == [(2, 3, 1)]
    assert target.workspace_id not in projects.switcher.runs
