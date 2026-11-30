"""Tool registry service with container-scoped resolution.

Thin orchestration layer on top of ``ToolRegistry`` that loads built-in tools
via ``BuiltinToolSource`` on first access. Exposes a stable API to the rest of
the codebase so workflow nodes do not need to know about descriptors.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from threading import RLock
from typing import Any

from langchain_core.tools import BaseTool

from agent.modules.tools.domain import (
    ToolCapability,
    ToolCategory,
    ToolDescriptor,
    ToolSource,
)
from agent.modules.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


class ToolRegistryService:
    """Service for managing tool registration and resolution."""

    def __init__(self, registry: ToolRegistry | None = None) -> None:
        self._registry = registry if registry is not None else ToolRegistry()
        self._builtin_config_schemas: dict[str, dict[str, Any]] | None = None
        self._lock = RLock()
        self._mcp_generation = 0

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    def load_descriptors(self, descriptors: list[ToolDescriptor]) -> None:
        with self._lock:
            self._registry.add_many(descriptors)
            if any(desc.source is ToolSource.BUILTIN for desc in descriptors):
                self._builtin_config_schemas = None

    def remove_by_source(self, source: ToolSource) -> None:
        self.replace_source(source, [])

    def replace_source(self, source: ToolSource, descriptors: list[ToolDescriptor]) -> None:
        """Validate a new source snapshot before replacing the catalog."""
        with self._lock:
            replacement = ToolRegistry()
            for descriptor in self._registry.all_descriptors():
                if descriptor.source is not source:
                    replacement.add(descriptor)
            for descriptor in descriptors:
                if descriptor.source is not source:
                    raise ValueError(f"Unexpected tool source: {descriptor.source}")
                replacement.add(descriptor)
            self._registry = replacement
            if source is ToolSource.BUILTIN:
                self._builtin_config_schemas = None

    async def refresh_mcp(self, mcp_service, server_names: frozenset[str] | None = None) -> bool:
        """Publish the requested servers without replacing unrelated snapshots."""
        from agent.modules.tools.sources.mcp import McpToolSource, mcp_server_name

        generation = self._mcp_generation
        source = McpToolSource(mcp_service)
        try:
            if server_names is not None or callable(getattr(mcp_service, "get_tool_sets", None)):
                descriptors, failed = await source.load_servers(server_names)
            else:
                descriptors = await source.aload()
                failed = getattr(mcp_service, "failed_server_names", frozenset())
            with self._lock:
                if generation != self._mcp_generation:
                    return False
                for previous in self.find(source=ToolSource.MCP):
                    server = mcp_server_name(previous)
                    if server in failed or (server_names is not None and server not in server_names):
                        descriptors.append(previous)
                self.replace_source(ToolSource.MCP, descriptors)
        except Exception:
            logger.warning("Failed to refresh MCP tools; preserving the previous catalog", exc_info=True)
            return False
        return not failed

    def invalidate_mcp_loads(self) -> None:
        with self._lock:
            self._mcp_generation += 1

    def get_builtin_config_schemas(self) -> dict[str, dict[str, Any]]:
        """Reuse serialized builtin schemas while keeping caller mutations isolated."""
        from agent.modules.tools.config import serialize_tool_config_schemas

        with self._lock:
            if self._builtin_config_schemas is None:
                self._builtin_config_schemas = serialize_tool_config_schemas(
                    self.find(source=ToolSource.BUILTIN)
                )
            return deepcopy(self._builtin_config_schemas)

    def get_tool_by_name(self, name: str) -> BaseTool | None:
        return self._registry.get_tool(name)

    def get_all_tools(self) -> list[BaseTool]:
        return self._registry.all_tools()

    def resolve_tools(self, names: list[str]) -> list[BaseTool]:
        return self._registry.resolve(names)

    def get_tool_names(self) -> list[str]:
        return self._registry.names()

    def get_descriptors(self) -> list[ToolDescriptor]:
        return self._registry.all_descriptors()

    def find(
        self,
        *,
        category: ToolCategory | None = None,
        source: ToolSource | None = None,
        capabilities=None,
        any_capabilities=None,
        tags=None,
    ) -> list[ToolDescriptor]:
        return self._registry.find(
            category=category,
            source=source,
            capabilities=capabilities,
            any_capabilities=any_capabilities,
            tags=tags,
        )

    def find_tools(
        self,
        *,
        category: ToolCategory | None = None,
        source: ToolSource | None = None,
        capabilities: list[ToolCapability] | None = None,
        any_capabilities: list[ToolCapability] | None = None,
        tags: list[str] | None = None,
    ) -> list[BaseTool]:
        return [
            d.tool
            for d in self.find(
                category=category,
                source=source,
                capabilities=capabilities,
                any_capabilities=any_capabilities,
                tags=tags,
            )
        ]


def get_registry_service(container=None) -> ToolRegistryService:
    """Return container-scoped tool registry service.

    Loads built-in tools eagerly. MCP tools require an async call to
    :func:`ensure_mcp_loaded` because the MCP service itself is async.
    """
    from agent.bootstrap.container import require_active_container

    return require_active_container(container).tool_registry_service


def _get_mcp_load_lock(active) -> Any:
    getter = getattr(active, "get_mcp_load_lock", None)
    if callable(getter):
        return getter()
    # Fallback for containers without the helper: guard lazy creation so two
    # worker threads share one lock instance.
    guard = getattr(active, "_lazy_lock", None)
    if guard is None:
        import threading

        guard = threading.Lock()
    with guard:
        lock = getattr(active, "_mcp_load_lock", None)
        if lock is None:
            import asyncio

            lock = asyncio.Lock()
            active._mcp_load_lock = lock
    return lock


async def ensure_mcp_loaded(
    *, force: bool = False, container=None, server_names: frozenset[str] | None = None,
) -> bool:
    """Load MCP-backed tools into the unified registry (idempotent per scope)."""
    from agent.bootstrap.container import require_active_container

    active = require_active_container(container)
    if server_names is not None:
        if not server_names or (active._mcp_loaded and not force):
            return True
        return await _refresh_mcp(active, server_names)

    async with _get_mcp_load_lock(active):
        if active._mcp_loaded and not force:
            return True
        active._mcp_loaded = await _refresh_mcp(active)
        return active._mcp_loaded


async def _refresh_mcp(container, server_names=None) -> bool:
    try:
        mcp_service = container.mcp_service
    except Exception:
        logger.warning("MCP service unavailable; preserving the previous catalog", exc_info=True)
        return False
    return await get_registry_service(container=container).refresh_mcp(mcp_service, server_names)


async def reload_mcp_descriptors(container=None) -> None:
    """Reload MCP service state and replace MCP descriptors in the registry."""
    from agent.bootstrap.container import require_active_container

    active = require_active_container(container)
    async with _get_mcp_load_lock(active):
        registry_service = get_registry_service(container=active)
        active._mcp_loaded = False
        registry_service.invalidate_mcp_loads()
        active.mcp_service.reload()
        active._mcp_loaded = await _refresh_mcp(active)


def _reset_registry_service_for_tests() -> None:
    """Test-only helper to force re-initialization."""
    from agent.bootstrap.container import require_active_container

    active = require_active_container()
    active._tool_registry_service = None
    active._mcp_loaded = False
