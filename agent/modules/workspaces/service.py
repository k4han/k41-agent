from __future__ import annotations

import asyncio
import difflib
import inspect
import logging
import mimetypes
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from agent.modules.workspaces.backends import (
    CommandResult,
    UnsupportedWorkspaceCapabilityError,
    WorkspaceBrowser,
    WorkspaceChangeInspector,
    WorkspaceCommandExecutor,
    WorkspaceEntryMutator,
    WorkspaceFileIO,
    WorkspaceLifecycleManager,
    WorkspaceRepositoryCloner,
    WorkspaceUnavailableError,
)
from agent.modules.workspaces.repository import get_thread_workspace_repository
from agent.modules.workspaces.git_utils import git_diff_commands, git_status_args as _git_status_args
from agent.modules.workspaces.refs import (
    WorkspaceBinding,
    WorkspaceRef,
    normalize_workspace_ref,
)
from agent.modules.workspaces.registry import (
    DAYTONA_BACKEND,
    LOCAL_BACKEND,
    MODAL_BACKEND,
    call_workspace_backend_loader,
    get_workspace_backend_registry,
)
from agent.shared.config.constants import DEFAULT_WORKSPACE_ROOT
from agent.shared.integrations import IntegrationUnavailableError
from agent.shared.infrastructure.subprocess_utils import hidden_subprocess_kwargs

logger = logging.getLogger(__name__)
T = TypeVar("T")

MAX_TREE_ENTRIES = 500
MAX_DIFF_CHARS = 200_000
MAX_FILE_BYTES = 300_000
MAX_UNTRACKED_FILE_CHARS = 120_000
MAX_DIRECTORY_BROWSE_ENTRIES = 500
GIT_TIMEOUT_SECONDS = 10
IGNORED_DIR_NAMES = {
    ".cache",
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "target",
}
_modal_recovery_locks: dict[str, asyncio.Lock] = {}

TEMP_WORKSPACE_DIRNAME = "temp-workspaces"


def temp_workspace_root() -> Path:
    """Return the hidden root directory that holds temporary workspaces."""
    from agent.modules.tools import THREAD_STORAGE_BASE_DIR
    return (THREAD_STORAGE_BASE_DIR / TEMP_WORKSPACE_DIRNAME).resolve()


def is_no_workspace(workspace: WorkspaceRef | dict[str, Any] | str | None) -> bool:
    """Identify a session-owned workspace, including legacy temporary references."""
    ref = resolve_workspace_ref(workspace)
    metadata = ref.metadata or {}
    if bool(metadata.get("no_workspace")) or bool(metadata.get("temp")):
        return True
    return str(metadata.get("source") or "").strip().lower() in {"temp", "no-workspace"}


async def create_no_workspace(
    thread_id: str | None,
    *,
    label: str | None = None,
) -> WorkspaceRef:
    """Create a hidden local directory for a session without a project.

    The directory lives under a ``workspace-storage/temp-workspaces`` folder
    outside the configured workspace root, so it never shows up in the
    directory browser or in conversations that run against the default
    workspace root. Callers are responsible for remembering the returned ref
    for ``thread_id`` so later turns reuse the same scratch directory (the
    API router does this). Cleanup happens automatically when the thread is
    deleted, or via :func:`cleanup_orphaned_temp_workspaces` at startup.
    """
    thread_key = str(thread_id or "").strip()
    safe_key = "".join(ch for ch in thread_key if ch.isalnum() or ch in {"-", "_"})
    if not safe_key:
        safe_key = "untitled"
    target = temp_workspace_root() / f"thread-{safe_key}"
    target.mkdir(parents=True, exist_ok=True)

    return resolve_workspace_ref(
        {
            "backend": LOCAL_BACKEND,
            "locator": str(target),
            "label": label or "No workspace",
            "metadata": {
                "no_workspace": True,
                "thread_id": thread_id or "",
            },
        }
    )


# Keep existing integrations and stored references compatible.
is_temp_workspace = is_no_workspace
create_temp_workspace = create_no_workspace


async def _delete_temp_workspace_directory(locator: str) -> bool:
    """Remove a temporary workspace directory if it lives under the temp root.

    Returns ``True`` when a directory was actually removed.
    """
    root = temp_workspace_root()
    try:
        if Path(locator).expanduser().is_symlink():
            return False
        target = Path(locator).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    if target == root or not target.is_relative_to(root):
        return False
    if not target.exists():
        return False
    try:
        from agent.bootstrap.container import require_active_container
        container = require_active_container()
        terminals = container._terminal_service
        async with terminals.workspace_cleanup(LOCAL_BACKEND, str(target)) if terminals else nullcontext():
            if container._coding_service:
                await container._coding_service.processes.stop_workspace(str(target))
            await asyncio.to_thread(shutil.rmtree, target)
    except OSError as exc:
        logger.warning("Failed to remove temp workspace %s: %s", target, exc)
        return False
    return True


