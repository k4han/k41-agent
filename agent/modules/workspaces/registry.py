from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from typing import Any

from agent.shared.config.service import ConfigService, get_config_service
from agent.shared.integrations import (
    IntegrationDescriptor,
    LazyIntegrationRegistry,
)

LOCAL_BACKEND = "local"
DAYTONA_BACKEND = "daytona"
MODAL_BACKEND = "modal"
INSTABOX_BACKEND = "instabox"


@dataclass(frozen=True, slots=True)
class WorkspaceBackendDescriptor(IntegrationDescriptor):
    supports_sandbox_inventory: bool = False
    supports_lifecycle: bool = False
    supports_repository_clone: bool = False
    backend_factory_loader: str = ""
    create_loader: str = ""
    attach_loader: str = ""
    delete_loader: str = ""
    stop_loader: str = ""
    archive_loader: str = ""
    inventory_loader: str = ""
    status_probe_loader: str = ""
    sweeper_start_loader: str = ""
    sweeper_stop_loader: str = ""
    sweeper_run_loader: str = ""
    # Returns a WorkspaceComputer. Setting it is what gives a backend the
    # "desktop" capability; the capability is derived, never declared.
    computer_loader: str = ""
    terminal_loader: str = ""
    requires_api_key: bool = False
    default_root: str = ""

    def __post_init__(self) -> None:
        capabilities = set(self.capabilities) - {"desktop", "terminal"}
        if self.computer_loader:
            capabilities.add("desktop")
        if self.terminal_loader:
            capabilities.add("terminal")
        object.__setattr__(self, "capabilities", frozenset(capabilities))


