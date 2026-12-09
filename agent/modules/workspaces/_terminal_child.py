"""Establish the terminal or wait for containment before executing a shell."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress


def _run_windows(gate_name: str, argv: list[str]) -> int:
    import _winapi
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.OpenEventW.restype = wintypes.HANDLE
    event = kernel.OpenEventW(0x00100000, False, gate_name)  # SYNCHRONIZE
    if not event:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if _winapi.WaitForSingleObject(event, 10_000) != _winapi.WAIT_OBJECT_0:
            raise TimeoutError("Terminal startup did not receive the containment signal.")
    finally:
        _winapi.CloseHandle(event)

    # The shell receives console interrupts directly. Keep its launcher alive
    # to relay the actual shell's exit code after a foreground command stops.
    kernel.SetConsoleCtrlHandler.argtypes = (ctypes.c_void_p, wintypes.BOOL)
    kernel.SetConsoleCtrlHandler.restype = wintypes.BOOL
    if not kernel.SetConsoleCtrlHandler(None, False):
        raise ctypes.WinError(ctypes.get_last_error())
    signal.signal(signal.SIGINT, lambda *_: None)
    signal.signal(signal.SIGBREAK, lambda *_: None)
    return subprocess.call(argv)


class _TerminalStopped(BaseException):
    pass


def _stop_terminal(*_) -> None:
    raise _TerminalStopped


def _run_linux(argv: list[str]) -> int:
    import ctypes

    import psutil

    # Keep orphaned descendants attached to this launcher even after setsid().
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))

    signal.signal(signal.SIGTERM, _stop_terminal)
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):
        # A handler protects the launcher and is reset when the command execs.
        signal.signal(sig, lambda *_: None)

    try:
        status = subprocess.call(argv)
    except _TerminalStopped:
        status = -signal.SIGTERM
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        supervisor = psutil.Process()
        while True:
            for child in supervisor.children():
                with suppress(psutil.NoSuchProcess):
                    child.kill()
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                break
            time.sleep(0.01)

    if status < 0:
        sig = -status
        if sig != signal.SIGKILL:
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
    return status


def main() -> None:
    args = sys.argv[1:]
    if os.name == "nt":
        raise SystemExit(_run_windows(args[0], args[1:]))

    import fcntl
    import termios

    fcntl.ioctl(sys.stdin.fileno(), termios.TIOCSCTTY, 0)
    if sys.platform == "linux":
        raise SystemExit(_run_linux(args))
    os.execv(args[0], args)


if __name__ == "__main__":
    main()
