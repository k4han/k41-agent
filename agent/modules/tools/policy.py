"""Per-agent tool policy.

A policy decides which tools an agent is allowed to invoke. The current model
mirrors :class:`AgentConfig`:

- ``tools``: explicit allow-list of tool names. ``None`` (only for ad-hoc
  configs, never for a parsed ``AgentConfig`` whose default is ``[]``)
  leaves names unrestricted; an empty list — including a missing ``tools``
  field which the parser defaults to ``[]`` — disables manually selected tools.
- ``agent_mcp_installs``: DB allow-list of MCP server names for the agent.
- ``sub_agents``: automatically enables ``delegate_task`` for configured targets.
  The resolver checks availability and ``delegate_task`` validates each invocation.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Iterable

from agent.modules.tools.domain import ToolDescriptor, ToolSource
from agent.modules.tools.sources.mcp import mcp_server_name
from agent.shared.async_subagents import ASYNC_TOOL_NAMES, DELEGATION_TOOL_NAMES, is_subagent_run

logger = logging.getLogger(__name__)

DISCOVERY_TOOL_NAMES = frozenset({"search_tools", "execute_tool"})

# ACP agents call tools outside any graph run. These need one: they interrupt for a
# person, or their result updates graph state the agent never reads. browser_handoff
# is absent because it can also wait on the ACP turn. skill is absent because the
# bridge returns the loaded instructions to the agent even though the activation
# itself does not persist into the external agent's own loop.
ACP_UNAVAILABLE_TOOL_NAMES = frozenset({
    *ASYNC_TOOL_NAMES,
    "ask_user",
    "call_agent",
    "delegate_task",
    "plan_mode_respond",
    "request_plan_review",
    "write_todos",
})


@dataclass(frozen=True)
class ToolPolicy:
    """Policy describing which tools an agent may use."""

    agent_name: str
    allowed_tool_names: frozenset[str] | None = None
    allowed_mcp_servers: frozenset[str] | None = None
    allow_delegate_task: bool = True
    deny_tool_names: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_agent_config(cls, config) -> "ToolPolicy":
        """Build a policy from an :class:`AgentConfig`-shaped object."""
        tools = getattr(config, "tools", None)
        if tools is not None:
            from agent.modules.tools.builtin.file.names import canonical_tool_names
            tools = canonical_tool_names(list(tools))
        sub_agents = getattr(config, "sub_agents", None)
        if tools is not None and sub_agents:
            tools = list(dict.fromkeys([*tools, "delegate_task", *sorted(ASYNC_TOOL_NAMES)]))
        name = getattr(config, "name", "default")
        try:
            from agent.modules.mcp import list_agent_mcp_server_names

            mcp_servers = list_agent_mcp_server_names(name)
        except Exception as exc:
            logger.warning(
                "Failed to load MCP bindings for agent %s; denying MCP access. %s",
                name,
                exc,
            )
            mcp_servers = []
        return cls(
            agent_name=name,
            allowed_tool_names=frozenset(tools) if tools is not None else None,
            allowed_mcp_servers=frozenset(mcp_servers),
            allow_delegate_task=bool(sub_agents),
        )

    @classmethod
    def allow_all(cls, agent_name: str = "default") -> "ToolPolicy":
        return cls(
            agent_name=agent_name,
            allowed_mcp_servers=None,
        )

    def is_allowed(self, descriptor: ToolDescriptor) -> bool:
        name = descriptor.name
        if name in self.deny_tool_names:
            return False
        if not self.allow_delegate_task and name in {"delegate_task", *ASYNC_TOOL_NAMES}:
            return False
        if self.allowed_tool_names is not None and name not in self.allowed_tool_names:
            return False
        if descriptor.source is ToolSource.MCP and self.allowed_mcp_servers is not None:
            server = mcp_server_name(descriptor)
            if server not in self.allowed_mcp_servers:
                return False
        return True

    def selected_mcp_servers(self) -> frozenset[str]:
        """Return installed servers that can contribute a selected tool."""
        servers = self.allowed_mcp_servers or frozenset()
        if self.allowed_tool_names is None or not servers:
            return servers
        from agent.modules.mcp import prefixed_tool_name

        names = self.allowed_tool_names - self.deny_tool_names
        return frozenset(
            server for server in servers
            if any(name.startswith(prefixed_tool_name(server, "")) for name in names)
        )

    def filter(self, descriptors: Iterable[ToolDescriptor]) -> list[ToolDescriptor]:
        return [d for d in descriptors if self.is_allowed(d)]


COMPUTER_TOOL_TAG = "computer"
DEFAULT_COMPUTER_TOOLS = frozenset({"computer_action", "computer_screenshot"})


def tools_for_run(tools: list, config: dict) -> list:
    """Treat delegated agents as leaves, regardless of their saved targets."""
    excluded = DELEGATION_TOOL_NAMES if is_subagent_run(config) else (
        ASYNC_TOOL_NAMES if not config.get("configurable", {}).get("async_subagents_supported") else frozenset()
    )
    return [tool for tool in tools if tool.name not in excluded]


def computer_tool_names() -> frozenset[str]:
    """Tools tagged ``computer``; they drive one desktop at a time."""
    try:
        from agent.modules.tools.registry_service import get_registry_service

        names = frozenset(d.name for d in get_registry_service().find(tags=[COMPUTER_TOOL_TAG]))
    except Exception:
        names = frozenset()
    return names or DEFAULT_COMPUTER_TOOLS


def is_browser_tool(name: str) -> bool:
    from agent.modules.tools.builtin.browser.tools import BROWSER_TOOLS

    return name in BROWSER_TOOLS


def browser_batch_error(calls: Sequence[Mapping[str, object]]) -> str | None:
    from agent.modules.tools.builtin.browser.tools import BROWSER_TOOLS

    selected = [call for call in calls if call.get("name") in BROWSER_TOOLS]
    if len(selected) > 1 or (any(call.get("name") == "browser_handoff" for call in selected) and len(calls) > 1):
        return "Call browser tools sequentially, one per turn. Call browser_handoff alone. No tools in this batch were executed."
    computer_tools = computer_tool_names()
    machines: dict[str, int] = {}
    for call in calls:
        if call.get("name") in computer_tools:
            args = call.get("args")
            target = str((args.get("target") if isinstance(args, Mapping) else None) or "").strip()
            machines[target] = machines.get(target, 0) + 1
    if any(count > 1 for count in machines.values()):
        return ("Call one computer tool per machine per turn; send several inputs in one computer_action call instead. "
                "No tools in this batch were executed.")
    return None


__all__ = ["ACP_UNAVAILABLE_TOOL_NAMES", "COMPUTER_TOOL_TAG", "ToolPolicy", "browser_batch_error",
           "computer_tool_names", "is_browser_tool", "tools_for_run"]