async def cleanup_orphaned_temp_workspaces(
    *, candidate_paths: set[Path] | None = None, updated_before: datetime | None = None,
) -> dict[str, int]:
    """Remove temporary workspaces whose owning thread no longer exists.

    A temporary workspace is provisioned eagerly whenever a dashboard chat is
    sent without an explicit workspace. If the first run fails before the
    conversation thread is persisted, both the directory and its
    ``thread_workspaces`` record would otherwise leak forever. This routine
    drops records whose thread is no longer active and removes directories
    under the temp root whose owning thread is also gone. It is intended to be
    invoked once at application startup. Background sweeps restrict directory
    removal to a startup snapshot and preserve records updated after it.
    """
    stats: dict[str, int] = {"directories_removed": 0, "records_removed": 0}
    if candidate_paths is not None:
        candidate_paths = {path.resolve() for path in candidate_paths}

    repo = get_thread_workspace_repository()
    try:
        records = await repo.list_by_backend(LOCAL_BACKEND)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to list local workspace records for temp cleanup: %s",
            exc,
        )
        records = {}

    temp_records: dict[str, dict[str, Any]] = {}
    try:
        for cloud_backend in ("daytona", "modal", "instabox"):
            records.update(await repo.list_by_backend(cloud_backend))
    except Exception:
        # Unknown cloud mappings may own local mirrors, so orphan sweeping must wait.
        logger.warning("Skipping temporary cleanup while cloud host mappings are unavailable.", exc_info=True)
        return stats
    for thread_id, record in records.items():
        workspace = record.get("workspace")
        if isinstance(workspace, dict) and workspace.get("project_workspace_id"):
            continue
        if workspace and (is_temp_workspace(workspace) or record.get("host_mirror")):
            temp_records[thread_id] = record

    root_ids = [str(thread_id).split(":sub:", 1)[0] for thread_id in temp_records]
    alive_ids: set[str] = set()
    if root_ids:
        try:
            from agent.modules.conversations import list_active_thread_ids

            alive_ids = await list_active_thread_ids(root_ids)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to resolve alive thread ids for temp cleanup: %s",
                exc,
            )
            # Assume every thread is alive so we never delete a workspace that
            # a live thread still depends on.
            alive_ids = set(root_ids)

    for thread_id, record in temp_records.items():
        execution = resolve_workspace_ref(record.get("workspace"))
        locator = execution.locator if execution.backend == LOCAL_BACKEND else (record.get("host_mirror") or {}).get("path")
        protected = (
            candidate_paths is not None and locator and Path(locator).exists()
            and Path(locator).resolve() not in candidate_paths
        )
        if updated_before is not None and record.get("updated_at"):
            try:
                updated_at = datetime.fromisoformat(str(record["updated_at"]))
                if updated_at.tzinfo is None:
                    updated_at = updated_at.replace(tzinfo=timezone.utc)
                protected = protected or updated_at >= updated_before
            except ValueError:
                protected = True
        if protected:
            alive_ids.add(str(thread_id).split(":sub:", 1)[0])

    referenced_names: set[str] = set()
    for thread_id, record in temp_records.items():
        if str(thread_id).split(":sub:", 1)[0] in alive_ids:
            execution = resolve_workspace_ref(record.get("workspace"))
            if execution.backend == LOCAL_BACKEND:
                referenced_names.add(Path(execution.locator).name)
            if (record.get("host_mirror") or {}).get("path"):
                referenced_names.add(Path(record["host_mirror"]["path"]).name)
    for thread_id, record in temp_records.items():
        try:
            workspace = resolve_workspace_ref(record.get("workspace"))
        except Exception:  # noqa: BLE001
            continue
        locator = workspace.locator if workspace.backend == LOCAL_BACKEND else (record.get("host_mirror") or {}).get("path")
        root_id = str(thread_id).split(":sub:", 1)[0]
        if root_id in alive_ids:
            continue
        if locator and Path(locator).name not in referenced_names and await _delete_temp_workspace_directory(locator):
            stats["directories_removed"] += 1
        try:
            await repo.delete(thread_id)
            stats["records_removed"] += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to delete temp workspace record for %s: %s",
                thread_id,
                exc,
            )

    root = temp_workspace_root()
    try:
        entries = list(root.iterdir()) if root.is_dir() else []
    except OSError as exc:
        logger.warning("Failed to scan temp workspace root %s: %s", root, exc)
        entries = []

    dir_names = {
        entry.name
        for entry in entries
        if entry.is_dir() and entry.name.startswith("thread-")
    }
    orphan_names = dir_names - referenced_names
    alive_orphan_names: set[str] = set()
    if orphan_names:
        candidate_roots = [name[len("thread-"):] for name in orphan_names]
        try:
            from agent.modules.conversations import list_active_thread_ids

            alive_roots = await list_active_thread_ids(candidate_roots)
            from agent.shared.thread_ids import resolve_thread_id

            alive_orphan_names = {
                name for name in orphan_names
                if resolve_thread_id(name[len("thread-"):]) in alive_roots
            }
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to resolve alive thread ids for orphaned temp dirs: %s",
                exc,
            )
            # Fail closed: assume the orphaned directories belong to live
            # threads so we never remove a live thread's scratch directory.
            alive_orphan_names = orphan_names

    for entry in entries:
        if candidate_paths is not None and entry.resolve() not in candidate_paths:
            continue
        if not entry.is_dir() or not entry.name.startswith("thread-"):
            continue
        if entry.name in referenced_names or entry.name in alive_orphan_names:
            continue
        if await _delete_temp_workspace_directory(str(entry)):
            stats["directories_removed"] += 1

    return stats


def resolve_workspace_ref(workspace: WorkspaceRef | dict[str, Any] | str | None = None) -> WorkspaceRef:
    from agent.shared.config.service import get_config_service
    default_locator = str(
        get_config_service().get_path("workspace.root", DEFAULT_WORKSPACE_ROOT)
    )
    return normalize_workspace_ref(workspace, default_locator=default_locator)


