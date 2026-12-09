"""Workspace-scoped live terminal sessions and their bounded output."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from agent.modules.workspaces.refs import WorkspaceRef
from agent.modules.workspaces.registry import get_workspace_backend_registry
from agent.modules.workspaces.thread_machines import root_thread_id
from agent.shared.config.constants import TERMINAL_TWO_LINE_PROMPT_KEY

if TYPE_CHECKING:
    from agent.modules.admin_auth import AdminSession

logger = logging.getLogger(__name__)

MAX_TERMINAL_FRAME = 16 * 1024
HISTORY_BYTES = 128 * 1024
FINISHED_RETENTION_SECONDS = 300
MAX_FINISHED_SESSIONS = 64
MAX_USER_SESSIONS = 8
MAX_VIEWERS_PER_SESSION = 4
TICKET_LIFETIME_SECONDS = 30
MAX_TICKETS = 256


class TerminalError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class WorkspaceTerminalProcess(Protocol):
    async def read(self) -> bytes: ...
    async def write(self, data: bytes) -> None: ...
    async def resize(self, cols: int, rows: int) -> None: ...
    async def wait(self) -> int: ...
    async def close(self) -> None: ...


def _machine_key(backend: str, locator: str) -> tuple[str, str]:
    if backend == "local":
        locator = os.path.normcase(str(Path(locator).resolve()))
    return backend, locator


@dataclass(frozen=True)
class TerminalTarget:
    ref: WorkspaceRef
    thread_id: str = ""
    project_id: int | None = None
    workspace_id: int | None = None
    generation: int | None = None

    @property
    def machine(self) -> tuple[str, str]:
        return _machine_key(self.ref.backend, self.ref.locator)

    @property
    def scope(self) -> tuple:
        root = self.ref.metadata.get("root") if self.ref.backend != "local" else None
        return (*self.machine, root, self.project_id, self.workspace_id, self.generation)


def _terminal_shell_startup(executable: str, *, two_line_prompt: bool) -> tuple[list[str], dict[str, str]]:
    name = Path(executable).name.lower().removesuffix(".exe")
    env = {"TERM": "xterm-256color", "COLORTERM": "truecolor"}
    if name in {"powershell", "pwsh"}:
        argv = [executable, "-NoLogo"]
        if two_line_prompt:
            argv.extend([
                "-NoExit", "-Command",
                "function global:prompt { "
                "$ExecutionContext.SessionState.Path.CurrentLocation.Path + [Environment]::NewLine + '$: ' }",
            ])
    elif name == "cmd":
        argv = [executable]
        if two_line_prompt:
            argv.extend(["/K", "prompt $P$_$$:$S"])
        elif (prompt := os.environ.get("PROMPT")) is not None:
            env["PROMPT"] = prompt
    elif name == "bash" and two_line_prompt:
        argv = [executable, "--rcfile", Path(__file__).with_name("_terminal_bashrc.sh").as_posix(), "-i"]
    else:
        argv = [executable, "-i"]
    if two_line_prompt and name in {"sh", "dash", "ash"}:
        env["PS1"] = "${PWD}\n$: "
    return argv, env


async def open_local_workspace_terminal(
    ref: WorkspaceRef, *, cols: int, rows: int, shell: str | None = None, two_line_prompt: bool = False,
) -> WorkspaceTerminalProcess:
    from agent.modules.tools import build_safe_env, resolve_shell
    from agent.modules.workspaces.terminal_host import open_host_terminal

    if not Path(ref.locator).is_dir():
        raise FileNotFoundError("The workspace directory is unavailable.")
    executable = await asyncio.to_thread(resolve_shell, shell)
    argv, extra_env = _terminal_shell_startup(executable, two_line_prompt=two_line_prompt)
    env = build_safe_env(extra_vars=extra_env)
    return await open_host_terminal(argv, cwd=ref.locator, env=env, cols=cols, rows=rows)


class TerminalSession:
    def __init__(
        self, *, identifier: str, target: TerminalTarget, owner: str | None,
        title: str, mode: str, cwd: str, writable: bool,
        send: Callable[[bytes], Awaitable[None]],
        resize: Callable[[int, int], Awaitable[None]] | None,
        stop: Callable[[], Awaitable[None]],
        notify: Callable[[], None],
        command: str | None = None,
    ) -> None:
        self.id = identifier
        self.target = target
        self.scope = target.scope
        self.owner = owner
        self.title = title
        self.mode = mode
        self.cwd = cwd
        self.command = command
        self.accepts_input = writable
        self.published = owner is not None  # Agent sessions capture output before they are published.
        self.status = "running"
        self.exit_code: int | None = None
        self.finished_at: float | None = None
        self.stop_requested = False
        self.viewers = 0
        self._send = send
        self._resize = resize
        self._stop = stop
        self._notify = notify
        self._loop = asyncio.get_running_loop()
        self._changed = asyncio.Event()
        self._finished = asyncio.Event()
        self._input_lock = asyncio.Lock()
        self._stop_lock = asyncio.Lock()
        self._buffer_lock = threading.Lock()
        self._chunks: deque[bytes] = deque()
        self._start = self._end = 0
        self._wake_pending = False

    def summary(self) -> dict:
        return {
            "id": self.id,
            "source": "agent" if self.owner is None else "user",
            "title": self.title,
            "mode": self.mode,
            "cwd": self.cwd,
            "status": self.status,
            "exit_code": self.exit_code,
            "writable": self.accepts_input and self.status == "running" and not self.stop_requested,
        }

    def append(self, data: str | bytes) -> None:
        """Publish output from an async PTY reader or a coding pipe reader thread."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not data:
            return
        with self._buffer_lock:
            if self.finished_at is not None or self._loop.is_closed():
                return
            self._end += len(data)
            if self._chunks and len(self._chunks[-1]) + len(data) <= 4096:
                self._chunks[-1] += data
            else:
                self._chunks.append(data)
            while self._end - self._start > HISTORY_BYTES:
                excess = self._end - self._start - HISTORY_BYTES
                first = self._chunks.popleft()
                removed = min(excess, len(first))
                self._start += removed
                if removed < len(first):
                    self._chunks.appendleft(first[removed:])
            if not self._wake_pending:
                self._wake_pending = True
                self._loop.call_soon_threadsafe(self._wake_readers)

    def _wake_readers(self) -> None:
        with self._buffer_lock:
            self._wake_pending = False
        self._changed.set()

    def snapshot(self) -> tuple[bytes, int, bool]:
        with self._buffer_lock:
            return b"".join(self._chunks), self._end, self._start != 0

    async def read_after(self, cursor: int) -> tuple[bytes, int]:
        while True:
            self._changed.clear()
            with self._buffer_lock:
                if cursor < self._start:
                    raise TerminalError("viewer_slow", "Terminal output exceeded the connection buffer. Reconnect to continue.")
                if cursor < self._end:
                    offset = cursor - self._start
                    for chunk in self._chunks:
                        if offset < len(chunk):
                            raw = chunk[offset:offset + MAX_TERMINAL_FRAME]
                            return raw, cursor + len(raw)
                        offset -= len(chunk)
            if self.finished_at is not None:
                return b"", cursor
            await self._changed.wait()

    def publish(self) -> None:
        if not self.published and self.finished_at is None:
            self.published = True
            self._notify()

    def finish(self, status: str, exit_code: int | None) -> None:
        if self.finished_at is not None:
            return
        self.status = status
        self.exit_code = exit_code
        self.finished_at = time.monotonic()
        self._changed.set()
        self._finished.set()
        self._notify()

    def _check_writable(self) -> None:
        if not self.accepts_input:
            raise TerminalError("read_only", "This terminal is read-only.")
        if self.status != "running" or self.stop_requested:
            raise TerminalError("finished", "This terminal has ended.")

    async def write(self, data: bytes) -> None:
        async with self._input_lock:
            self._check_writable()
            await self._send(data)

    async def resize(self, cols: int, rows: int) -> None:
        async with self._input_lock:
            self._check_writable()
            if self._resize is not None:
                await self._resize(cols, rows)

    async def stop(self, *, internal: bool = False) -> None:
        if not internal and not self.accepts_input:
            raise TerminalError("read_only", "This terminal is read-only.")
        async with self._stop_lock:
            if self.finished_at is not None:
                return
            self.stop_requested = True
            try:
                await self._stop()
                await self._finished.wait()
            except BaseException:
                self.stop_requested = False
                raise


