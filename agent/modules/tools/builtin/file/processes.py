"""Asynchronous observation of isolated, bounded local subprocess jobs.

Pipe readers use worker threads so Windows selector event loops also work.
Blocking reads and process waits never run on the application's event loop.
"""

from __future__ import annotations

import asyncio
import codecs
import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from agent.modules.tools.runtime.contracts import CodingError, InvocationContext, RuntimeError as ResultError, RuntimeResult as ToolResult
from agent.modules.tools.runtime.output_policy import MAX_CAPTURE_BYTES, MAX_MODEL_BYTES, MAX_MODEL_LINES, MAX_STORED_BYTES, bounded_text
from agent.modules.tools.runtime.paths import comparable_path
from agent.modules.tools.runtime.process_control import kill_tree, spawn_contained
if os.name == "nt":
    from agent.modules.tools.runtime.windows_job import cancel_pipe_read
from agent.modules.tools.runtime.sandbox import build_safe_env
from agent.modules.tools.runtime.secret_policy import validate_execution_secrets
from agent.modules.tools.runtime.secret_redaction import SecretRedactor
from agent.modules.tools.runtime.storage import OutputStore
from agent.shared.infrastructure.subprocess_utils import hidden_subprocess_kwargs

if TYPE_CHECKING:
    from agent.modules.workspaces import HostTerminalProcess

logger = logging.getLogger(__name__)

_TERMINAL_PUBLICATION_DELAY_SECONDS = 5

_GITHUB_CREDENTIAL_HELPER = (
    "!f() { if [ \"$1\" = get ]; then "
    "printf '%s\\n' 'username=x-access-token' \"password=${GH_TOKEN:-$GITHUB_TOKEN}\"; "
    "fi; }; f"
)

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b(?![\[\]])[@-_]"
)
_INCOMPLETE_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*(?:\x1b)?|)$")


def clean_terminal_output(text: str) -> str:
    """Remove terminal chrome while keeping the retained source unchanged."""
    text = _INCOMPLETE_ESCAPE_RE.sub("", _ANSI_ESCAPE_RE.sub("", text)).replace("\r\n", "\n")
    if "\r" in text:
        text = "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))
    if "\b" in text:
        characters: list[str] = []
        for character in text:
            if character == "\b":
                if characters and characters[-1] != "\n":
                    characters.pop()
            else:
                characters.append(character)
        text = "".join(characters)
    return text


def output_page(raw: bytes, byte_limit: int, line_limit: int) -> str:
    """Page source bytes without splitting UTF-8 or a short terminal escape."""
    text = raw[:byte_limit].decode("utf-8", errors="ignore")
    text = "".join(text.splitlines(keepends=True)[:line_limit])
    incomplete = _INCOMPLETE_ESCAPE_RE.search(text)
    if incomplete and incomplete.start() > 0:
        text = text[:incomplete.start()]
    # Keep CRLF together so the cleaner does not interpret a page boundary
    # as a progress update and hide the preceding line.
    if text.endswith("\r") and raw[len(text.encode("utf-8")):].startswith(b"\n"):
        text = text[:-1]
    return text


