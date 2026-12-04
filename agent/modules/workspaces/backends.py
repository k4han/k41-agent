from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from agent.modules.workspaces.refs import WorkspaceRef


@dataclass(frozen=True, slots=True)
class CommandResult:
    output: str
    exit_code: int | None = None
    truncated: bool = False
    persistence: dict[str, Any] | None = None


class WorkspaceUnavailableError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        backend: str | None = None,
        locator: str | None = None,
    ) -> None:
        super().__init__(message)
        self.backend = backend
        self.locator = locator


class UnsupportedWorkspaceCapabilityError(RuntimeError):
    def __init__(
        self,
        *,
        backend: str,
        capability: str,
        locator: str | None = None,
    ) -> None:
        message = (
            f"Workspace backend '{backend}' does not support "
            f"the {capability} capability."
        )
        super().__init__(message)
        self.backend = backend
        self.capability = capability
        self.locator = locator


class WorkspaceFileIO(Protocol):
    ref: WorkspaceRef

    async def list_dir(self, path: str = "") -> str:
        ...

    async def read_text(self, file_path: str) -> str:
        ...

    async def read_bytes(self, file_path: str) -> bytes:
        raise UnsupportedWorkspaceCapabilityError(
            backend=getattr(getattr(self, "ref", None), "backend", "unknown"),
            capability="read_bytes",
        )

    def stream_bytes(self, file_path: str, *, chunk_size: int = 64 * 1024) -> AsyncIterator[bytes]:
        ...

    async def write_text(self, file_path: str, content: str, *, append: bool = False) -> str:
        ...

    async def write_bytes(self, file_path: str, content: bytes) -> str:
        ...

    async def glob(
        self,
        pattern: str,
        *,
        path: str = "",
        include_dirs: bool = False,
    ) -> str:
        ...

    async def grep(
        self,
        pattern: str,
        *,
        path: str = "",
        include: str | None = None,
        case_insensitive: bool = False,
        max_results: int = 100,
    ) -> str:
        ...


class WorkspaceCommandExecutor(Protocol):
    ref: WorkspaceRef

    async def execute(
        self,
        command: str,
        *,
        timeout: int = 30,
        max_output_chars: int | None = None,
    ) -> CommandResult:
        ...


class WorkspaceBrowser(Protocol):
    ref: WorkspaceRef

    async def tree(self, path: str | None = None) -> dict[str, Any]:
        ...

    async def tree_page(self, path: str, *, offset: int = 0, limit: int = 500) -> dict[str, Any]:
        ...

    async def file(self, path: str) -> dict[str, Any]:
        ...


class WorkspaceChangeInspector(Protocol):
    ref: WorkspaceRef

    async def changes(self) -> dict[str, Any]:
        ...

    async def diff(self, path: str, *, mode: str = "all") -> dict[str, Any]:
        ...


class WorkspaceEntryMutator(Protocol):
    ref: WorkspaceRef

    async def rename(self, *, path: str, new_name: str) -> dict[str, Any]:
        ...

    async def delete(self, *, path: str) -> dict[str, Any]:
        ...

    async def create_file(self, *, path: str, content: str = "") -> dict[str, Any]:
        ...

    async def create_directory(self, *, path: str) -> dict[str, Any]:
        ...


class WorkspaceRepositoryCloner(Protocol):
    ref: WorkspaceRef

    async def clone_repository(
        self,
        *,
        owner: str,
        repo: str,
        default_branch: str = "main",
        token: str | None = None,
        depth: int = 1,
    ) -> str:
        ...


class WorkspaceLifecycleManager(Protocol):
    ref: WorkspaceRef

    async def delete_workspace(self) -> str:
        ...


class DaytonaWorkspaceLifecycleManager(WorkspaceLifecycleManager, Protocol):
    async def stop_workspace(self, *, force: bool = False) -> str:
        ...

    async def archive_workspace(self) -> str:
        ...


# The desktop contract lives with the rest of the shared computer layer.
from agent.modules.workspaces.computer import COMPUTER_ACTIONS, ComputerError, WorkspaceComputer  # noqa: E402

__all__ = [
    "COMPUTER_ACTIONS",
    "CommandResult",
    "ComputerError",
    "WorkspaceComputer",
    "DaytonaWorkspaceLifecycleManager",
    "UnsupportedWorkspaceCapabilityError",
    "WorkspaceBrowser",
    "WorkspaceChangeInspector",
    "WorkspaceCommandExecutor",
    "WorkspaceEntryMutator",
    "WorkspaceFileIO",
    "WorkspaceLifecycleManager",
    "WorkspaceRepositoryCloner",
    "WorkspaceUnavailableError",
]
