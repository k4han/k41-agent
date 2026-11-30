"""Container-owned authorization, retained outputs and workspace transport."""

from pathlib import Path

from agent.modules.tools.permissions.engine import Permissions
from agent.modules.tools.runtime.remote import RemoteWorkspaceRuntime
from agent.modules.tools.runtime.results import ToolResult
from agent.modules.tools.runtime.storage import OutputStore, digest


class WorkspaceToolRuntime:
    def __init__(self, root: Path) -> None:
        self.storage = OutputStore(root, result_loader=ToolResult.model_validate)
        self.permissions = Permissions(self.storage)
        self.remote = RemoteWorkspaceRuntime(self.storage, self.permissions)
        self.storage.cleanup()
        self.storage.start_cleanup()

    async def close(self) -> None:
        await self.storage.close()
        await self.remote.close()


def get_tool_runtime(container=None) -> WorkspaceToolRuntime:
    from agent.bootstrap.container import require_active_container

    active = require_active_container(container)
    with active._lazy_lock:
        if active._tool_runtime is None:
            configured = active.config_service.get("tools.storage_root", None)
            base = Path(configured).expanduser() if configured else Path.home() / ".k41-agent" / "coding-v2"
            active._tool_runtime = WorkspaceToolRuntime(base / digest(active.database_url)[:32])
        return active._tool_runtime
