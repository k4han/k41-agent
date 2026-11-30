"""Cross-platform subprocess containment and termination."""

import os
import signal
import subprocess

from agent.shared.infrastructure.subprocess_utils import hidden_subprocess_kwargs

if os.name == "nt":
    from agent.modules.tools.runtime.windows_job import spawn_contained
else:
    spawn_contained = subprocess.Popen


def kill_tree(process: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        containment = getattr(process, "coding_job", None)
        if containment:
            try:
                containment.terminate()
                return
            except OSError:
                pass
        if process.poll() is not None:
            return
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                           capture_output=True, timeout=5, **hidden_subprocess_kwargs())
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if process.poll() is None:
        process.kill()
