import asyncio
import os
import re
import shutil
import sys
from pathlib import Path

import psutil
import pytest

from agent.modules.tools.runtime.sandbox import build_safe_env
from agent.modules.workspaces import WorkspaceRef
from agent.modules.workspaces.terminal import (
    WorkspaceTerminalProcess,
    _terminal_shell_startup,
    open_local_workspace_terminal,
)
from agent.modules.workspaces.terminal_host import open_host_terminal


async def start_python(script, cwd, *, cols=92, rows=34):
    return await open_host_terminal(
        [sys.executable, "-X", "utf8", "-c", script],
        cwd=str(cwd),
        env=build_safe_env(extra_vars={"TERM": "xterm-256color"}),
        cols=cols,
        rows=rows,
    )


async def read_until(terminal: WorkspaceTerminalProcess, marker: bytes) -> bytes:
    output = bytearray()
    async with asyncio.timeout(10):
        while marker not in output:
            chunk = await terminal.read()
            assert chunk, bytes(output)
            output.extend(chunk)
    return bytes(output)


@pytest.mark.parametrize(("shell", "args"), [
    ("powershell.exe", ["-NoLogo"]),
    ("pwsh", ["-NoLogo"]),
    ("cmd.exe", []),
    ("bash", ["-i"]),
    ("bash.exe", ["-i"]),
])
def test_workspace_default_prompt_uses_normal_shell_startup(shell, args, monkeypatch):
    monkeypatch.setenv("PROMPT", "host-prompt$G")
    argv, env = _terminal_shell_startup(shell, two_line_prompt=False)
    assert argv == [shell, *args]
    assert "PS1" not in env
    assert env.get("PROMPT") == ("host-prompt$G" if shell == "cmd.exe" else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("shell", ["powershell", "cmd"] if os.name == "nt" else ["bash", "/bin/sh"])
async def test_workspace_two_line_prompt_tracks_current_directory(tmp_path, shell):
    executable = shutil.which(shell)
    if executable is None:
        pytest.skip(f"{shell} is unavailable")
    workspace = tmp_path.resolve() / "workspace with spaces"
    workspace.mkdir()
    terminal = await open_local_workspace_terminal(
        WorkspaceRef(locator=str(workspace)), cols=240, rows=30, shell=executable, two_line_prompt=True,
    )

    def prompt(path: Path) -> bytes:
        return f"{path}\r\n$: ".encode()

    try:
        await read_until(terminal, prompt(workspace))
        await terminal.write(b"cd ..\r")
        await read_until(terminal, prompt(workspace.parent))
    finally:
        await terminal.close()


def test_two_line_prompt_keeps_windows_startup_options():
    powershell, _ = _terminal_shell_startup("powershell.exe", two_line_prompt=True)
    cmd, _ = _terminal_shell_startup("cmd.exe", two_line_prompt=True)
    assert powershell[:4] == ["powershell.exe", "-NoLogo", "-NoExit", "-Command"]
    assert cmd == ["cmd.exe", "/K", "prompt $P$_$$:$S"]


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Uses the POSIX Bash startup file")
async def test_two_line_prompt_preserves_bashrc_aliases_and_environment(tmp_path):
    shell = shutil.which("bash")
    if shell is None:
        pytest.skip("Bash is unavailable")
    profile_home = tmp_path / "home"
    profile_home.mkdir()
    (profile_home / ".bashrc").write_text(
        "export PROFILE_MARKER=kept\nalias profile_check='echo PROFILE_MARKER:$PROFILE_MARKER'\n"
        "PS1='original prompt> '\n",
        encoding="utf-8",
    )
    argv, options = _terminal_shell_startup(shell, two_line_prompt=True)
    env = build_safe_env(extra_vars={**options, "HOME": str(profile_home)})
    terminal = await open_host_terminal(argv, cwd=str(tmp_path), env=env, cols=240, rows=24)
    try:
        await read_until(terminal, f"{tmp_path.resolve()}\r\n$: ".encode())
        await terminal.write(b"profile_check\r")
        await read_until(terminal, b"PROFILE_MARKER:kept")
    finally:
        await terminal.close()


@pytest.mark.asyncio
async def test_host_terminal_io_resize_exit_and_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("K41_TEST_SERVER_SECRET", "not-for-the-terminal")
    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    script = (
        "import os, sys; from pathlib import Path; "
        "size = os.get_terminal_size(); "
        "assert 'K41_TEST_SERVER_SECRET' not in os.environ; "
        "print(f'READY:{Path.cwd().name}:{size.columns}x{size.lines}', flush=True); "
        "answer = input(); size = os.get_terminal_size(); "
        "print(f'RESULT:{ord(answer)}:{size.columns}x{size.lines}', flush=True); "
        "sys.exit(7)"
    )
    terminal = await start_python(script, workspace)
    try:
        await read_until(terminal, b"READY:workspace with spaces:92x34")
        await terminal.resize(100, 39)
        character = "\u00e9".encode()
        await terminal.write(character[:1])
        await terminal.write(character[1:] + b"\r")
        await read_until(terminal, b"RESULT:233:100x39")
        assert await asyncio.wait_for(terminal.wait(), 5) == 7
    finally:
        await terminal.close()
    await terminal.close()
    assert await terminal.wait() == 7
    assert await terminal.read() == b""


@pytest.mark.asyncio
async def test_host_terminal_ctrl_c_preserves_session(tmp_path):
    script = """\
import time
try:
    print("WAITING", flush=True)
    time.sleep(30)
except KeyboardInterrupt:
    print("INTERRUPTED", flush=True)
print("NEXT:" + input(), flush=True)
"""
    terminal = await start_python(script, tmp_path)
    try:
        await read_until(terminal, b"WAITING")
        await terminal.write(b"\x03")
        await read_until(terminal, b"INTERRUPTED")
        await terminal.write(b"input-after-interrupt\r")
        await read_until(terminal, b"NEXT:input-after-interrupt")
        assert await asyncio.wait_for(terminal.wait(), 5) == 0
    finally:
        await terminal.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["group"] if os.name == "nt" else ["group", "session", "orphan"])
async def test_closing_host_terminal_stops_descendants(tmp_path, mode):
    launcher = """
import os, subprocess, sys
options = {'creationflags': subprocess.DETACHED_PROCESS} if os.name == 'nt' else {'process_group': 0}
if MODE != "group":
    options = {"start_new_session": True}
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **options)
print(child.pid, flush=True)
"""
    launcher = f"MODE = {mode!r}\n" + launcher
    if mode == "orphan":
        start_child = f"pid = int(subprocess.check_output([sys.executable, '-c', {launcher!r}]))"
    else:
        start_child = launcher.replace("print(child.pid, flush=True)", "pid = child.pid")
    script = start_child + "\nimport time\nprint(f'CHILD:{pid}:STARTED', flush=True)\ntime.sleep(60)"
    script = "import subprocess, sys\n" + script
    terminal = await start_python(script, tmp_path)
    child = None
    try:
        output = await read_until(terminal, b":STARTED")
        child = psutil.Process(int(re.search(rb"CHILD:(\d+):STARTED", output)[1]))
        waiting = asyncio.create_task(terminal.wait())
        await terminal.close()
        assert await asyncio.wait_for(waiting, 5) == await terminal.wait()

        async with asyncio.timeout(5):
            while child.is_running():
                try:
                    if child.status() == psutil.STATUS_ZOMBIE:
                        break
                except psutil.NoSuchProcess:
                    break
                await asyncio.sleep(0.05)
    finally:
        await terminal.close()
        if child is not None and child.is_running():
            try:
                child.kill()
            except psutil.NoSuchProcess:
                pass
