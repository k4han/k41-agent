"""Run an interactive host process with a controlling pseudoterminal."""

from __future__ import annotations

import asyncio
import codecs
import errno
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Protocol

import psutil

_CHILD = str(Path(__file__).with_name("_terminal_child.py"))
_READ_SIZE = 16 * 1024
_WRITE_TIMEOUT = 3
_TERMINAL_ID_ENV = "K41_TERMINAL_ID"


class _HostTerminal(Protocol):
    pid: int

    def read(self) -> bytes | None: ...
    def write(self, data: bytes) -> None: ...
    def resize(self, cols: int, rows: int) -> None: ...
    def poll(self) -> int | None: ...
    def close(self) -> None: ...


class HostTerminalProcess:
    def __init__(self, terminal: _HostTerminal) -> None:
        self._terminal = terminal
        self.pid = terminal.pid
        self._write_lock = asyncio.Lock()
        self._close_task: asyncio.Task[None] | None = None

    async def read(self) -> bytes:
        """Return the next output chunk, or empty bytes after EOF."""
        while (chunk := await asyncio.to_thread(self._terminal.read)) is None:
            await asyncio.sleep(0.025)
        return chunk

    async def write(self, data: bytes) -> None:
        pending = asyncio.create_task(self._send(data))
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            pending.add_done_callback(_consume_failure)
            raise

    async def _send(self, data: bytes) -> None:
        async with self._write_lock:
            if self._close_task is not None:
                raise BrokenPipeError("The terminal is closed.")
            try:
                await asyncio.wait_for(asyncio.to_thread(self._terminal.write, data), _WRITE_TIMEOUT)
            except TimeoutError:
                await self.close()
                raise TimeoutError("Terminal input timed out.") from None

    async def resize(self, cols: int, rows: int) -> None:
        _validate_size(cols, rows)
        await asyncio.to_thread(self._terminal.resize, cols, rows)

    async def wait(self) -> int:
        while (status := await asyncio.to_thread(self._terminal.poll)) is None:
            await asyncio.sleep(0.05)
        return status

    async def close(self) -> None:
        if self._close_task is None:
            self._close_task = asyncio.create_task(asyncio.to_thread(self._terminal.close))
        await asyncio.shield(self._close_task)


def _validate_size(cols: int, rows: int) -> None:
    if not (1 <= cols <= 32767 and 1 <= rows <= 32767):
        raise ValueError("Terminal columns and rows must be between 1 and 32767.")


async def open_host_terminal(
    argv: Sequence[str], *, cwd: str, env: dict[str, str], cols: int, rows: int
) -> HostTerminalProcess:
    _validate_size(cols, rows)
    launch = asyncio.create_task(asyncio.to_thread(_spawn_host_terminal, argv, cwd, env, cols, rows))
    try:
        return HostTerminalProcess(await asyncio.shield(launch))
    except asyncio.CancelledError:
        try:
            terminal = await asyncio.shield(launch)
        except asyncio.CancelledError:
            launch.add_done_callback(_close_cancelled_launch)
        except Exception:
            pass
        else:
            await HostTerminalProcess(terminal).close()
        raise


def _close_cancelled_launch(launch: asyncio.Task[_HostTerminal]) -> None:
    if not launch.cancelled() and launch.exception() is None:
        cleanup = asyncio.get_running_loop().run_in_executor(None, launch.result().close)
        cleanup.add_done_callback(_consume_failure)


def _consume_failure(future: asyncio.Future) -> None:
    if not future.cancelled():
        future.exception()


def _spawn_host_terminal(
    argv: Sequence[str], cwd: str, env: dict[str, str], cols: int, rows: int
) -> _HostTerminal:
    if not argv:
        raise ValueError("A terminal executable is required.")
    if any(not key or "=" in key or "\0" in key or "\0" in value for key, value in env.items()):
        raise ValueError("Invalid terminal environment.")
    executable = shutil.which(argv[0], path=env.get("PATH", os.defpath))
    if not executable:
        raise FileNotFoundError("The terminal executable was not found.")
    if os.name == "nt":
        command = [os.path.abspath(executable), *argv[1:]]
        return _spawn_windows_terminal(command, cwd, env, cols, rows)
    command = [str(Path(executable).resolve()), *argv[1:]]
    return _spawn_posix_terminal(command, cwd, env, cols, rows)


