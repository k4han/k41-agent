"""AGY native tools available to managed ACP agent profiles.

Names are AGY profile component identifiers, verified with the CLI. Callable
names can differ (for example, ``view_file`` provides ``read_file``). Keep this
catalog shared by card validation, the dashboard and CLI profile generation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class NativeTool:
    name: str
    description: str
    always_enabled: bool = False
    # Whether a card with tools=None (no explicit selection) enables this tool.
    # The dashboard needs the same notion: for OpenCode the default is a subset,
    # so "null" must not be presented as "everything selected".
    default_enabled: bool = False


ACP_TOOLS = (
    NativeTool("view_file", "Read the contents of a file.", default_enabled=True),
    NativeTool("write_to_file", "Create or overwrite a file.", default_enabled=True),
    NativeTool("replace_file_content", "Replace a contiguous block of text in a file.", default_enabled=True),
    NativeTool("search_web", "Search the web.", default_enabled=True),
    NativeTool("run_command", "Run a terminal command.", default_enabled=True),
    NativeTool("manage_task", "Manage background tasks. AGY requires this internal helper.", True, True),
    NativeTool("schedule", "Set timers or recurring background jobs.", default_enabled=True),
    NativeTool("run_workflow", "Run an AGY workflow.", default_enabled=True),
    NativeTool("invoke_subagent", "Start an AGY subagent.", default_enabled=True),
    NativeTool("define_subagent", "Define a custom AGY subagent.", default_enabled=True),
    NativeTool("send_message", "Communicate with AGY agents. AGY requires this internal helper.", True, True),
    NativeTool("manage_subagents", "List or stop AGY subagents.", default_enabled=True),
    NativeTool("ask_question", "Ask the user a multiple-choice question.", default_enabled=True),
    NativeTool("generate_image", "Generate or edit an image.", default_enabled=True),
)

ALWAYS_ENABLED_TOOL_NAMES = frozenset(tool.name for tool in ACP_TOOLS if tool.always_enabled)
SELECTABLE_TOOL_NAMES = frozenset(tool.name for tool in ACP_TOOLS if not tool.always_enabled)


def normalize_native_tools(tools: list[str] | None) -> list[str] | None:
    """Validate exact CLI names and canonicalize an optional native allowlist."""
    if tools is None:
        return None
    unknown = set(tools) - SELECTABLE_TOOL_NAMES - ALWAYS_ENABLED_TOOL_NAMES
    if unknown:
        raise ValueError(f"Unknown ACP tools: {', '.join(sorted(unknown))}.")
    return sorted(set(tools) - ALWAYS_ENABLED_TOOL_NAMES)


def effective_native_tools(tools: list[str] | None) -> list[str]:
    """Resolve the card default and include AGY's required internal tools."""
    selected = normalize_native_tools(tools)
    return sorted((SELECTABLE_TOOL_NAMES if selected is None else set(selected)) | ALWAYS_ENABLED_TOOL_NAMES)


def native_tools_payload() -> list[dict]:
    return [asdict(tool) for tool in ACP_TOOLS]


# OpenCode native tools are selected by their permission action name. The
# managed agent profile grants each selected action with effect "ask" and
# denies everything else, so a name here must match an action OpenCode checks.
# Defaults when a card does not choose: the everyday coding tools, without
# Code Mode, delegation, image generation, or the desktop browser. These are
# the entries with default_enabled=True below.
OPENCODE_TOOLS = (
    NativeTool("read", "Read files and list directories.", default_enabled=True),
    NativeTool("glob", "Find files by path pattern.", default_enabled=True),
    NativeTool("grep", "Search file contents.", default_enabled=True),
    NativeTool("edit", "Create, overwrite, and patch files.", default_enabled=True),
    NativeTool("shell", "Run commands in the host shell.", default_enabled=True),
    NativeTool("webfetch", "Fetch a web page.", default_enabled=True),
    NativeTool("websearch", "Search the web.", default_enabled=True),
    NativeTool("question", "Ask the user a question.", default_enabled=True),
    NativeTool("skill", "Load a skill's instructions.", default_enabled=True),
    NativeTool("subagent", "Start an OpenCode subagent session."),
    NativeTool("execute", "Run JavaScript in Code Mode to call tools."),
    NativeTool("generate_image", "Generate or edit an image."),
    NativeTool("browser", "Control the browser attached by OpenCode."),
)

OPENCODE_TOOL_NAMES = frozenset(tool.name for tool in OPENCODE_TOOLS)

OPENCODE_DEFAULT_TOOL_NAMES = frozenset(tool.name for tool in OPENCODE_TOOLS if tool.default_enabled)

# Card files written before OpenCode had its own catalog could carry AGY tool
# names for an opencode card. Map the equivalents instead of invalidating the
# card; AGY-only internal helpers have no OpenCode counterpart and are dropped.
AGY_TO_OPENCODE_TOOL_NAMES = {
    "view_file": "read",
    "write_to_file": "edit",
    "replace_file_content": "edit",
    "search_web": "websearch",
    "run_command": "shell",
    "ask_question": "question",
    "generate_image": "generate_image",
    "invoke_subagent": "subagent",
}
AGY_ONLY_TOOL_NAMES = frozenset(tool.name for tool in ACP_TOOLS) - frozenset(AGY_TO_OPENCODE_TOOL_NAMES)


def normalize_opencode_tools(tools: list[str] | None) -> list[str] | None:
    """Validate exact OpenCode action names and canonicalize an optional allowlist.

    Legacy AGY names on an opencode card are mapped to their OpenCode
    equivalents (and AGY-only helpers dropped) so pre-existing cards keep
    loading; genuinely unknown names still raise.
    """
    if tools is None:
        return None
    unknown = set(tools) - OPENCODE_TOOL_NAMES - frozenset(AGY_TO_OPENCODE_TOOL_NAMES) - AGY_ONLY_TOOL_NAMES
    if unknown:
        raise ValueError(f"Unknown OpenCode tools: {', '.join(sorted(unknown))}.")
    mapped = {AGY_TO_OPENCODE_TOOL_NAMES.get(name, name) for name in tools} - AGY_ONLY_TOOL_NAMES
    return sorted(mapped & OPENCODE_TOOL_NAMES)


def effective_opencode_tools(tools: list[str] | None) -> list[str]:
    """Resolve the card default for OpenCode native tools."""
    selected = normalize_opencode_tools(tools)
    return sorted(OPENCODE_DEFAULT_TOOL_NAMES if selected is None else set(selected))


def opencode_native_tools_payload() -> list[dict]:
    return [asdict(tool) for tool in OPENCODE_TOOLS]