BUILTIN_WORKSPACE_BACKEND_DESCRIPTORS = (
    WorkspaceBackendDescriptor(
        kind="workspace_backend",
        name=LOCAL_BACKEND,
        title="Local",
        summary="Run commands directly on this computer and use its filesystem.",
        config_prefix="workspace",
        loader="agent.modules.workspaces.local_backend:LocalWorkspaceBackend",
        capabilities=frozenset({"file_io", "commands", "browser", "changes"}),
        backend_factory_loader=(
            "agent.modules.workspaces.local_backend:create_local_backend"
        ),
        terminal_loader="agent.modules.workspaces.terminal:open_local_workspace_terminal",
    ),
    WorkspaceBackendDescriptor(
        kind="workspace_backend",
        name=DAYTONA_BACKEND,
        title="Daytona",
        summary="Run workspaces in Daytona sandboxes.",
        config_prefix="workspace.daytona",
        loader="agent.modules.workspaces.daytona_backend:DaytonaWorkspaceBackend",
        capabilities=frozenset(
            {
                "file_io",
                "commands",
                "browser",
                "changes",
                "repository_clone",
                "lifecycle",
                "sandbox_inventory",
                "sweeper",
            }
        ),
        dependency_imports=("daytona",),
        install_extra="sandbox-daytona",
        supports_sandbox_inventory=True,
        supports_lifecycle=True,
        supports_repository_clone=True,
        requires_api_key=True,
        backend_factory_loader=(
            "agent.modules.workspaces.daytona_backend:create_daytona_backend"
        ),
        create_loader="agent.modules.workspaces.daytona_backend:create_daytona_workspace",
        attach_loader="agent.modules.workspaces.daytona_backend:attach_daytona_workspace",
        delete_loader="agent.modules.workspaces.daytona_backend:delete_daytona_workspace",
        stop_loader="agent.modules.workspaces.daytona_backend:stop_daytona_workspace",
        archive_loader="agent.modules.workspaces.daytona_backend:archive_daytona_workspace",
        inventory_loader="agent.modules.workspaces.daytona_backend:list_daytona_cloud_sandboxes",
        sweeper_start_loader=(
            "agent.modules.workspaces.daytona_backend:start_daytona_lifecycle_sweeper"
        ),
        sweeper_stop_loader=(
            "agent.modules.workspaces.daytona_backend:stop_daytona_lifecycle_sweeper"
        ),
        sweeper_run_loader="agent.modules.workspaces.daytona_backend:sweep_idle_daytona_workspaces",
        default_root="workspace",
    ),
    WorkspaceBackendDescriptor(
        kind="workspace_backend",
        name=MODAL_BACKEND,
        title="Modal",
        summary="Run workspaces in Modal sandboxes.",
        config_prefix="workspace.modal",
        loader="agent.modules.workspaces.modal_backend:ModalWorkspaceBackend",
        capabilities=frozenset(
            {
                "file_io",
                "commands",
                "browser",
                "changes",
                "repository_clone",
                "lifecycle",
                "sandbox_inventory",
            }
        ),
        dependency_imports=("modal",),
        install_extra="sandbox-modal",
        supports_sandbox_inventory=True,
        supports_lifecycle=True,
        supports_repository_clone=True,
        backend_factory_loader=(
            "agent.modules.workspaces.modal_backend:create_modal_backend"
        ),
        create_loader="agent.modules.workspaces.modal_backend:create_modal_workspace",
        attach_loader="agent.modules.workspaces.modal_backend:attach_modal_workspace",
        delete_loader="agent.modules.workspaces.modal_backend:delete_modal_workspace",
        inventory_loader="agent.modules.workspaces.modal_backend:list_modal_cloud_sandboxes",
        status_probe_loader="agent.modules.workspaces.modal_backend:probe_modal_sandbox",
        default_root="/workspace",
    ),
    WorkspaceBackendDescriptor(
        kind="workspace_backend",
        name=INSTABOX_BACKEND,
        title="Instabox",
        summary="Run workspaces on Instabox machines with previews, a desktop and snapshots.",
        config_prefix="workspace.instabox",
        loader="agent.modules.workspaces.instabox_backend:InstaboxWorkspaceBackend",
        capabilities=frozenset(
            {
                "file_io",
                "commands",
                "browser",
                "changes",
                "repository_clone",
                "lifecycle",
                "sandbox_inventory",
                "stop",
                "archive",
                "machines",
                "ports",
                "snapshots",
                "fork",
                "restore",
            }
        ),
        supports_sandbox_inventory=True,
        supports_lifecycle=True,
        supports_repository_clone=True,
        requires_api_key=True,
        backend_factory_loader=(
            "agent.modules.workspaces.instabox_backend:create_instabox_backend"
        ),
        create_loader="agent.modules.workspaces.instabox_backend:create_instabox_workspace",
        attach_loader="agent.modules.workspaces.instabox_backend:attach_instabox_workspace",
        delete_loader="agent.modules.workspaces.instabox_backend:delete_instabox_workspace",
        stop_loader="agent.modules.workspaces.instabox_backend:stop_instabox_workspace",
        archive_loader="agent.modules.workspaces.instabox_backend:archive_instabox_workspace",
        inventory_loader="agent.modules.workspaces.instabox_backend:list_instabox_cloud_sandboxes",
        status_probe_loader="agent.modules.workspaces.instabox_backend:probe_instabox_sandbox",
        computer_loader="agent.modules.workspaces.instabox_backend:create_instabox_computer",
        default_root="/data/home/workspace",
    ),
)


class WorkspaceBackendRegistry:
    def __init__(self) -> None:
        self._lazy = LazyIntegrationRegistry("workspace_backend")

    def register(
        self,
        descriptor: WorkspaceBackendDescriptor,
        *,
        replace: bool = False,
    ) -> None:
        self._lazy.register(descriptor, replace=replace)

    def descriptor(self, name: str) -> WorkspaceBackendDescriptor | None:
        descriptor = self._lazy.get_descriptor(name)
        return descriptor if isinstance(descriptor, WorkspaceBackendDescriptor) else None

    def require(self, name: str) -> WorkspaceBackendDescriptor:
        descriptor = self.descriptor(name)
        if descriptor is None:
            raise KeyError(
                f"Workspace backend '{name}' is not registered. "
                f"Available: {self.names()}"
            )
        return descriptor

    def names(self) -> list[str]:
        return self._lazy.names()

    def list(self) -> list[WorkspaceBackendDescriptor]:
        return [
            descriptor
            for descriptor in self._lazy.list_descriptors()
            if isinstance(descriptor, WorkspaceBackendDescriptor)
        ]

    def availability(self, name: str):
        return self._lazy.availability(name)

    def load_backend_type(self, name: str) -> Any:
        return self._lazy.resolve(name)

    def resolve_loader(self, name: str, loader: str) -> Any:
        return self._lazy.resolve_loader(name, loader)


