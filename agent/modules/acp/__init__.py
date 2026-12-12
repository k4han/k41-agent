"""Agent Client Protocol (ACP) client and agent runtime integration.

Other modules import from here. Attributes load on first use because this package
sits between the tools and workflow packages, which both depend on it lazily.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "AGENT_DEFINITIONS": "agent.modules.acp.agents",
    "ANTIGRAVITY_CLI_AGENT_ID": "agent.modules.acp.agents",
    "OPENCODE_AGENT_ID": "agent.modules.acp.agents",
    "auth_status": "agent.modules.acp.auth",
    "cli_details": "agent.modules.acp.launcher",
    "any_acp_cli_installed": "agent.modules.acp.installations",
    "AcpConflict": "agent.modules.acp.errors",
    "AcpError": "agent.modules.acp.errors",
    "AcpNotInstalled": "agent.modules.acp.errors",
    "AcpRpcError": "agent.modules.acp.errors",
    "get_acp_auth_manager": "agent.modules.acp.runtime",
    "get_acp_install_manager": "agent.modules.acp.runtime",
    "installation_actions": "agent.modules.acp.management",
    "native_tools_payload": "agent.modules.acp.native_tools",
    "normalize_agent_name": "agent.modules.acp.launcher",
    "normalize_native_tools": "agent.modules.acp.native_tools",
    "normalize_opencode_tools": "agent.modules.acp.native_tools",
    "opencode_native_tools_payload": "agent.modules.acp.native_tools",
    "opencode_agent_id": "agent.modules.acp.launcher",
    "TurnRequest": "agent.modules.acp.service",
    "get_acp_service": "agent.modules.acp.service",
    "not_installed_notice": "agent.modules.acp.service",
    "peek_acp_service": "agent.modules.acp.service",
    "ToolOutput": "agent.modules.acp.tool_bridge",
    "tool_output": "agent.modules.acp.tool_bridge",
    "ACP_LIVE_EVENT": "agent.modules.acp.translator",
    "ACP_LIVE_KWARG": "agent.modules.acp.translator",
    "AcpTurn": "agent.modules.acp.turns",
    "PERMISSION_INTERRUPT_TYPE": "agent.modules.acp.turns",
    "PendingHandoff": "agent.modules.acp.turns",
    "PendingToolPermission": "agent.modules.acp.turns",
    "OPENCODE_SIGN_IN_NOTICE": "agent.modules.acp.turns",
    "SIGN_IN_NOTICE": "agent.modules.acp.turns",
    "STOP_TURN_OPTION_ID": "agent.modules.acp.turns",
    "describe_failure": "agent.modules.acp.turns",
    "permission_request_event": "agent.modules.acp.turns",
}


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module), name)


__all__ = sorted(_EXPORTS)