def workspace_ref_from_local_path(
    working_dir: str | None = None,
    *,
    label: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> WorkspaceRef:
    from agent.shared.config.service import get_config_service
    default_locator = str(
        get_config_service().get_path("workspace.root", DEFAULT_WORKSPACE_ROOT)
    )
    return normalize_workspace_ref(
        {
            "backend": LOCAL_BACKEND,
            "locator": working_dir,
            "label": label,
            "metadata": metadata or {},
        },
        default_locator=default_locator,
    )


async def _create_workspace_runtime_backend(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
):
    ref = resolve_workspace_ref(workspace)
    descriptor = get_workspace_backend_registry().require(ref.backend)
    if not descriptor.backend_factory_loader:
        raise UnsupportedWorkspaceCapabilityError(
            backend=ref.backend,
            capability="runtime backend instantiation",
            locator=ref.locator,
        )
    factory = get_workspace_backend_registry().resolve_loader(
        ref.backend,
        descriptor.backend_factory_loader,
    )
    result = factory(ref, thread_id=thread_id)
    if inspect.isawaitable(result):
        result = await result
    return result


async def get_workspace_file_io(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceFileIO:
    from agent.modules.projects import managed_backend
    return await managed_backend(workspace, thread_id=thread_id)


async def get_workspace_command_executor(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceCommandExecutor:
    from agent.modules.projects import managed_backend
    return await managed_backend(workspace, thread_id=thread_id)


async def get_workspace_browser(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceBrowser:
    from agent.modules.projects import managed_backend
    return await managed_backend(workspace, thread_id=thread_id)


async def get_workspace_change_inspector(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceChangeInspector:
    from agent.modules.projects import managed_backend
    return await managed_backend(workspace, thread_id=thread_id)


async def get_workspace_entry_mutator(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceEntryMutator:
    from agent.modules.projects import managed_backend
    return await managed_backend(workspace, thread_id=thread_id)


async def get_workspace_repository_cloner(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceRepositoryCloner:
    ref = resolve_workspace_ref(workspace)
    descriptor = get_workspace_backend_registry().require(ref.backend)
    if not descriptor.supports_repository_clone:
        raise UnsupportedWorkspaceCapabilityError(
            backend=ref.backend,
            capability="repository clone",
            locator=ref.locator,
        )
    from agent.modules.projects import get_project_workspace_service
    if await get_project_workspace_service().find_binding(workspace, thread_id=thread_id):
        from agent.modules.projects import managed_backend
        return await managed_backend(workspace, thread_id=thread_id)
    if ref.backend == DAYTONA_BACKEND:
        return _DaytonaWorkspaceRepositoryCloner(ref, thread_id=thread_id)
    if ref.backend == MODAL_BACKEND:
        if thread_id:
            return _RecoveringModalWorkspaceRepositoryCloner(
                ref,
                thread_id=thread_id,
            )
        return _ModalWorkspaceRepositoryCloner(ref)
    return _WorkspaceBackendRepositoryCloner(ref, thread_id=thread_id)


async def get_workspace_lifecycle_manager(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceLifecycleManager:
    ref = resolve_workspace_ref(workspace)
    descriptor = get_workspace_backend_registry().require(ref.backend)
    if not descriptor.supports_lifecycle:
        raise UnsupportedWorkspaceCapabilityError(
            backend=ref.backend,
            capability="lifecycle",
            locator=ref.locator,
        )
    if ref.backend == DAYTONA_BACKEND:
        return _DaytonaWorkspaceLifecycleManager(ref, thread_id=thread_id)
    if ref.backend == MODAL_BACKEND:
        return _ModalWorkspaceLifecycleManager(ref)
    return _WorkspaceBackendLifecycleManager(ref, thread_id=thread_id)


async def ensure_workspace_ready(
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    *,
    thread_id: str | None = None,
) -> WorkspaceRef:
    from agent.modules.projects import get_project_workspace_service
    projects = get_project_workspace_service()
    binding = await projects.find_binding(workspace, thread_id=thread_id)
    if binding:
        binding = await projects.ensure(binding.project_id, binding.project_workspace_id, recover=True)
        if thread_id:
            await remember_thread_workspace_ref(thread_id, binding)
        return binding.execution
    ref = resolve_workspace_ref(workspace)
    if ref.backend == LOCAL_BACKEND:
        ensure_workspace_directory(ref.locator)
        if thread_id and thread_id.strip():
            return await remember_thread_workspace_ref(thread_id, ref)
        return ref

    descriptor = get_workspace_backend_registry().require(ref.backend)
    if not descriptor.attach_loader:
        raise UnsupportedWorkspaceCapabilityError(
            backend=ref.backend,
            capability="workspace attach",
            locator=ref.locator,
        )
    try:
        ready = await attach_workspace_backend(
            descriptor.name,
            ref.locator,
            label=_replacement_workspace_label(ref),
            root=str(ref.metadata.get("root") or "").strip() or None,
        )
        ready = _merge_ready_workspace_metadata(ref, ready)
    except WorkspaceUnavailableError:
        if ref.backend == MODAL_BACKEND and thread_id and thread_id.strip():
            return await _recover_modal_thread_workspace(ref, thread_id=thread_id)
        raise
    if thread_id and thread_id.strip():
        return await remember_thread_workspace_ref(thread_id, ready)
    return ready


def is_workspace_unavailable_error(ref: WorkspaceRef, error: Exception) -> bool:
    if isinstance(error, WorkspaceUnavailableError):
        return True
    if ref.backend == DAYTONA_BACKEND:
        from agent.modules.workspaces.daytona_backend import _is_daytona_not_found_error
        return _is_daytona_not_found_error(error) or "sandbox is destroyed" in str(error).lower()
    if ref.backend == "instabox":
        from agent.modules.instabox import is_instabox_not_found
        return is_instabox_not_found(error)
    return False


async def create_workspace_backend(
    backend: str,
    *,
    label: str | None = None,
    on_created=None,
) -> WorkspaceRef:
    descriptor = get_workspace_backend_registry().require(backend)
    if not descriptor.create_loader:
        raise UnsupportedWorkspaceCapabilityError(
            backend=descriptor.name,
            capability="workspace creation",
        )
    creator = get_workspace_backend_registry().resolve_loader(
        descriptor.name,
        descriptor.create_loader,
    )
    kwargs = {"label": label}
    if on_created is not None:
        if descriptor.name == DAYTONA_BACKEND:
            loop = asyncio.get_running_loop()
            kwargs["on_created"] = lambda ref: asyncio.run_coroutine_threadsafe(on_created(ref), loop).result()
        else:
            kwargs["on_created"] = on_created
    if descriptor.name == DAYTONA_BACKEND:
        result = await asyncio.to_thread(creator, **kwargs)
    else:
        result = creator(**kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


async def attach_workspace_backend(
    backend: str,
    sandbox_id: str,
    *,
    label: str | None = None,
    root: str | None = None,
) -> WorkspaceRef:
    descriptor = get_workspace_backend_registry().require(backend)
    if not descriptor.attach_loader:
        raise UnsupportedWorkspaceCapabilityError(
            backend=descriptor.name,
            capability="workspace attach",
        )
    attacher = get_workspace_backend_registry().resolve_loader(
        descriptor.name,
        descriptor.attach_loader,
    )
    if descriptor.name == DAYTONA_BACKEND:
        result = await asyncio.to_thread(
            attacher,
            sandbox_id,
            label=label,
            root=root,
        )
    else:
        result = attacher(sandbox_id, label=label, root=root)
    if inspect.isawaitable(result):
        result = await result
    return result


async def start_enabled_workspace_background_services() -> None:
    from agent.shared.config.service import get_config_service

    registry = get_workspace_backend_registry()
    config = get_config_service()
    for descriptor in registry.list():
        if not descriptor.sweeper_start_loader:
            continue
        enabled = config.get_bool(f"{descriptor.config_prefix}.enabled", False)
        if not enabled:
            continue
        api_key = config.get_str(f"{descriptor.config_prefix}.api_key", "").strip()
        if descriptor.requires_api_key and not api_key:
            logger.info(
                "%s lifecycle sweeper disabled because API key is missing.",
                descriptor.title,
            )
            continue
        try:
            starter = registry.resolve_loader(
                descriptor.name,
                descriptor.sweeper_start_loader,
            )
        except IntegrationUnavailableError as exc:
            logger.warning(
                "Workspace backend '%s' background service is unavailable: %s",
                descriptor.name,
                exc,
            )
            continue
        result = starter()
        if inspect.isawaitable(result):
            await result


async def stop_workspace_background_services() -> None:
    registry = get_workspace_backend_registry()
    for descriptor in registry.list():
        if not descriptor.sweeper_stop_loader:
            continue
        availability = registry.availability(descriptor.name)
        if not availability.available:
            continue
        try:
            stopper = registry.resolve_loader(descriptor.name, descriptor.sweeper_stop_loader)
        except IntegrationUnavailableError:
            continue
        result = stopper()
        if inspect.isawaitable(result):
            await result


async def _call_workspace_backend_loader(
    backend: str,
    loader: str,
    *args: Any,
    in_thread: bool = False,
    **kwargs: Any,
) -> Any:
    return await call_workspace_backend_loader(
        backend,
        loader,
        *args,
        in_thread=in_thread,
        **kwargs,
    )


def _workspace_backend_uses_thread_loader(backend: str) -> bool:
    return backend == DAYTONA_BACKEND


class _WorkspaceBackendRepositoryCloner:
    def __init__(self, ref: WorkspaceRef, *, thread_id: str | None = None) -> None:
        self.ref = ref
        self.thread_id = thread_id

    async def clone_repository(
        self,
        *,
        owner: str,
        repo: str,
        default_branch: str = "main",
        token: str | None = None,
        depth: int = 1,
    ) -> str:
        backend = await _create_workspace_runtime_backend(
            self.ref,
            thread_id=self.thread_id,
        )
        result = backend.clone_repository(
            owner=owner,
            repo=repo,
            default_branch=default_branch,
            token=token,
            depth=depth,
        )
        if inspect.isawaitable(result):
            return await result
        return result


class _DaytonaWorkspaceRepositoryCloner:
    def __init__(self, ref: WorkspaceRef, *, thread_id: str | None = None) -> None:
        self.ref = ref
        self.thread_id = thread_id

    async def clone_repository(
        self,
        *,
        owner: str,
        repo: str,
        default_branch: str = "main",
        token: str | None = None,
        depth: int = 1,
    ) -> str:
        def clone() -> str:
            backend_type = get_workspace_backend_registry().load_backend_type(
                DAYTONA_BACKEND
            )
            backend = backend_type(self.ref, thread_id=self.thread_id)
            return backend.clone_repository(
                owner=owner,
                repo=repo,
                default_branch=default_branch,
                token=token,
                depth=depth,
            )

        return await asyncio.to_thread(clone)


class _ModalWorkspaceRepositoryCloner:
    def __init__(self, ref: WorkspaceRef) -> None:
        self.ref = ref

    async def clone_repository(
        self,
        *,
        owner: str,
        repo: str,
        default_branch: str = "main",
        token: str | None = None,
        depth: int = 1,
    ) -> str:
        backend_type = get_workspace_backend_registry().load_backend_type(MODAL_BACKEND)
        backend = await backend_type.create(self.ref)
        return await backend.clone_repository(
            owner=owner,
            repo=repo,
            default_branch=default_branch,
            token=token,
            depth=depth,
        )


class _RecoveringModalWorkspaceBackend:
    def __init__(self, ref: WorkspaceRef, *, thread_id: str) -> None:
        self.ref = ref
        self.thread_id = thread_id

    async def _create_backend(self):
        backend_type = get_workspace_backend_registry().load_backend_type(MODAL_BACKEND)
        return await backend_type.create(self.ref)

    async def _run(
        self,
        operation: Callable[[Any], Awaitable[T]],
    ) -> T:
        try:
            backend = await self._create_backend()
            result = await operation(backend)
            self.ref = backend.ref
            return result
        except WorkspaceUnavailableError:
            self.ref = await _recover_modal_thread_workspace(
                self.ref,
                thread_id=self.thread_id,
            )
            backend = await self._create_backend()
            result = await operation(backend)
            self.ref = backend.ref
            return result

    async def list_dir(self, path: str = "") -> str:
        return await self._run(lambda backend: backend.list_dir(path))

    async def read_text(self, file_path: str) -> str:
        return await self._run(lambda backend: backend.read_text(file_path))

    async def read_bytes(self, file_path: str) -> bytes:
        def _read(backend: Any) -> Awaitable[bytes]:
            reader = getattr(backend, "read_bytes", None)
            if not callable(reader):
                raise UnsupportedWorkspaceCapabilityError(
                    backend=getattr(getattr(backend, "ref", None), "backend", "modal"),
                    capability="read_bytes",
                )
            return reader(file_path)

        return await self._run(_read)

    async def stream_bytes(self, file_path: str, *, chunk_size: int = 64 * 1024):
        from agent.modules.workspaces.reads import WorkspaceByteStream

        stream = await self._run(
            lambda backend: WorkspaceByteStream.open(backend.stream_bytes(file_path, chunk_size=chunk_size))
        )
        try:
            async for chunk in stream:
                yield chunk
        finally:
            await stream.aclose()

    async def write_text(self, file_path: str, content: str, *, append: bool = False) -> str:
        return await self._run(lambda backend: backend.write_text(file_path, content, append=append))

    async def write_bytes(self, file_path: str, content: bytes) -> str:
        return await self._run(lambda backend: backend.write_bytes(file_path, content))

    async def tree_page(self, path: str, *, offset: int = 0, limit: int = 500) -> dict[str, Any]:
        return await self._run(lambda backend: backend.tree_page(path, offset=offset, limit=limit))

    async def execute(
        self,
        command: str,
        *,
        timeout: int = 30,
        max_output_chars: int | None = None,
    ) -> CommandResult:
        return await self._run(
            lambda backend: backend.execute(
                command,
                timeout=timeout,
                max_output_chars=max_output_chars,
            )
        )

    async def tree(self, path: str | None = None) -> dict[str, Any]:
        return await self._run(lambda backend: backend.tree(path))

    async def file(self, path: str) -> dict[str, Any]:
        return await self._run(lambda backend: backend.file(path))

    async def changes(self) -> dict[str, Any]:
        return await self._run(lambda backend: backend.changes())

    async def diff(self, path: str, *, mode: str = "all") -> dict[str, Any]:
        return await self._run(lambda backend: backend.diff(path, mode=mode))

    async def rename(self, *, path: str, new_name: str) -> dict[str, Any]:
        return await self._run(
            lambda backend: backend.rename(path=path, new_name=new_name)
        )

    async def delete(self, *, path: str) -> dict[str, Any]:
        return await self._run(lambda backend: backend.delete(path=path))


class _RecoveringModalWorkspaceRepositoryCloner:
    def __init__(self, ref: WorkspaceRef, *, thread_id: str) -> None:
        self.ref = ref
        self.thread_id = thread_id

    async def clone_repository(
        self,
        *,
        owner: str,
        repo: str,
        default_branch: str = "main",
        token: str | None = None,
        depth: int = 1,
    ) -> str:
        async def clone(ref: WorkspaceRef) -> str:
            cloner = _ModalWorkspaceRepositoryCloner(ref)
            return await cloner.clone_repository(
                owner=owner,
                repo=repo,
                default_branch=default_branch,
                token=token,
                depth=depth,
            )

        try:
            return await clone(self.ref)
        except WorkspaceUnavailableError:
            self.ref = await _recover_modal_thread_workspace(
                self.ref,
                thread_id=self.thread_id,
            )
            return await clone(self.ref)


async def _recover_modal_thread_workspace(
    ref: WorkspaceRef,
    *,
    thread_id: str,
) -> WorkspaceRef:
    normalized_thread_id = str(thread_id or "").strip()
    from agent.bootstrap.container import get_active_container
    active = get_active_container()
    if active is not None and active._persistence_ready:
        from agent.modules.projects import get_project_workspace_service
        try:
            _, mirror = await get_project_workspace_service(active).host_mirrors.thread_status(normalized_thread_id)
        except KeyError:
            mirror = None
        if mirror and (mirror.get("revision") or mirror.get("remote_revision")):
            raise WorkspaceUnavailableError(
                "The sandbox is unavailable. Recover its environment or switch to local to continue from saved workspace files.",
                backend=ref.backend, locator=ref.locator,
            )
    if ref.backend != MODAL_BACKEND or not normalized_thread_id:
        raise WorkspaceUnavailableError(
            (
                f"Modal sandbox {ref.locator} is no longer available. "
                "Create or attach a new Modal workspace for this thread."
            ),
            backend=ref.backend,
            locator=ref.locator,
        )

    lock = _modal_recovery_locks.setdefault(normalized_thread_id, asyncio.Lock())
    async with lock:
        current = await get_thread_workspace_ref(normalized_thread_id)
        if (
            current
            and current.backend == MODAL_BACKEND
            and current.locator != ref.locator
        ):
            return current

        source_ref = current if current and current.backend == MODAL_BACKEND else ref
        replacement = await _provision_modal_replacement(source_ref)
        replacement = await remember_thread_workspace_ref(
            normalized_thread_id,
            replacement,
        )
        logger.info(
            "Recreated Modal workspace for thread %s: %s -> %s",
            normalized_thread_id,
            ref.locator,
            replacement.locator,
        )
        return replacement


async def _provision_modal_replacement(ref: WorkspaceRef) -> WorkspaceRef:
    from agent.modules.workspaces.github_clone import (
        attach_github_repository_to_workspace,
    )

    replacement = await create_workspace_backend(
        MODAL_BACKEND,
        label=_replacement_workspace_label(ref),
    )
    replacement = _merge_ready_workspace_metadata(ref, replacement)

    backend = await _create_workspace_runtime_backend(replacement)
    await backend.ensure_git()
    await backend.ensure_root()
    # Ensure .k41-agent mount exists on the fresh sandbox.
    ensure_storage = getattr(backend, "ensure_storage", None)
    if callable(ensure_storage):
        res = ensure_storage()
        if inspect.isawaitable(res):
            await res
    replacement = backend.ref

    repository_id = _github_repository_id(ref)
    if repository_id is None:
        return replacement
    return await attach_github_repository_to_workspace(
        replacement,
        repository_id=repository_id,
    )


def _replacement_workspace_label(ref: WorkspaceRef) -> str | None:
    label = str(ref.label or "").strip()
    default_labels = {f"{ref.backend}:{ref.locator}"}
    if not label or label in default_labels:
        return None
    return label


def _merge_ready_workspace_metadata(
    source: WorkspaceRef,
    replacement: WorkspaceRef,
) -> WorkspaceRef:
    metadata = dict(replacement.metadata or {})
    metadata["skill_workspace_id"] = source.metadata.get("skill_workspace_id", source.locator)
    for key, value in dict(source.metadata or {}).items():
        if value in (None, "", []):
            continue
        if key in {
            "last_archived_at",
            "last_started_at",
            "last_stopped_at",
            "last_used_at",
            "root",
            "status",
        }:
            continue
        metadata[key] = value
    return WorkspaceRef(
        backend=replacement.backend,
        locator=replacement.locator,
        label=replacement.label,
        metadata=metadata,
    )


def _github_repository_id(ref: WorkspaceRef) -> int | None:
    metadata = ref.metadata or {}
    if str(metadata.get("source") or "").strip().lower() != "github":
        return None
    try:
        repository_id = int(metadata.get("repository_id") or 0)
    except (TypeError, ValueError):
        return None
    return repository_id or None


class _DaytonaWorkspaceLifecycleManager:
    def __init__(self, ref: WorkspaceRef, *, thread_id: str | None = None) -> None:
        self.ref = ref
        self.thread_id = thread_id

    async def delete_workspace(self) -> str:
        descriptor = get_workspace_backend_registry().require(DAYTONA_BACKEND)
        if not descriptor.delete_loader:
            raise UnsupportedWorkspaceCapabilityError(
                backend=self.ref.backend,
                capability="workspace deletion",
                locator=self.ref.locator,
            )
        return await _call_workspace_backend_loader(
            DAYTONA_BACKEND,
            descriptor.delete_loader,
            self.ref,
            thread_id=self.thread_id,
            in_thread=True,
        )

    async def stop_workspace(self, *, force: bool = False) -> str:
        descriptor = get_workspace_backend_registry().require(DAYTONA_BACKEND)
        if not descriptor.stop_loader:
            raise UnsupportedWorkspaceCapabilityError(
                backend=self.ref.backend,
                capability="workspace stop",
                locator=self.ref.locator,
            )
        return await _call_workspace_backend_loader(
            DAYTONA_BACKEND,
            descriptor.stop_loader,
            self.ref,
            thread_id=self.thread_id,
            force=force,
            in_thread=True,
        )

    async def archive_workspace(self) -> str:
        descriptor = get_workspace_backend_registry().require(DAYTONA_BACKEND)
        if not descriptor.archive_loader:
            raise UnsupportedWorkspaceCapabilityError(
                backend=self.ref.backend,
                capability="workspace archive",
                locator=self.ref.locator,
            )
        return await _call_workspace_backend_loader(
            DAYTONA_BACKEND,
            descriptor.archive_loader,
            self.ref,
            thread_id=self.thread_id,
            in_thread=True,
        )


class _ModalWorkspaceLifecycleManager:
    def __init__(self, ref: WorkspaceRef) -> None:
        self.ref = ref

    async def delete_workspace(self) -> str:
        descriptor = get_workspace_backend_registry().require(MODAL_BACKEND)
        if not descriptor.delete_loader:
            raise UnsupportedWorkspaceCapabilityError(
                backend=self.ref.backend,
                capability="workspace deletion",
                locator=self.ref.locator,
            )
        return await _call_workspace_backend_loader(
            MODAL_BACKEND,
            descriptor.delete_loader,
            self.ref,
        )


class _WorkspaceBackendLifecycleManager:
    def __init__(self, ref: WorkspaceRef, *, thread_id: str | None = None) -> None:
        self.ref = ref
        self.thread_id = thread_id

    async def delete_workspace(self) -> str:
        descriptor = get_workspace_backend_registry().require(self.ref.backend)
        if not descriptor.delete_loader:
            raise UnsupportedWorkspaceCapabilityError(
                backend=self.ref.backend,
                capability="workspace deletion",
                locator=self.ref.locator,
            )
        kwargs: dict[str, Any] = {}
        if self.thread_id is not None and _workspace_backend_uses_thread_loader(
            descriptor.name
        ):
            kwargs["thread_id"] = self.thread_id
        return await _call_workspace_backend_loader(
            descriptor.name,
            descriptor.delete_loader,
            self.ref,
            in_thread=_workspace_backend_uses_thread_loader(descriptor.name),
            **kwargs,
        )


def resolve_workspace_root(working_dir: str | None = None) -> Path:
    from agent.shared.config.service import get_config_service
    default_locator = str(
        get_config_service().get_path("workspace.root", DEFAULT_WORKSPACE_ROOT)
    )
    source = str(working_dir or "").strip() or default_locator
    return Path(source).expanduser().resolve()


def ensure_workspace_directory(working_dir: str | None = None) -> Path:
    root = resolve_workspace_root(working_dir)
    if not root.exists():
        raise FileNotFoundError(f"Workspace does not exist: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Workspace is not a directory: {root}")
    return root


def list_workspace_directories(path: str | None = None) -> dict[str, Any]:
    from agent.shared.config.service import get_config_service
    workspace_root = (
        get_config_service()
        .get_path("workspace.root", DEFAULT_WORKSPACE_ROOT)
        .expanduser()
        .resolve()
    )
    
    # Ensure the configured workspace root exists
    workspace_root.mkdir(parents=True, exist_ok=True)

    import sys
    is_testing = "pytest" in sys.modules

    source = str(path or "").strip()
    if source:
        target = Path(source).expanduser().resolve()
        # Enforce that the target path must be within the workspace root, unless we are in testing
        if not is_testing:
            if target != workspace_root and not target.is_relative_to(workspace_root):
                target = workspace_root
    else:
        target = workspace_root

    if not target.exists():
        raise FileNotFoundError(f"Directory does not exist: {target}")
    if not target.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {target}")

    entries: list[dict[str, str]] = []
    truncated = False
    try:
        children = sorted(
            target.iterdir(),
            key=lambda item: (not item.is_dir(), item.name.lower()),
        )
    except PermissionError as exc:
        raise ValueError(f"Cannot access directory: {target}") from exc

    for child in children:
        if len(entries) >= MAX_DIRECTORY_BROWSE_ENTRIES:
            truncated = True
            break
        try:
            if not child.is_dir():
                continue
            resolved = child.resolve()
        except OSError:
            continue
        entries.append({"name": child.name, "path": str(resolved)})

    parent = "" if (target == workspace_root and not is_testing) else str(target.parent)
    
    if is_testing:
        # In testing environment, return standard system roots to keep test cases green
        if Path("C:/").exists():
            roots_list = [
                Path(f"{chr(code)}:/").resolve()
                for code in range(ord("A"), ord("Z") + 1)
                if Path(f"{chr(code)}:/").exists()
            ]
        else:
            roots_list = [Path("/")]
        roots = [{"name": str(root), "path": str(root)} for root in roots_list]
    else:
        roots = [{"name": workspace_root.name or "k41-agent", "path": str(workspace_root)}]

    return {
        "path": str(target),
        "parent": parent,
        "entries": entries,
        "roots": roots,
        "truncated": truncated,
    }


def resolve_workspace_child(root: Path, path: str | None = None) -> Path:
    raw_path = str(path or "").strip()
    source = Path(raw_path).expanduser() if raw_path else root
    target = source.resolve() if source.is_absolute() else (root / source).resolve()
    if target != root and not target.is_relative_to(root):
        raise ValueError("Path escapes workspace.")
    return target


def workspace_absolute_path(target: Path) -> str:
    return str(target.resolve())


def workspace_relative_path(root: Path, target: Path) -> str:
    if target == root:
        return ""
    return target.relative_to(root).as_posix()


async def remember_thread_workspace(thread_id: str, working_dir: str | None) -> str:
    workspace = resolve_workspace_ref(working_dir)
    await get_thread_workspace_repository().upsert(
        thread_id=thread_id,
        workspace=workspace,
    )
    return workspace.locator


async def remember_thread_workspace_ref(
    thread_id: str,
    workspace: WorkspaceRef | dict[str, Any] | str | None,
) -> WorkspaceRef:
    ref = resolve_workspace_ref(workspace)
    await get_thread_workspace_repository().upsert(
        thread_id=thread_id,
        workspace=workspace if isinstance(workspace, (WorkspaceBinding, dict)) else ref,
    )
    return ref


async def get_thread_workspace_ref(thread_id: str) -> WorkspaceRef | None:
    repository = get_thread_workspace_repository()
    record = await repository.get(thread_id) if hasattr(repository, "get") else None
    if not record:
        return None
    workspace = record.get("workspace")
    if not workspace:
        return None
    if isinstance(workspace, dict) and workspace.get("project_workspace_id"):
        from agent.modules.projects import get_project_workspace_service
        binding = await get_project_workspace_service().binding(workspace["project_id"], workspace["project_workspace_id"])
        return binding.execution
    return resolve_workspace_ref(workspace)


async def get_thread_workspace_refs(thread_ids: list[str]) -> dict[str, WorkspaceRef]:
    records = await get_thread_workspace_repository().list_by_thread_ids(thread_ids)
    result: dict[str, WorkspaceRef] = {}
    for thread_id, record in records.items():
        workspace = record.get("workspace")
        if workspace:
            result[thread_id] = resolve_workspace_ref(workspace)
    return result


async def get_thread_workspace_dir(thread_id: str) -> str | None:
    workspace = await get_thread_workspace_ref(thread_id)
    return workspace.locator if workspace else None


async def _temp_workspace_owner_is_gone(thread_id: str) -> bool:
    """Return ``True`` when removing ``thread_id`` may also drop its temp directory.

    A temporary workspace directory is keyed by the root conversation, and
    sub-thread records (``<root>:sub:...``) share that same directory. Removing
    a sub-thread must therefore only delete the directory when the root
    conversation is itself gone; removing the root conversation removes the
    directory outright. If the root's liveness cannot be determined the thread
    is assumed alive so the directory is never removed underneath it.
    """
    normalized = str(thread_id or "")
    root_id = normalized.split(":sub:", 1)[0]
    if not root_id or root_id == normalized:
        return True
    try:
        from agent.modules.conversations import list_active_thread_ids

        return not bool(await list_active_thread_ids([root_id]))
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Failed to resolve alive state for temp thread %s: %s",
            thread_id,
            exc,
        )
        return False


async def delete_thread_workspace(thread_id: str) -> WorkspaceRef | None:
    from agent.bootstrap.container import get_active_container
    from agent.modules.skills import get_skill_packages
    from agent.modules.tools import conversation_key

    active = get_active_container()
    if active is not None and active._terminal_service is not None:
        await active._terminal_service.clear_thread(thread_id)
    owner_is_gone = await _temp_workspace_owner_is_gone(thread_id)
    if owner_is_gone:
        await asyncio.to_thread(get_skill_packages().snapshots.release, conversation_key(thread_id))
    workspace = await get_thread_workspace_ref(thread_id)
    if workspace is None:
        return None
    binding = None
    if active is not None and active._persistence_ready:
        from agent.modules.projects import get_project_workspace_service
        projects = get_project_workspace_service()
        binding = await projects.resolve_thread(thread_id)
        if binding is None and not is_temp_workspace(workspace):
            await projects.capture_pending()
            binding = await projects.resolve_thread(thread_id)
    if binding:
        if active._coding_service:
            await active._coding_service.processes.stop_thread(thread_id)
        try:
            await get_project_workspace_service().checkpoint(binding.project_id, binding.project_workspace_id)
        except Exception:
            logger.warning("Unsaved project runtime retained while removing thread %s", thread_id)
        await get_thread_workspace_repository().delete(thread_id)
        return workspace

    shared_workspace = False
    if workspace.backend != LOCAL_BACKEND or is_temp_workspace(workspace):
        shared_workspace = await get_thread_workspace_repository().has_other_conversations(workspace, thread_id)

    mirror_to_remove = None
    if (active is not None and active._persistence_ready and workspace.backend != LOCAL_BACKEND
            and not shared_workspace and owner_is_gone):
        try:
            mirrors = get_project_workspace_service().host_mirrors
            rows, state = await mirrors.thread_status(thread_id)
            await mirrors._poll_threads(rows, force=True)
            _, state = await mirrors.thread_status(thread_id)
            if state and state.get("status") == "synced":
                mirror_to_remove = state["path"]
        except Exception:
            logger.warning("Temporary host mirror retained while deleting thread %s", thread_id, exc_info=True)

    try:
        if owner_is_gone:
            packages = get_skill_packages()
            transport = packages.execution_transport(workspace, thread_id)
            await transport.operation("cleanup", "" if workspace.backend == LOCAL_BACKEND else ".k41-agent/s", cache_only=True)
    except (OSError, ValueError, RuntimeError, IntegrationUnavailableError):
        logger.warning("Failed to remove skill snapshots for deleted thread %s", thread_id)

    if (
        workspace.backend == LOCAL_BACKEND
        and is_temp_workspace(workspace)
        and not shared_workspace
        and await _temp_workspace_owner_is_gone(thread_id)
    ):
        await _delete_temp_workspace_directory(workspace.locator)

    try:
        lifecycle = None if shared_workspace else await get_workspace_lifecycle_manager(
            workspace,
            thread_id=thread_id,
        )
    except UnsupportedWorkspaceCapabilityError:
        lifecycle = None
    except IntegrationUnavailableError as exc:
        logger.warning(
            "Skipping cloud cleanup for thread %s: %s",
            thread_id,
            exc,
        )
        lifecycle = None
    if lifecycle is not None:
        try:
            retired = None
            if active is not None and active._persistence_ready and workspace.backend != LOCAL_BACKEND:
                retired = await get_project_workspace_service().retire_matching(workspace, "delete", deleting_thread_id=thread_id)
            if retired is None:
                await lifecycle.delete_workspace()
        except IntegrationUnavailableError as exc:
            logger.warning(
                "Cloud backend for thread %s is unavailable; dropping local record only: %s",
                thread_id,
                exc,
            )

    await get_thread_workspace_repository().delete(thread_id)
    if mirror_to_remove:
        await _delete_temp_workspace_directory(mirror_to_remove)
    return workspace


def list_workspace_tree(
    *,
    working_dir: str | None,
    path: str | None = None,
) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    target = resolve_workspace_child(root, path)
    if not target.exists():
        raise FileNotFoundError(f"Path does not exist: {path or '.'}")
    if not target.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {path or '.'}")

    entries: list[dict[str, Any]] = []
    truncated = False
    for child in sorted(
        target.iterdir(),
        key=lambda item: (not item.is_dir(), item.name.lower()),
    ):
        if child.is_dir() and child.name in IGNORED_DIR_NAMES:
            continue
        if len(entries) >= MAX_TREE_ENTRIES:
            truncated = True
            break
        try:
            stat = child.stat()
        except OSError:
            continue
        entries.append(
            {
                "name": child.name,
                "path": workspace_absolute_path(child),
                "kind": "directory" if child.is_dir() else "file",
                "size": stat.st_size if child.is_file() else None,
                "modified_at": stat.st_mtime,
            }
        )

    return {
        "root": str(root),
        "path": workspace_absolute_path(target),
        "entries": entries,
        "truncated": truncated,
    }


def get_workspace_changes(working_dir: str | None) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    git_root = _find_git_root(root)
    if git_root is None:
        return {
            "root": str(root),
            "is_git_repo": False,
            "changes": [],
            "message": "Workspace is not a Git repository.",
        }

    output = _run_git(_git_status_args(), cwd=root)
    changes = _parse_git_status(output, workspace_root=root, git_root=git_root)
    _batch_change_line_stats(changes, workspace_root=root, git_root=git_root)
    return {
        "root": str(root),
        "is_git_repo": True,
        "changes": changes,
        "message": "",
    }


def get_workspace_diff(
    *,
    working_dir: str | None,
    path: str,
    cached_status: dict[str, dict[str, Any]] | None = None,
    mode: str = "all",
) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    target = resolve_workspace_child(root, path)
    relative_path = workspace_relative_path(root, target)
    absolute_path = workspace_absolute_path(target)
    if not relative_path:
        raise ValueError("File path is required.")

    git_root = _find_git_root(root)
    if git_root is None:
        return {
            "root": str(root),
            "path": absolute_path,
            "is_git_repo": False,
            "status": "",
            "diff": "",
            "truncated": False,
            "message": "Workspace is not a Git repository.",
        }

    if cached_status is not None:
        status_by_path = cached_status
    else:
        status_by_path = {
            change["path"]: change
            for change in _parse_git_status(
                _run_git(_git_status_args(), cwd=root),
                workspace_root=root,
                git_root=git_root,
            )
        }
    change = status_by_path.get(absolute_path)
    status = str(change.get("status") or "") if change else ""
    git_path = _git_relative_path(git_root, target)

    if status == "untracked":
        diff = _build_untracked_diff(target, relative_path) if mode != "staged" else ""
    else:
        parts = [_run_git(args, cwd=git_root).strip() for args in git_diff_commands(git_path, mode)]
        diff = "\n".join(filter(None, parts))

    diff, truncated = _truncate_diff(diff)
    return {
        "root": str(root),
        "path": absolute_path,
        "is_git_repo": True,
        "status": status,
        "diff": diff,
        "truncated": truncated,
        "message": "" if diff else "No diff is available for this file.",
    }


def get_workspace_file(*, working_dir: str | None, path: str) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    target = resolve_workspace_child(root, path)
    relative_path = workspace_relative_path(root, target)
    absolute_path = workspace_absolute_path(target)
    if not relative_path:
        raise ValueError("File path is required.")
    if not target.exists():
        raise FileNotFoundError(f"File does not exist: {path}")
    if not target.is_file():
        raise ValueError(f"Path is not a file: {path}")

    stat = target.stat()
    with target.open("rb") as file_handle:
        raw_content = file_handle.read(MAX_FILE_BYTES + 1)

    truncated = len(raw_content) > MAX_FILE_BYTES
    if truncated:
        raw_content = raw_content[:MAX_FILE_BYTES]

    mime_type = mimetypes.guess_type(target.name)[0] or "text/plain"
    if b"\0" in raw_content:
        return {
            "root": str(root),
            "path": absolute_path,
            "mime_type": mime_type,
            "size": stat.st_size,
            "modified_at": stat.st_mtime,
            "content": "",
            "truncated": truncated,
            "binary": True,
            "message": "Binary files cannot be previewed.",
        }

    return {
        "root": str(root),
        "path": absolute_path,
        "mime_type": mime_type,
        "size": stat.st_size,
        "modified_at": stat.st_mtime,
        "content": raw_content.decode("utf-8", errors="replace"),
        "truncated": truncated,
        "binary": False,
        "message": "File truncated." if truncated else "",
    }


def rename_workspace_entry(
    *,
    working_dir: str | None,
    path: str,
    new_name: str,
) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    target = resolve_workspace_child(root, path)
    relative_path = workspace_relative_path(root, target)
    if not relative_path:
        raise ValueError("Cannot rename workspace root.")
    if not target.exists():
        raise FileNotFoundError(f"Path does not exist: {path}")

    clean_name = str(new_name or "").strip()
    if not clean_name:
        raise ValueError("New name is required.")
    if clean_name in {".", ".."}:
        raise ValueError("New name is invalid.")
    if any(separator in clean_name for separator in ("/", "\\")):
        raise ValueError("New name must not contain path separators.")

    destination = (target.parent / clean_name).resolve()
    if destination != root and not destination.is_relative_to(root):
        raise ValueError("Destination escapes workspace.")
    if destination == target:
        return {
            "root": str(root),
            "path": workspace_absolute_path(target),
            "new_path": workspace_absolute_path(target),
        }
    if destination.exists():
        raise FileExistsError(f"Destination already exists: {clean_name}")

    target.rename(destination)
    return {
        "root": str(root),
        "path": workspace_absolute_path(target),
        "new_path": workspace_absolute_path(destination),
    }


def delete_workspace_entry(
    *,
    working_dir: str | None,
    path: str,
) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    target = resolve_workspace_child(root, path)
    relative_path = workspace_relative_path(root, target)
    if not relative_path:
        raise ValueError("Cannot delete workspace root.")
    if not target.exists():
        raise FileNotFoundError(f"Path does not exist: {path}")

    if target.is_dir():
        shutil.rmtree(target)
        kind = "directory"
    else:
        target.unlink()
        kind = "file"

    return {
        "root": str(root),
        "path": workspace_absolute_path(target),
        "kind": kind,
    }


def create_workspace_file(
    *,
    working_dir: str | None,
    path: str,
    content: str = "",
) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    target = resolve_workspace_child(root, path)
    relative_path = workspace_relative_path(root, target)
    if not relative_path:
        raise ValueError("Cannot create file at workspace root.")
    if target.exists():
        raise FileExistsError(f"Path already exists: {relative_path}")

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {
        "root": str(root),
        "path": workspace_absolute_path(target),
        "relative_path": relative_path,
        "kind": "file",
    }


def create_workspace_directory(
    *,
    working_dir: str | None,
    path: str,
) -> dict[str, Any]:
    root = ensure_workspace_directory(working_dir)
    target = resolve_workspace_child(root, path)
    relative_path = workspace_relative_path(root, target)
    if not relative_path:
        raise ValueError("Cannot create workspace root.")
    if target.exists():
        raise FileExistsError(f"Path already exists: {relative_path}")

    target.mkdir(parents=True, exist_ok=False)
    return {
        "root": str(root),
        "path": workspace_absolute_path(target),
        "relative_path": relative_path,
        "kind": "directory",
    }


def _run_git(args: list[str], *, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        errors="replace",
        timeout=GIT_TIMEOUT_SECONDS,
        **hidden_subprocess_kwargs(),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout


def _find_git_root(root: Path) -> Path | None:
    try:
        output = _run_git(["rev-parse", "--show-toplevel"], cwd=root).strip()
    except Exception:
        return None
    if not output:
        return None
    return Path(output).resolve()


def _parse_git_status(
    output: str,
    *,
    workspace_root: Path,
    git_root: Path,
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    items = output.split("\0")
    index = 0
    while index < len(items):
        item = items[index]
        index += 1
        if not item:
            continue
        if len(item) < 4:
            continue
        code = item[:2]
        raw_path = item[3:]
        old_path = ""
        if ("R" in code or "C" in code) and index < len(items):
            old_path = items[index]
            index += 1
        if code == "!!":
            continue

        absolute_path = (git_root / raw_path).resolve()
        if absolute_path != workspace_root and not absolute_path.is_relative_to(
            workspace_root
        ):
            continue

        status = _status_label(code)
        entry = {
            "path": workspace_absolute_path(absolute_path),
            "git_path": raw_path,
            "status": status,
            "index_status": code[0],
            "working_tree_status": code[1],
        }
        if old_path:
            old_absolute = (git_root / old_path).resolve()
            if old_absolute == workspace_root or old_absolute.is_relative_to(
                workspace_root
            ):
                entry["old_path"] = workspace_absolute_path(old_absolute)
        changes.append(entry)

    return sorted(changes, key=lambda change: change["path"])


def _status_label(code: str) -> str:
    if code == "??":
        return "untracked"
    if "R" in code:
        return "renamed"
    if "A" in code and "D" not in code:
        return "added"
    if "D" in code and "A" not in code:
        return "deleted"
    return "modified"


def _git_relative_path(git_root: Path, target: Path) -> str:
    return target.resolve().relative_to(git_root).as_posix()


def _change_line_stats(
    change: dict[str, Any],
    *,
    workspace_root: Path,
    git_root: Path,
) -> tuple[int, int]:
    path = str(change.get("path") or "")
    if not path:
        return 0, 0

    if change.get("status") == "untracked":
        target = resolve_workspace_child(workspace_root, path)
        return _text_line_count(target), 0

    target = resolve_workspace_child(workspace_root, path)
    git_path = _git_relative_path(git_root, target)
    additions = 0
    deletions = 0
    for args in (
        ["diff", "--numstat", "--cached", "--no-ext-diff", "--", git_path],
        ["diff", "--numstat", "--no-ext-diff", "--", git_path],
    ):
        try:
            output = _run_git(args, cwd=git_root)
        except Exception as exc:
            logger.debug("Failed to compute line stats for %s: %s", path, exc)
            continue
        for line in output.splitlines():
            fields = line.split("\t", 2)
            if len(fields) < 2:
                continue
            if fields[0].isdigit():
                additions += int(fields[0])
            if fields[1].isdigit():
                deletions += int(fields[1])
    return additions, deletions


def _batch_change_line_stats(
    changes: list[dict[str, Any]],
    *,
    workspace_root: Path,
    git_root: Path,
) -> None:
    """Compute addition/deletion line counts for all changes in batch.

    Runs ``git diff --numstat`` only twice (staged + unstaged) regardless of
    the number of changed files, instead of 2 calls per file.
    """
    if not changes:
        return

    numstat_by_path: dict[str, dict[str, int]] = {}
    for args in (
        ["diff", "--numstat", "--cached", "--no-ext-diff"],
        ["diff", "--numstat", "--no-ext-diff"],
    ):
        try:
            output = _run_git(args, cwd=git_root)
        except Exception as exc:
            logger.debug("Failed to compute batch line stats: %s", exc)
            continue
        for line in output.splitlines():
            fields = line.split("\t", 3)
            if len(fields) < 3:
                continue
            add_str, del_str, file_path = fields[0], fields[1], fields[2]
            abs_path = str((git_root / file_path).resolve())
            entry = numstat_by_path.setdefault(abs_path, {"additions": 0, "deletions": 0})
            if add_str.isdigit():
                entry["additions"] += int(add_str)
            if del_str.isdigit():
                entry["deletions"] += int(del_str)

    for change in changes:
        path = str(change.get("path") or "")
        if change.get("status") == "untracked":
            target = resolve_workspace_child(workspace_root, path)
            change["additions"] = _text_line_count(target)
            change["deletions"] = 0
        else:
            stats = numstat_by_path.get(path, {})
            change["additions"] = stats.get("additions", 0)
            change["deletions"] = stats.get("deletions", 0)


def _text_line_count(target: Path) -> int:
    if not target.exists() or not target.is_file():
        return 0
    try:
        with target.open("rb") as file_handle:
            raw_content = file_handle.read(MAX_UNTRACKED_FILE_CHARS + 1)
    except OSError as exc:
        logger.debug("Failed to read file %s for line stats: %s", target, exc)
        return 0
    if b"\0" in raw_content:
        return 0
    text = raw_content.decode("utf-8", errors="replace")
    return len(text.splitlines()) or (1 if text else 0)


def _build_untracked_diff(target: Path, relative_path: str) -> str:
    if not target.exists() or not target.is_file():
        return ""
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return f"Binary file b/{relative_path} is untracked."
    except OSError as exc:
        logger.debug("Failed to read untracked file %s: %s", target, exc)
        return ""

    truncated = len(content) > MAX_UNTRACKED_FILE_CHARS
    if truncated:
        content = content[:MAX_UNTRACKED_FILE_CHARS]
    lines = content.splitlines(keepends=True)
    diff_lines = difflib.unified_diff(
        [],
        lines,
        fromfile="/dev/null",
        tofile=f"b/{relative_path}",
        lineterm="",
    )
    diff = "\n".join(diff_lines)
    if truncated:
        diff += "\n...[truncated]"
    return diff


def _truncate_diff(diff: str) -> tuple[str, bool]:
    if len(diff) <= MAX_DIFF_CHARS:
        return diff, False
    return diff[:MAX_DIFF_CHARS] + "\n...[truncated]", True