def _powershell_available(executable: str) -> bool:
    path = Path(executable)
    try:
        path.resolve(strict=True)
    except OSError:
        # Windows can launch App Execution Aliases even when realpath fails.
        try:
            if getattr(path.lstat(), "st_reparse_tag", None) != stat.IO_REPARSE_TAG_APPEXECLINK:
                return False
            result = subprocess.run(
                [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", "exit 0"],
                env=build_safe_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=5, **hidden_subprocess_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0
    return True


def resolve_shell(configured: str | None = None) -> str:
    override = configured or os.environ.get("K41_SHELL")
    if override:
        return override
    if platform.system() == "Windows":
        for name in ("pwsh", "powershell"):
            executable = shutil.which(name)
            if executable and _powershell_available(executable):
                return executable
        return os.environ.get("COMSPEC", "cmd.exe")
    return shutil.which("bash") or "/bin/sh"


class AgentTerminalSink(Protocol):
    def append(self, text: str) -> None: ...

    def publish(self) -> None: ...

    def finish(self, status: str, exit_code: int | None) -> None: ...


class AgentTerminalObserver(Protocol):
    def __call__(self, job: ProcessJob, *, command: str, cwd: str, tty: bool, has_secrets: bool,
                 send: Callable[[bytes], Awaitable[None]],
                 resize: Callable[[int, int], Awaitable[None]] | None,
                 stop: Callable[[], Awaitable[None]]) -> AgentTerminalSink | None: ...


@dataclass
class ProcessJob:
    id: str
    owner: str
    thread_id: str
    workspace: str
    process: subprocess.Popen[bytes] | HostTerminalProcess
    output_ref: str | None
    path: Path | None
    timeout_seconds: float
    storage: OutputStore
    context: InvocationContext
    registry: Any = None
    session_id: str | None = None
    started: float = field(default_factory=time.monotonic)
    status: str = "running"
    capture_truncated: bool = False
    stored_bytes: int = 0
    received_bytes: int = 0
    head: bytes = b""
    tail: bytes = b""
    storage_failed: bool = False
    buffer: bytes = b""
    lock: threading.Lock = field(default_factory=threading.Lock)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    skill_lease: Path | None = None
    skill_leases: tuple[Path, ...] = ()
    secret_values: tuple[str, ...] = field(default=(), repr=False)
    tty: bool = False
    pty_exit_code: int | None = None
    terminal_sink: AgentTerminalSink | None = field(default=None, repr=False)
    input_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def exit_code(self) -> int | None:
        return self.pty_exit_code if self.tty else self.process.poll()

    def publish_terminal(self) -> None:
        if self.terminal_sink is not None and self.status == "running":
            try:
                if self.exit_code() is None:
                    self.terminal_sink.publish()
            except Exception:
                logger.warning("Could not publish agent terminal session", exc_info=True)

    def capture(self, stream: Any, label: str) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        redactor = SecretRedactor(self.secret_values)
        try:
            while raw := os.read(stream.fileno(), 16 * 1024):
                text = decoder.decode(raw)
                if text:
                    self.append(redactor.feed(text), label)
            remaining = decoder.decode(b"", final=True)
            if remaining:
                self.append(redactor.feed(remaining), label)
        except (OSError, ValueError):
            pass
        finally:
            self.append(redactor.feed("", final=True), label)

    async def capture_pty(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while raw := await self.process.read():
                await asyncio.to_thread(self.append, decoder.decode(raw))
        except OSError:
            self.capture_truncated = True
        finally:
            await asyncio.to_thread(self.append, decoder.decode(b"", final=True))

    def append(self, text: str, label: str = "stdout") -> None:
        # Store sanitized pipe text. Stream read boundaries are not logical lines
        # and must never insert framing into output or its byte cursors.
        if not text:
            return
        raw = text.encode("utf-8")
        with self.lock:
            if self.terminal_sink is not None:
                try:
                    self.terminal_sink.append(text)
                except Exception:
                    logger.warning("Could not publish live agent terminal output", exc_info=True)
            self.received_bytes += len(raw)
            self.head = (self.head + raw)[:MAX_CAPTURE_BYTES // 2]
            self.tail = (self.tail + raw)[-MAX_CAPTURE_BYTES // 2:]
            limit = MAX_STORED_BYTES if self.path is not None else min(MAX_CAPTURE_BYTES, MAX_STORED_BYTES)
            remaining = limit - self.stored_bytes
            kept = raw[:remaining].decode("utf-8", errors="ignore").encode("utf-8")
            if kept:
                if self.path is None:
                    self.buffer += kept
                    self.stored_bytes += len(kept)
                    if not self.storage_failed and (
                        self.stored_bytes > MAX_MODEL_BYTES - 1024
                        or len(self.buffer.decode("utf-8").splitlines()) > MAX_MODEL_LINES - 4
                    ):
                        self.retain()
                elif not self.storage_failed:
                    try:
                        with self.path.open("ab") as handle:
                            handle.write(kept)
                        self.stored_bytes += len(kept)
                    except OSError:
                        self.storage_failed = True
                        self.capture_truncated = True
            self.capture_truncated |= len(kept) < len(raw)

    def retain(self) -> None:
        """Spill buffered output under the caller's lock only when it needs paging."""
        path = None
        try:
            reference, path = self.storage.create_output(self.context)
            path.write_bytes(self.buffer)
        except (CodingError, OSError, ValueError):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            self.storage_failed = self.capture_truncated = True
            return
        self.output_ref, self.path = reference, path
        self.buffer = b""
        if not self.finished.is_set():
            self.storage.active_paths.add(path)

    def retained_plain(self) -> str:
        """Legacy consumers receive exact retained pipe text."""
        with self.lock:
            raw = self.path.read_bytes() if self.path is not None else self.buffer
            return raw.decode("utf-8", errors="replace")


class ProcessManager:
    def __init__(self, storage: OutputStore, *, register_sessions: bool = True,
                 terminal_observer: AgentTerminalObserver | None = None) -> None:
        self.register_sessions = register_sessions
        self.terminal_observer = terminal_observer
        self.remote = None
        self.storage = storage
        self.jobs: dict[str, ProcessJob] = {}
        self.retiring_jobs: dict[str, ProcessJob] = {}

    async def start(self, context: InvocationContext, command: str, cwd: Path,
                    timeout_seconds: float, shell: str, *, execution_secrets: dict[str, str] | None = None,
                    tty: bool = False, show_in_terminal: bool = False) -> ProcessJob:
        execution_secrets = dict(execution_secrets or {})
        if tty and context.backend != "local":
            raise CodingError("unsupported_terminal", "Interactive terminals are only available on the host.")
        if tty and execution_secrets:
            raise CodingError("unsupported_terminal", "Commands with execution secrets must run without a TTY.")
        try:
            validate_execution_secrets(execution_secrets, context.skill_environment)
        except ValueError as exc:
            raise CodingError("invalid_secret_environment", str(exc)) from None
        original_command = command
        name = Path(shell).name.lower()
        powershell_flags = ["-NoLogo", "-NoProfile"]
        if not tty:
            powershell_flags.append("-NonInteractive")
        if name in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}:
            command = "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)\n[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n$OutputEncoding = [Console]::OutputEncoding\n" + command
            command += "\n$k41CommandSucceeded = $?\nif (-not $k41CommandSucceeded) { if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; exit 1 }\nexit 0"
            argv = [shell, *powershell_flags, "-Command", command]
        elif name in {"cmd", "cmd.exe"}:
            argv = [shell, "/D", "/S", "/C", command]
        else:
            argv = [shell, "-c", command]
        script = None
        if len(command) > 8000:
            suffix = ".ps1" if "powershell" in name or "pwsh" in name else ".cmd" if "cmd" in name else ".sh"
            script = self.storage.owner_dir(context) / f"{uuid.uuid4().hex}{suffix}"
            script.write_text(command, encoding="utf-8-sig" if suffix == ".ps1" else "utf-8")
            argv = [shell, *powershell_flags, "-File", str(script)] if suffix == ".ps1" else [shell, "/D", "/C", str(script)] if suffix == ".cmd" else [shell, str(script)]
        environment = build_safe_env(extra_vars={"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
                                               "PYTHONDONTWRITEBYTECODE": "1", "K41_WORKSPACE_ROOT": context.workspace,
                                               **dict(context.skill_environment)})
        environment.update(execution_secrets)
        if tty:
            environment["TERM"] = "xterm-256color"
        if execution_secrets.keys() & {"GH_TOKEN", "GITHUB_TOKEN"} and "GIT_CONFIG_COUNT" not in environment:
            # Reset existing GitHub helpers so they cannot store the process token on disk.
            environment.update(
                GIT_CONFIG_COUNT="2",
                GIT_CONFIG_KEY_0="credential.https://github.com.helper",
                GIT_CONFIG_VALUE_0="",
                GIT_CONFIG_KEY_1="credential.https://github.com.helper",
                GIT_CONFIG_VALUE_1=_GITHUB_CREDENTIAL_HELPER,
            )
        lease_root = Path(context.workspace) / ".k41-agent" / "skills"
        if os.name == "nt" and not str(lease_root).startswith("\\\\?\\"):
            lease_root = Path("\\\\?\\" + str(lease_root.resolve()))
        skill_lease = None
        if lease_root.is_dir():
            skill_lease = lease_root / (".skill-lease-" + uuid.uuid4().hex)
            try:
                skill_lease.write_text(str(os.getpid()))
            except OSError as exc:
                logger.debug("Failed to create skill process lease %s: %s", skill_lease, exc)
                skill_lease = None
        skill_leases = []
        for root in context.skill_roots:
            path = Path(root).resolve()
            if os.name == "nt" and not str(path).startswith("\\\\?\\"):
                raw = str(path)
                path = Path("\\\\?\\UNC\\" + raw[2:] if raw.startswith("\\\\") else "\\\\?\\" + raw)
            if context.skill_cache_root and comparable_path(path).is_relative_to(comparable_path(context.skill_cache_root)) or (
                comparable_path(path).is_relative_to(comparable_path(context.workspace) / ".k41-agent" / "s")
            ):
                lease = path / (".skill-lease-" + uuid.uuid4().hex)
                try:
                    lease.write_text(str(os.getpid()))
                except OSError as exc:
                    logger.debug("Failed to create skill process lease %s: %s", lease, exc)
                    continue
                skill_leases.append(lease)
        spawn = asyncio.create_task(self._spawn(argv, cwd, environment, tty))
        try:
            try:
                process = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                process = await spawn
                if tty:
                    await process.close()
                else:
                    await asyncio.to_thread(kill_tree, process)
                    await asyncio.to_thread(process.wait, timeout=5)
                    for stream in (process.stdin, process.stdout, process.stderr):
                        if stream:
                            stream.close()
                    if containment := getattr(process, "coding_job", None):
                        containment.close()
                raise
        except BaseException:
            self._release_job_files(script, skill_lease, *skill_leases)
            raise
        registry = None
        session_id = None
        if self.register_sessions:
            from agent.modules.agent_runtime import current_session_id_var, get_active_session_registry
            registry = get_active_session_registry()
            session_id = current_session_id_var.get()
            if session_id:
                registry.register_pid(session_id, process.pid)
        job = ProcessJob(uuid.uuid4().hex, context.owner, context.thread_id, context.workspace,
                         process, None, None, timeout_seconds, self.storage, context, registry, session_id, tty=tty)
        job.skill_lease = skill_lease
        job.skill_leases = tuple(skill_leases)
        job.secret_values = tuple(execution_secrets.values())
        self.jobs[job.id] = job
        if show_in_terminal and self.terminal_observer is not None:
            try:
                job.terminal_sink = self.terminal_observer(
                    job, command=SecretRedactor(job.secret_values).feed(original_command, final=True),
                    cwd=str(cwd), tty=tty, has_secrets=bool(execution_secrets),
                    send=lambda data: self._send_from_terminal(job, data),
                    resize=process.resize if tty else None, stop=lambda: self.stop(job),
                )
            except Exception:
                logger.warning("Could not register agent process with the terminal service", exc_info=True)
        job.task = asyncio.create_task(self._watch(job, script))
        return job

    @staticmethod
    async def _spawn(argv: list[str], cwd: Path, environment: dict[str, str], tty: bool):
        if tty:
            from agent.modules.workspaces import open_host_terminal

            return await open_host_terminal(argv, cwd=str(cwd), env=environment, cols=80, rows=24)
        options = hidden_subprocess_kwargs(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        return await asyncio.to_thread(spawn_contained, argv, cwd=str(cwd), stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment,
                                       start_new_session=os.name != "nt", **options)

    @staticmethod
    def _release_job_files(*paths: Path | None) -> None:
        for path in paths:
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logger.debug("Failed to remove temporary command file or skill lease", exc_info=True)

    async def _watch(self, job: ProcessJob, script: Path | None) -> None:
        terminal_publication = None
        if job.terminal_sink is not None:
            delay = max(0, job.started + _TERMINAL_PUBLICATION_DELAY_SECONDS - time.monotonic())
            terminal_publication = asyncio.get_running_loop().call_later(delay, job.publish_terminal)
        try:
            if job.tty:
                await self._watch_pty(job)
            else:
                await self._watch_pipes(job)
        except asyncio.CancelledError:
            job.status = "cancelled"
            raise
        except Exception:
            job.status = "error"
            logger.warning("Failed to monitor agent command", exc_info=True)
        finally:
            if terminal_publication is not None:
                terminal_publication.cancel()
            if job.session_id:
                job.registry.unregister_pid(job.session_id, job.process.pid)
            self._release_job_files(script, job.skill_lease, *job.skill_leases)
            with job.lock:
                terminal_sink, job.terminal_sink = job.terminal_sink, None
                job.finished.set()
                if job.path is not None:
                    self.storage.active_paths.discard(job.path)
            self.retiring_jobs.pop(job.id, None)
            if terminal_sink is not None:
                try:
                    terminal_sink.finish(job.status, job.exit_code())
                except Exception:
                    logger.warning("Could not settle agent terminal state", exc_info=True)

    async def _watch_pty(self, job: ProcessJob) -> None:
        capture = asyncio.create_task(job.capture_pty())
        wait = asyncio.create_task(job.process.wait())
        try:
            job.pty_exit_code = await asyncio.wait_for(asyncio.shield(wait), job.timeout_seconds)
            if job.status == "running":
                job.status = "completed"
        except TimeoutError:
            job.status = "timeout"
        finally:
            try:
                if job.status != "completed":
                    await job.process.close()
                try:
                    await asyncio.wait_for(asyncio.shield(capture), 1.5)
                except TimeoutError:
                    job.capture_truncated = True
            finally:
                try:
                    await job.process.close()
                    if job.pty_exit_code is None:
                        job.pty_exit_code = await asyncio.wait_for(asyncio.shield(wait), 5)
                finally:
                    for task in (capture, wait):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(capture, wait, return_exceptions=True)

    async def _watch_pipes(self, job: ProcessJob) -> None:
        readers = [threading.Thread(target=job.capture, args=(job.process.stdout, "stdout"), daemon=True),
                   threading.Thread(target=job.capture, args=(job.process.stderr, "stderr"), daemon=True)]
        for reader in readers:
            reader.start()
        try:
            try:
                await asyncio.to_thread(job.process.wait, timeout=job.timeout_seconds)
                if job.status == "running":
                    job.status = "completed"
            except subprocess.TimeoutExpired:
                job.status = "timeout"
                await asyncio.to_thread(kill_tree, job.process)
            except asyncio.CancelledError:
                job.status = "cancelled"
                await asyncio.to_thread(kill_tree, job.process)
                raise
        finally:
            # Descendants may retain pipes after their parent exits. Bound drain.
            for reader in readers:
                await asyncio.to_thread(reader.join, 1.5)
            if any(reader.is_alive() for reader in readers):
                job.capture_truncated = True
            await asyncio.to_thread(kill_tree, job.process)
            await asyncio.to_thread(job.process.wait, timeout=5)
            for reader in readers:
                await asyncio.to_thread(reader.join, 0.5)
            if os.name == "nt":
                for reader in readers:
                    if reader.is_alive():
                        cancel_pipe_read(reader)
                        await asyncio.to_thread(reader.join, 0.5)
            for stream in (job.process.stdin, job.process.stdout, job.process.stderr):
                if stream:
                    try:
                        if any(reader.is_alive() for reader in readers):
                            threading.Thread(target=stream.close, daemon=True).start()
                        else:
                            stream.close()
                    except OSError:
                        pass
            if containment := getattr(job.process, "coding_job", None):
                containment.close()
            with job.lock:
                if not any(reader.is_alive() for reader in readers):
                    job.secret_values = ()

    def get(self, context: InvocationContext, process_id: str) -> ProcessJob:
        job = self.jobs.get(process_id)
        if job is None or job.owner != context.owner:
            raise CodingError("not_found", "Process does not exist in this workspace/thread; jobs are not recovered after restart.")
        return job

    async def observe(self, job: ProcessJob, cursor: int = 0, yield_time_ms: int = 0,
                      *, preview: bool = False) -> ToolResult:
        if not job.finished.is_set() and yield_time_ms:
            try:
                await asyncio.wait_for(job.finished.wait(), yield_time_ms / 1000)
            except TimeoutError:
                pass
        with job.lock:
            if cursor < 0 or cursor > job.stored_bytes:
                raise CodingError("invalid_input", "Output cursor is outside the retained output.")
            size = min(MAX_MODEL_BYTES - 1024 + 1, job.stored_bytes - cursor)
            if job.path is None:
                raw = job.buffer[cursor:cursor + size]
            else:
                with job.path.open("rb") as handle:
                    handle.seek(cursor)
                    raw = handle.read(size)
            if raw and (raw[0] & 0xC0) == 0x80:
                raise CodingError("invalid_input", "Use a cursor returned by the previous observation, on a UTF-8 boundary.")
            output = output_page(raw, MAX_MODEL_BYTES - 1024, MAX_MODEL_LINES - 8)
            consumed = len(output.encode("utf-8"))
            more = cursor + consumed < job.stored_bytes
            tail_preview = ""
            if preview and (more or job.capture_truncated):
                output = output_page(raw, MAX_MODEL_BYTES // 2 - 1024, (MAX_MODEL_LINES - 12) // 2)
                consumed = len(output.encode("utf-8"))
                end = clean_terminal_output(job.tail.decode("utf-8", errors="ignore"))
                end = end.encode("utf-8")[-(MAX_MODEL_BYTES // 2 - 1024):].decode("utf-8", errors="ignore")
                end = "".join(end.splitlines(keepends=True)[-(MAX_MODEL_LINES - 12) // 2:])
                tail_preview = "\n[tail preview; subsequent cursor reads continue through the retained output]\n" + end
                more = cursor + consumed < job.stored_bytes
            data = {"process_id": job.id, "state": job.status, "exit_code": job.exit_code(),
                    "cursor": cursor + consumed, "received_bytes": job.received_bytes,
                    "stored_bytes": job.stored_bytes, "tail_preview": bool(tail_preview),
                    "elapsed_seconds": round(time.monotonic() - job.started, 3)}
            relative = job.path.relative_to(Path(job.workspace)).as_posix() if job.path is not None else None
            output_refs = [job.output_ref] if relative is not None else []
            output_paths = [relative] if relative is not None else []
            finished = job.finished.is_set()
        if not finished:
            outcome = f"Process {job.id}: running; next_cursor={data['cursor']}."
            display_outcome = "Process is still running."
        elif data["state"] == "timeout":
            outcome = display_outcome = "Command timed out."
        elif data["state"] == "cancelled":
            outcome = display_outcome = "Command was cancelled."
        elif data["state"] == "error":
            outcome = display_outcome = "Command monitoring failed."
        else:
            outcome = display_outcome = f"Command exited with code {data['exit_code']}."
        footer = f"\n\n{outcome}"
        data["output_paths"] = output_paths
        marker = f"\n[more output; read_process_output process_id={job.id} cursor={data['cursor']}" if more else ""
        if more:
            marker += f"; read path={relative} byte_offset=0]" if relative is not None else "]"
        loss_marker = "\n[capture quota exceeded or pipe drain incomplete; some output was lost]" if job.capture_truncated else ""
        body = (clean_terminal_output(output) or "(no output)") + tail_preview
        content, cut = bounded_text(body + footer + marker + loss_marker)
        display_marker = ""
        if more:
            display_marker = f"\n[more output available; saved in {relative}]" if relative else "\n[more output available]"
        display, display_cut = bounded_text(body + display_marker + loss_marker + f"\n\n{display_outcome}")
        result = ToolResult(status="success" if finished else "running", data=data,
                            content=content, display_content=display if display != content else None,
                            display_truncated=more or display_cut,
                            output_refs=output_refs, output_paths=output_paths, capture_truncated=job.capture_truncated,
                            output_truncated=more or cut)
        if finished and data["state"] in {"timeout", "cancelled"}:
            result.status = "error"
            result.error = ResultError(code=data["state"], message=f"Process {data['state']}.")
        elif finished and data["state"] == "error":
            result.status = "error"
            result.error = ResultError(code="execution_error", message=outcome)
        elif finished and data["exit_code"] not in {None, 0}:
            result.status = "error"
            result.error = ResultError(code="nonzero_exit", message=outcome,
                                       details={"exit_code": data["exit_code"]})
        return result

    async def send(self, job: ProcessJob, text: str) -> None:
        await self._send(job, text.encode("utf-8"))

    async def _send_from_terminal(self, job: ProcessJob, data: bytes) -> None:
        # A disconnected viewer must not cancel the shared command or release
        # the write lock while its stdin write is still in flight.
        task = asyncio.create_task(self._send(job, data))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def _send(self, job: ProcessJob, data: bytes) -> None:
        def write() -> None:
            if job.process.stdin:
                job.process.stdin.write(data)
                job.process.stdin.flush()

        async with job.input_lock:
            if job.finished.is_set() or job.exit_code() is not None:
                raise CodingError("execution_error", "Process is no longer running.")
            try:
                operation = job.process.write(data) if job.tty else asyncio.to_thread(write)
                await asyncio.wait_for(operation, timeout=3)
            except TimeoutError as exc:
                await self.stop(job)
                raise CodingError("timeout", "Stdin write timed out; the process was stopped.") from exc
            except OSError as exc:
                raise CodingError("execution_error", "Could not write to process input.") from exc
            except asyncio.CancelledError:
                await self.stop(job)
                raise

    async def stop(self, job: ProcessJob) -> None:
        if not job.finished.is_set():
            job.status = "cancelled"
            if job.tty:
                await job.process.close()
            else:
                await asyncio.to_thread(kill_tree, job.process)
            await job.finished.wait()

    def stop_thread_now(self, thread_id: str) -> int:
        from agent.shared.thread_ids import resolve_thread_id

        thread_id = resolve_thread_id(thread_id)
        self.storage.clear_thread_grants(thread_id)
        jobs = [job for job in self.jobs.values()
                if resolve_thread_id(job.thread_id) == thread_id
                or resolve_thread_id(job.thread_id).startswith(f"{thread_id}:sub:")]
        for job in jobs:
            self.jobs.pop(job.id, None)
            if not job.finished.is_set():
                self.retiring_jobs[job.id] = job
                job.status = "cancelled"
                if job.tty:
                    job.task.get_loop().call_soon_threadsafe(self._schedule_stop, job)
                else:
                    threading.Thread(target=kill_tree, args=(job.process,), daemon=True).start()
        return len(jobs) + (self.remote.stop_thread_now(thread_id) if self.remote else 0)

    def _schedule_stop(self, job: ProcessJob) -> None:
        asyncio.create_task(self.stop(job))

    async def stop_thread(self, thread_id: str) -> None:
        from agent.shared.thread_ids import resolve_thread_id

        thread_id = resolve_thread_id(thread_id)
        jobs = {**self.jobs, **self.retiring_jobs}
        owned = [job for job in jobs.values()
                 if resolve_thread_id(job.thread_id) == thread_id
                 or resolve_thread_id(job.thread_id).startswith(f"{thread_id}:sub:")]
        await asyncio.gather(*(self.stop(job) for job in owned))
        self.stop_thread_now(thread_id)

    async def stop_workspace(self, workspace: str) -> None:
        jobs = [job for job in {**self.jobs, **self.retiring_jobs}.values() if job.workspace == workspace]
        await asyncio.gather(*(self.stop(job) for job in jobs))
        for job in jobs:
            self.jobs.pop(job.id, None)

    async def close(self) -> None:
        await self.storage.close()
        if self.remote:
            await self.remote.close()
        await asyncio.gather(*(self.stop(job) for job in {**self.jobs, **self.retiring_jobs}.values()))
        self.jobs.clear()
        self.retiring_jobs.clear()