def get_workspace_backend_registry(container=None) -> WorkspaceBackendRegistry:
    """Return container-scoped workspace backend registry."""
    from agent.bootstrap.container import require_active_container

    return require_active_container(container).workspace_backend_registry


def ensure_builtin_workspace_backend_descriptors(container=None) -> None:
    """Register builtin descriptors on the container-scoped registry."""
    from agent.bootstrap.container import require_active_container

    _ = require_active_container(container).workspace_backend_registry


is_backend_enabled = None  # defined below

def _is_backend_enabled(
    descriptor: WorkspaceBackendDescriptor,
    *,
    config_service: ConfigService | None = None,
) -> bool:
    if descriptor.name == LOCAL_BACKEND:
        return True
    if not descriptor.config_prefix:
        return True
    service = config_service or get_config_service()
    return service.get_bool(f"{descriptor.config_prefix}.enabled", False)


def list_workspace_backend_catalog(
    *,
    config_service: ConfigService | None = None,
) -> list[dict[str, Any]]:
    registry = get_workspace_backend_registry()
    catalog: list[dict[str, Any]] = []
    for descriptor in registry.list():
        availability = registry.availability(descriptor.name)
        catalog.append(
            {
                "name": descriptor.name,
                "title": descriptor.title,
                "summary": descriptor.summary,
                "capabilities": sorted(descriptor.capabilities),
                "availability": availability.to_dict(),
                "install_extra": descriptor.install_extra,
                "enabled": _is_backend_enabled(descriptor, config_service=config_service),
                "supports_stop": bool(descriptor.stop_loader),
                "supports_archive": bool(descriptor.archive_loader),
                "default_root": descriptor.default_root,
            }
        )
    return catalog


def is_registered_workspace_backend(name: str) -> bool:
    return get_workspace_backend_registry().descriptor(name) is not None


async def call_workspace_backend_loader(
    backend: str,
    loader: str,
    *args: Any,
    in_thread: bool = False,
    **kwargs: Any,
) -> Any:
    """Resolve a registered loader and invoke it with sync/async tolerance.

    ``in_thread=True`` runs the callable in a worker thread so blocking SDK
    calls (Daytona) do not stall the event loop; the result is awaited if it
    happens to be a coroutine.
    """
    resolved = get_workspace_backend_registry().resolve_loader(backend, loader)
    if in_thread:
        result = await asyncio.to_thread(resolved, *args, **kwargs)
    else:
        result = resolved(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


def has_workspace_computer(backend: str) -> bool:
    try:
        descriptor = get_workspace_backend_registry().descriptor(backend)
    except Exception:
        return False
    return descriptor is not None and bool(descriptor.computer_loader)


async def get_workspace_computer(backend: str):
    """Return the ``WorkspaceComputer`` of ``backend`` or raise ``ComputerError``."""
    from agent.modules.workspaces.computer import ComputerError

    descriptor = get_workspace_backend_registry().descriptor(backend)
    if descriptor is None or not descriptor.computer_loader:
        raise ComputerError("unsupported", f"Workspace backend {backend} has no desktop.")
    return await call_workspace_backend_loader(backend, descriptor.computer_loader)


async def invalidate_workspace_computer(backend: str, locator: str) -> None:
    """Forget desktop state of a machine that stopped, was restored or was deleted."""
    import logging

    from agent.modules.workspaces.computer import get_computer_control

    get_computer_control().invalidate(backend, locator)
    if not has_workspace_computer(backend):
        return
    try:
        (await get_workspace_computer(backend)).invalidate(locator)
    except Exception as exc:
        logging.getLogger(__name__).debug("Could not invalidate desktop of %s:%s: %s", backend, locator, exc)


__all__ = [
    "BUILTIN_WORKSPACE_BACKEND_DESCRIPTORS",
    "DAYTONA_BACKEND",
    "INSTABOX_BACKEND",
    "LOCAL_BACKEND",
    "MODAL_BACKEND",
    "WorkspaceBackendDescriptor",
    "WorkspaceBackendRegistry",
    "call_workspace_backend_loader",
    "ensure_builtin_workspace_backend_descriptors",
    "get_workspace_backend_registry",
    "get_workspace_computer",
    "has_workspace_computer",
    "invalidate_workspace_computer",
    "is_registered_workspace_backend",
    "list_workspace_backend_catalog",
]

is_backend_enabled = _is_backend_enabled