@dataclass(frozen=True)
class TerminalTicket:
    session_id: str
    admin: AdminSession
    target: TerminalTarget
    expires_at: float


class TerminalService:
    max_viewers_per_session = MAX_VIEWERS_PER_SESSION

    def __init__(self, container) -> None:
        self.container = container
        self.sessions: dict[str, TerminalSession] = {}
        self._tickets: dict[str, TerminalTicket] = {}
        self._starting: dict[asyncio.Task, tuple[str, tuple[str, str]]] = {}
        self._monitors: set[asyncio.Task] = set()
        self._user_sequence = count(1)
        self._closing_machines: set[tuple[str, str]] = set()
        self._cleanup_lock = asyncio.Lock()
        self._closed = False

    def _changed(self) -> None:
        if not self._closed:
            from agent.modules.agent_runtime import get_active_session_registry

            self._prune()
            get_active_session_registry(self.container).publish("terminal_sessions_changed", {})

    def _prune(self) -> None:
        now = time.monotonic()
        recent = sorted(
            (session for session in self.sessions.values() if session.finished_at is not None),
            key=lambda session: session.finished_at, reverse=True,
        )
        for index, session in enumerate(recent):
            if index >= MAX_FINISHED_SESSIONS or now - session.finished_at >= FINISHED_RETENTION_SECONDS:
                self.sessions.pop(session.id, None)
        self._tickets = {key: ticket for key, ticket in self._tickets.items() if ticket.expires_at > now}

    def supported(self, target: TerminalTarget) -> bool:
        registry = get_workspace_backend_registry(self.container)
        descriptor = registry.descriptor(target.ref.backend)
        return bool(descriptor and descriptor.terminal_loader and registry.availability(target.ref.backend).available)

    @staticmethod
    def visible(session: TerminalSession, target: TerminalTarget, admin: str) -> bool:
        if not session.published or session.scope != target.scope:
            return False
        if session.owner is not None:
            return session.owner == admin
        return bool(target.thread_id) and session.target.thread_id == target.thread_id

    def list(self, target: TerminalTarget, admin: str) -> list[dict]:
        self._prune()
        matching = [item for item in reversed(self.sessions.values()) if self.visible(item, target, admin)]
        matching.sort(key=lambda session: session.finished_at is not None)
        return [session.summary() for session in matching]

    def get(self, identifier: str, target: TerminalTarget, admin: str) -> TerminalSession:
        self._prune()
        session = self.sessions.get(identifier)
        if session is None or not self.visible(session, target, admin):
            raise TerminalError("not_found", "Terminal session was not found.")
        return session

    def issue_ticket(self, identifier: str, target: TerminalTarget, admin: AdminSession) -> str:
        self.get(identifier, target, str(admin.admin_id))
        if len(self._tickets) >= MAX_TICKETS:
            self._tickets.pop(next(iter(self._tickets)))
        token = secrets.token_urlsafe(32)
        self._tickets[token] = TerminalTicket(identifier, admin, target, time.monotonic() + TICKET_LIFETIME_SECONDS)
        return token

    def consume_ticket(self, token: str) -> TerminalTicket:
        self._prune()
        ticket = self._tickets.pop(token, None)
        if ticket is None or self._closed:
            raise TerminalError("invalid_ticket", "The terminal connection ticket is invalid or expired.")
        return ticket

    def register_agent(
        self, job, *, cwd: str, tty: bool, has_secrets: bool,
        send: Callable[[bytes], Awaitable[None]],
        resize: Callable[[int, int], Awaitable[None]] | None,
        stop: Callable[[], Awaitable[None]],
        command: str | None = None,
    ) -> TerminalSession:
        context = job.context
        metadata = {} if context.backend == "local" else {"root": context.workspace}
        target = TerminalTarget(
            WorkspaceRef(backend=context.backend, locator=context.locator or context.workspace, metadata=metadata),
            root_thread_id(context.thread_id), context.project_id, context.project_workspace_id, context.runtime_generation,
        )

        def notify() -> None:
            if self.sessions.get(session.id) is not session:
                return
            if session.published:
                self._changed()
            elif session.finished_at is not None:
                self.sessions.pop(session.id)

        session = TerminalSession(
            identifier=job.id, target=target, owner=None, title=context.agent_name or "Agent",
            mode="pty" if tty else "pipe", cwd=cwd, writable=not has_secrets,
            send=send, resize=resize, stop=stop, notify=notify, command=command,
        )
        self._prune()
        if not self._closed:
            self.sessions[session.id] = session
        return session

    async def start_user(self, target: TerminalTarget, admin: str, cols: int, rows: int) -> TerminalSession:
        machine = target.machine
        if self._closed or machine in self._closing_machines:
            raise TerminalError("unavailable", "The workspace is closing.")
        if not self.supported(target):
            raise TerminalError("unsupported", "This workspace backend does not provide terminals.")
        self._prune()
        active = sum(session.owner == admin and session.finished_at is None for session in self.sessions.values())
        pending = sum(owner == admin for owner, _ in self._starting.values())
        if active + pending >= MAX_USER_SESSIONS:
            raise TerminalError("limit", "Stop an existing terminal before opening another.")
        start = asyncio.create_task(self._start_user(target, admin, cols, rows))
        self._starting[start] = (admin, machine)
        start.add_done_callback(lambda task: self._starting.pop(task, None))
        try:
            return await asyncio.shield(start)
        except asyncio.CancelledError:
            result, = await asyncio.gather(start, return_exceptions=True)
            if isinstance(result, TerminalSession):
                await result.stop(internal=True)
            raise

    async def _start_user(self, target: TerminalTarget, admin: str, cols: int, rows: int) -> TerminalSession:
        from agent.modules.projects import get_project_workspace_service, source_key
        from agent.modules.workspaces.host_mirror import thread_storage_key

        registry = get_workspace_backend_registry(self.container)
        provider = registry.resolve_loader(target.ref.backend, registry.require(target.ref.backend).terminal_loader)
        projects = get_project_workspace_service(self.container)
        lease = AsyncExitStack()
        process = None
        thread_rows = None
        lease_owner = target.workspace_id
        try:
            if lease_owner is None and target.thread_id and self.container._persistence_ready:
                try:
                    stored_rows, _ = await projects.host_mirrors.thread_status(target.thread_id)
                    if source_key(projects.host_mirrors.thread_ref(stored_rows[0])) == source_key(target.ref):
                        thread_rows = stored_rows
                        lease_owner = -int(thread_storage_key(stored_rows))
                except KeyError:
                    pass
            lease.enter_context(projects.switcher.run_lease(lease_owner, ref=target.ref))
            options = {"cols": cols, "rows": rows}
            if target.ref.backend == "local":
                config = self.container.config_service
                options["shell"] = config.get("tools.shell", None)
                options["two_line_prompt"] = config.get_bool(TERMINAL_TWO_LINE_PROMPT_KEY)
            async with AsyncExitStack() as stack:
                if target.project_id and target.workspace_id:
                    await stack.enter_async_context(projects.mutation(
                        target.project_id, target.workspace_id, generation=target.generation,
                    ))
                process = await provider(target.ref, **options)
            if self._closed or target.machine in self._closing_machines:
                raise TerminalError("unavailable", "The workspace is closing.")
            session = TerminalSession(
                identifier=secrets.token_hex(16), target=target, owner=admin, title=f"Terminal {next(self._user_sequence)}",
                mode="pty", cwd=target.ref.locator, writable=True,
                send=process.write, resize=process.resize, stop=process.close, notify=self._changed,
            )
            self.sessions[session.id] = session
            monitor = asyncio.create_task(self._watch_user(session, process, lease.pop_all(), projects, thread_rows))
            self._monitors.add(monitor)
            monitor.add_done_callback(self._monitors.discard)
            self._changed()
            return session
        except BaseException:
            try:
                if process is not None:
                    await process.close()
            finally:
                await lease.aclose()
            raise

    async def _watch_user(self, session, process, lease, projects, thread_rows) -> None:
        async def drain():
            while data := await process.read():
                session.append(data)

        reader = asyncio.create_task(drain())
        waiter = asyncio.create_task(process.wait())
        exit_code = None
        status = "completed"
        try:
            await asyncio.wait((reader, waiter), return_when=asyncio.FIRST_COMPLETED)
            if reader.done():
                reader.result()
            exit_code = await waiter
            try:
                await asyncio.wait_for(asyncio.shield(reader), 1.5)
            except TimeoutError:
                pass  # Descendants can retain the terminal after the shell exits.
        except Exception:
            logger.warning("Workspace terminal ended unexpectedly.", exc_info=True)
            status = "error"
        finally:
            try:
                await process.close()
            except Exception:
                logger.warning("Workspace terminal cleanup failed.", exc_info=True)
                status = "error"
            finally:
                for task in (reader, waiter):
                    task.cancel()
                await asyncio.gather(reader, waiter, return_exceptions=True)
                target = session.target
                try:
                    if target.project_id and target.workspace_id:
                        await projects.checkpoint(target.project_id, target.workspace_id, generation=target.generation)
                    elif thread_rows:
                        await projects.host_mirrors._poll_threads(thread_rows, force=True)
                except Exception:
                    logger.warning("Could not checkpoint changes from the workspace terminal.", exc_info=True)
                finally:
                    await lease.aclose()
                    session.finish("cancelled" if session.stop_requested else status, exit_code)

    async def clear_thread(self, thread_id: str) -> None:
        if not thread_id or ":sub:" in thread_id:
            return
        root = root_thread_id(thread_id)
        sessions = [
            session for session in self.sessions.values()
            if session.owner is None and session.target.thread_id == root
        ]
        for session in sessions:
            self.sessions.pop(session.id, None)
        if sessions:
            self._changed()
            await asyncio.gather(*(session.stop(internal=True) for session in sessions), return_exceptions=True)

    @asynccontextmanager
    async def workspace_cleanup(self, backend: str, locator: str) -> AsyncIterator[None]:
        machine = _machine_key(backend, locator)
        async with self._cleanup_lock:
            self._closing_machines.add(machine)
            try:
                starts = [task for task, (_, candidate) in self._starting.items() if candidate == machine]
                await asyncio.gather(*starts, return_exceptions=True)
                sessions = [session for session in self.sessions.values() if session.target.machine == machine]
                await asyncio.gather(*(session.stop(internal=True) for session in sessions))
                for session in sessions:
                    self.sessions.pop(session.id, None)
                if sessions:
                    self._changed()
                yield
            finally:
                self._closing_machines.discard(machine)

    async def close(self) -> None:
        self._closed = True
        await asyncio.gather(*self._starting, return_exceptions=True)
        sessions = [session for session in self.sessions.values() if session.owner is not None]
        await asyncio.gather(*(session.stop(internal=True) for session in sessions), return_exceptions=True)
        await asyncio.gather(*self._monitors, return_exceptions=True)
        self._tickets.clear()


def get_terminal_service(container=None) -> TerminalService:
    from agent.bootstrap.container import require_active_container

    active = require_active_container(container)
    with active._lazy_lock:
        if active._terminal_service is None:
            active._terminal_service = TerminalService(active)
        return active._terminal_service