class _PosixTerminal:
    def __init__(self, master: int, process: subprocess.Popen[bytes], terminal_id: str | None) -> None:
        self.pid = process.pid
        self._master = master
        self._process = process
        self._lock = threading.Lock()
        self._terminal_id = terminal_id
        self._descendants: dict[int, psutil.Process] = {}
        self._next_scan = 0.0

    def _track_descendants(self) -> None:
        with suppress(psutil.NoSuchProcess):
            for child in psutil.Process(self.pid).children(recursive=True):
                self._descendants[child.pid] = child
        self._descendants = {pid: child for pid, child in self._descendants.items() if child.is_running()}

    def read(self) -> bytes | None:
        with self._lock:
            if self._master == -1:
                return b""
            try:
                return os.read(self._master, _READ_SIZE)
            except BlockingIOError:
                return None
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                return b""

    def write(self, data: bytes) -> None:
        import select

        deadline = time.monotonic() + _WRITE_TIMEOUT
        pending = memoryview(data)
        while pending:
            with self._lock:
                if self._master == -1 or self._process.poll() is not None:
                    raise BrokenPipeError("The terminal process has exited.")
                try:
                    pending = pending[os.write(self._master, pending):]
                    continue
                except BlockingIOError:
                    delay = min(0.05, deadline - time.monotonic())
                    if delay <= 0:
                        raise TimeoutError("Terminal input timed out.") from None
                    select.select([], [self._master], [], delay)

    def resize(self, cols: int, rows: int) -> None:
        import termios

        with self._lock:
            if self._master != -1:
                termios.tcsetwinsize(self._master, (rows, cols))

    def poll(self) -> int | None:
        status = self._process.poll()
        if self._terminal_id is not None and status is None:
            with self._lock:
                now = time.monotonic()
                if self._master != -1 and now >= self._next_scan:
                    self._next_scan = now + 0.25
                    self._track_descendants()
        return status

    def close(self) -> None:
        with self._lock:
            if self._master == -1:
                return
            if self._terminal_id is not None and self._process.poll() is None:
                self._track_descendants()
            os.close(self._master)
            self._master = -1

        if self._terminal_id is None:
            # The Linux launcher owns the entire tree and reaps adopted orphans.
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
                return
            except subprocess.TimeoutExpired:
                self._track_descendants()

        self._process.kill()
        for child in self._descendants.values():
            with suppress(psutil.Error):
                child.kill()
        for child in psutil.process_iter():
            if child.pid == self.pid:
                continue
            with suppress(OSError, psutil.Error):
                if os.getsid(child.pid) == self.pid or (
                    self._terminal_id is not None
                    and child.uids().real == os.getuid()
                    and child.environ().get(_TERMINAL_ID_ENV) == self._terminal_id
                ):
                    child.kill()
        self._process.wait(timeout=5)


def _spawn_posix_terminal(
    argv: list[str], cwd: str, env: dict[str, str], cols: int, rows: int
) -> _PosixTerminal:
    import pty
    import termios

    terminal_id = None
    if sys.platform != "linux":
        # Identify reparented children on platforms without a subreaper.
        terminal_id = secrets.token_hex(16)
        env = {**env, _TERMINAL_ID_ENV: terminal_id}
    master, slave = pty.openpty()
    try:
        os.set_blocking(master, False)
        termios.tcsetwinsize(slave, (rows, cols))
        process = subprocess.Popen(
            [sys.executable, "-I", _CHILD, *argv],
            cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
        )
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    return _PosixTerminal(master, process, terminal_id)


