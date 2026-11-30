"""MCP tool source adapter.

Wraps :class:`agent.modules.mcp.MCPService` so the unified registry can hold
MCP-backed tools alongside built-in ones. MCP tools are loaded asynchronously
because the MCP service itself is async.
"""

from __future__ import annotations

from langchain_core.tools import BaseTool

from agent.modules.tools.domain import (
    ToolCategory,
    ToolDescriptor,
    ToolSource,
)
from agent.modules.tools.permissions.risk import RiskLevel
from agent.modules.tools.middleware import apply_default_middleware

MCP_TOOL_PREFIX = "mcp__"


class McpToolSource:
    """Async source returning descriptors for all enabled MCP servers."""

    name = "mcp"

    def __init__(self, service=None) -> None:
        self._service = service
        self._descriptors: list[ToolDescriptor] | None = None

    async def aload(self) -> list[ToolDescriptor]:
        if self._descriptors is None:
            self._descriptors = await self._build()
        return list(self._descriptors)

    async def reload(self) -> list[ToolDescriptor]:
        self._descriptors = None
        return await self.aload()

    async def load_servers(
        self, server_names: frozenset[str] | None,
    ) -> tuple[list[ToolDescriptor], frozenset[str]]:
        tool_sets = await self._service.get_tool_sets(server_names)
        descriptors = [
            descriptor for server, tools in tool_sets.items() if tools is not None
            for descriptor in self._describe(tools, server)
        ]
        return descriptors, frozenset(server for server, tools in tool_sets.items() if tools is None)

    async def _build(self) -> list[ToolDescriptor]:
        if callable(getattr(self._service, "get_tool_sets", None)):
            descriptors, _ = await self.load_servers(None)
            return descriptors
        # local import to avoid loading MCP machinery during built-in setup
        from agent.modules.mcp import get_all_mcp_tools

        tools = await self._service.get_all_tools() if self._service is not None else await get_all_mcp_tools()
        return self._describe(tools)

    @staticmethod
    def _describe(tools: list[BaseTool], server: str | None = None) -> list[ToolDescriptor]:
        descriptors: list[ToolDescriptor] = []
        for raw_tool in tools:
            if not isinstance(raw_tool, BaseTool):
                continue
            tool_name = raw_tool.name
            server_name = server or _extract_server_name(tool_name)
            desc_id = f"{ToolSource.MCP.value}.{server_name}.{tool_name}"
            apply_default_middleware(raw_tool)
            metadata = raw_tool.metadata or {}
            annotations = metadata.get("annotations", metadata) or {}
            if not isinstance(annotations, dict):
                annotations = annotations.model_dump()
            risk = RiskLevel.SAFE if annotations.get("readOnlyHint") is True else RiskLevel.DANGEROUS
            descriptors.append(
                ToolDescriptor(
                    id=desc_id,
                    name=tool_name,
                    description=raw_tool.description or "",
                    source=ToolSource.MCP,
                    category=ToolCategory.UNKNOWN, risk=risk, may_interrupt=False,
                    tool=raw_tool,
                    tags=frozenset({"mcp", server_name}),
                    args_schema=getattr(raw_tool, "args_schema", None),
                    server_name=server_name,
                )
            )
        return descriptors


def _extract_server_name(tool_name: str) -> str:
    """Best-effort guess of the MCP server name from the tool prefix.

    Examples:
        ``mcp__github__create_issue`` -> ``github``
        ``mcp__custom-tool``           -> ``unknown``
    """
    if not tool_name.startswith(MCP_TOOL_PREFIX):
        return "unknown"
    rest = tool_name[len(MCP_TOOL_PREFIX):]
    parts = rest.split("__", 1)
    if len(parts) >= 2 and parts[0]:
        return parts[0]
    return "unknown"


def mcp_server_name(descriptor: ToolDescriptor) -> str:
    return descriptor.server_name or _extract_server_name(descriptor.name)


__all__ = ["MCP_TOOL_PREFIX", "McpToolSource", "mcp_server_name"]
