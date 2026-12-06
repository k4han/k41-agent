"""Public catalog, policy and tool selection API."""

from __future__ import annotations

from collections.abc import Iterable

from langchain_core.tools import BaseTool

from agent.modules.tools.catalog_context import bind_tool_catalogs, build_tool_catalogs
from agent.modules.tools.builtin.file.names import TOOL_ALIASES, canonical_tool_names
from agent.modules.tools.config import (
    ToolConfigService, coerce_tool_config_value, get_builtin_tool_config_schemas, materialize_tool,
    normalize_tool_setting_value, resolve_global_tool_config_schemas, seed_tool_runtime_defaults,
    serialize_tool_config_schemas,
)
from agent.modules.tools.domain import (
    ToolCapability, ToolCategory, ToolConfigField, ToolConfigSchema, ToolConfigValue, ToolDescriptor, ToolSource,
)
from agent.modules.tools.policy import (
    ACP_UNAVAILABLE_TOOL_NAMES, DISCOVERY_TOOL_NAMES, ToolPolicy, browser_batch_error,
    computer_tool_names, is_browser_tool, tools_for_run,
)
from agent.modules.tools.registry_service import (
    ToolRegistryService, ensure_mcp_loaded, get_registry_service, reload_mcp_descriptors,
)
from agent.modules.tools.resolver import RunTools, ToolResolver, discovery_catalog
from agent.modules.tools.result import ToolError, ToolErrorCode, format_tool_error
from agent.modules.tools.sources.builtin import BuiltinToolSource


def get_tool_by_name(name: str) -> BaseTool | None:
    """Get a tool instance by its string name."""
    service = get_registry_service()
    return service.get_tool_by_name(name)


def get_default_tools() -> list[BaseTool]:
    """Return the default set of tools."""
    service = get_registry_service()
    return service.get_all_tools()


def resolve_tools(tool_names: Iterable[str]) -> list[BaseTool]:
    """Resolve tools by name, skipping unknown names."""
    service = get_registry_service()
    return service.resolve_tools(list(tool_names))


def get_default_tool_names() -> list[str]:
    """Return the names of all default tools."""
    service = get_registry_service()
    return service.get_tool_names()


def get_default_descriptors() -> list[ToolDescriptor]:
    """Return all descriptors loaded into the registry."""
    return get_registry_service().get_descriptors()


def find_tools(
    *,
    category: ToolCategory | None = None,
    source: ToolSource | None = None,
    capabilities: Iterable[ToolCapability] | None = None,
    any_capabilities: Iterable[ToolCapability] | None = None,
    tags: Iterable[str] | None = None,
) -> list[BaseTool]:
    """Filter tools by category / source / capability / tag."""
    service = get_registry_service()
    return service.find_tools(
        category=category,
        source=source,
        capabilities=list(capabilities) if capabilities else None,
        any_capabilities=list(any_capabilities) if any_capabilities else None,
        tags=list(tags) if tags else None,
    )


def find_descriptors(
    *,
    category: ToolCategory | None = None,
    source: ToolSource | None = None,
    capabilities: Iterable[ToolCapability] | None = None,
    any_capabilities: Iterable[ToolCapability] | None = None,
    tags: Iterable[str] | None = None,
) -> list[ToolDescriptor]:
    """Filter descriptors by category / source / capability / tag."""
    service = get_registry_service()
    return service.find(
        category=category,
        source=source,
        capabilities=list(capabilities) if capabilities else None,
        any_capabilities=list(any_capabilities) if any_capabilities else None,
        tags=list(tags) if tags else None,
    )


def resolve_tools_for_agent(agent_name: str) -> list[BaseTool]:
    """Synchronously resolve tools (built-in only) for the given agent name."""
    return ToolResolver().resolve_for_agent(agent_name)


async def aresolve_tools_for_agent(agent_name: str) -> list[BaseTool]:
    """Asynchronously resolve tools (built-in + MCP) for the given agent name."""
    return await ToolResolver().aresolve_for_agent(agent_name)


def __getattr__(name: str):
    from agent.modules.tools._compat import legacy_export

    return legacy_export(name)


__all__ = [
    "RunTools",
    "ACP_UNAVAILABLE_TOOL_NAMES",
    "BuiltinToolSource",
    "ToolCapability",
    "ToolCategory",
    "ToolConfigField",
    "ToolConfigSchema",
    "ToolConfigService",
    "ToolConfigValue",
    "ToolDescriptor",
    "ToolError",
    "ToolErrorCode",
    "ToolPolicy",
    "tools_for_run",
    "browser_batch_error",
    "is_browser_tool",
    "ToolRegistryService",
    "ToolResolver",
    "DISCOVERY_TOOL_NAMES",
    "discovery_catalog",
    "ToolSource",
    "TOOL_ALIASES",
    "canonical_tool_names",
    "aresolve_tools_for_agent",
    "bind_tool_catalogs",
    "build_tool_catalogs",
    "ensure_mcp_loaded",
    "reload_mcp_descriptors",
    "find_descriptors",
    "find_tools",
    "format_tool_error",
    "get_default_descriptors",
    "get_default_tool_names",
    "get_default_tools",
    "get_tool_by_name",
    "resolve_tools",
    "resolve_tools_for_agent",
    "coerce_tool_config_value",
    "materialize_tool",
    "normalize_tool_setting_value",
    "resolve_global_tool_config_schemas",
    "seed_tool_runtime_defaults",
    "get_builtin_tool_config_schemas",
    "serialize_tool_config_schemas",
    "computer_tool_names",
    "acp_shell_binding",
    "get_permissions",
    "offered_decision",
    "operation_policy",
]