class _WindowsTerminal:
    def __init__(self, terminal, job, gate: int) -> None:
        self.pid = terminal.pid
        self._terminal = terminal
        self._job = job
        self._gate = gate
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._exit_code: int | None = None

    def read(self) -> bytes | None:
        from winpty import WinptyError

        terminal = self._terminal
        if terminal is None:
            return b""
        try:
            text = terminal.read(blocking=False)
            if text:
                return text.encode("utf-8", "replace")
            return b"" if terminal.iseof() else None
        except WinptyError as exc:
            if self._terminal is None:
                return b""
            raise OSError("Unable to read the Windows terminal.") from exc

    def write(self, data: bytes) -> None:
        from winpty import WinptyError

        terminal = self._terminal
        if terminal is None or self.poll() is not None:
            raise BrokenPipeError("The terminal process has exited.")
        text = self._decoder.decode(data)
        if text:
            try:
                written = terminal.write(text)
                if written != len(text.encode("utf-8")):
                    raise OSError("Windows terminal accepted only part of the input.")
            except WinptyError as exc:
                raise OSError("Unable to write to the Windows terminal.") from exc

    def resize(self, cols: int, rows: int) -> None:
        from winpty import WinptyError

        terminal = self._terminal
        if terminal is not None:
            try:
                terminal.set_size(cols, rows)
            except WinptyError as exc:
                raise OSError("Unable to resize the Windows terminal.") from exc

    def poll(self) -> int | None:
        import _winapi

        terminal = self._terminal
        if terminal is None:
            if self._exit_code is None:
                raise OSError("Windows terminal exit status is unavailable.")
            return self._exit_code
        if _winapi.WaitForSingleObject(terminal.fd, 0) == _winapi.WAIT_OBJECT_0:
            return _winapi.GetExitCodeProcess(terminal.fd)
        return None

    def close(self) -> None:
        import _winapi
        from winpty import WinptyError

        terminal = self._terminal
        if terminal is None:
            return
        try:
            self._job.close()
            with suppress(WinptyError):
                terminal.cancel_io()
            if _winapi.WaitForSingleObject(terminal.fd, 5000) != _winapi.WAIT_OBJECT_0:
                raise TimeoutError("Windows terminal process did not exit.")
            self._exit_code = _winapi.GetExitCodeProcess(terminal.fd)
        finally:
            _winapi.CloseHandle(self._gate)
            self._terminal = None


def _spawn_windows_terminal(
    argv: list[str], cwd: str, env: dict[str, str], cols: int, rows: int
) -> _WindowsTerminal:
    import _winapi
    from winpty import Backend, PTY, WinptyError

    from agent.modules.tools import WindowsJob

    name = r"Local\K41Terminal-" + secrets.token_hex(16)
    gate = _winapi.CreateEventW(0, True, False, name)
    terminal = None
    job = None
    try:
        terminal = PTY(cols, rows, backend=Backend.ConPTY)
        # A Windows venv launcher may start the actual interpreter before the
        # launcher is placed in the job. Launch the gated child's interpreter directly.
        python = Path(sys._base_executable)
        if python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        command = " " + subprocess.list2cmdline(["-I", _CHILD, name, *argv])
        env_items = sorted(env.items(), key=lambda pair: pair[0].upper())
        environment = "\0".join(f"{key}={value}" for key, value in env_items)
        if not terminal.spawn(str(python), cwd=cwd, env=environment + "\0\0", cmdline=command):
            raise OSError("Unable to launch the Windows terminal.")
        job = WindowsJob(terminal.pid, terminal.fd, track_descendants=False)
        _winapi.SetEvent(gate)
        return _WindowsTerminal(terminal, job, gate)
    except BaseException as exc:
        if job is not None:
            job.close()
        elif terminal is not None and terminal.fd is not None:
            with suppress(OSError):
                _winapi.TerminateProcess(terminal.fd, 1)
        _winapi.CloseHandle(gate)
        if isinstance(exc, WinptyError):
            raise OSError("Unable to start Windows ConPTY.") from exc
        raise
