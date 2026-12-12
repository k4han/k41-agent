"""Resolve dispatch targets and authorize concrete calls before execution."""

from agent.modules.tools.permissions.batch import authorize_calls
from agent.modules.tools.policy import DISCOVERY_TOOL_NAMES
from agent.modules.tools.resolver import RunTools, ToolResolver
from agent.modules.tools.result import ToolError, ToolErrorCode


def select_tool_calls(tools, calls, targets):
    by_name = {tool.name: tool for tool in tools}
    return [(call, targets.get(call.get("id"), by_name.get(call["name"]))) for call in calls]


async def prepare_tool_calls(planned, runtime, *, describe):
    from agent.modules.tools.builtin.file.adapter import prepare_coding_calls

    standard = []
    coding = []
    for call, tool in planned:
        if tool is not None:
            group = coding if getattr(tool, "coding_definition", None) is not None else standard
            group.append((call, tool))
    # Keep the order of permission interrupts compatible with existing checkpoints.
    await authorize_calls(standard, runtime, describe=describe)
    return await prepare_coding_calls(coding, runtime)


def validate_tool_call_ids(calls) -> None:
    """Require one addressable result per call, including direct and restored calls."""
    seen = set()
    for call in calls:
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id.strip() or call_id in seen:
            raise ToolError(
                ToolErrorCode.INVALID_INPUT, "Each tool call needs a distinct, nonempty ID."
            )
        seen.add(call_id)


def resolve_dispatched_calls(calls, tools, workspace=None, config=None, *, restored_ids=frozenset()):
    """Translate wrapper calls without making their targets directly callable."""
    validate_tool_call_ids(calls)
    if not any(call["name"] == "execute_tool" for call in calls):
        return calls, {}
    from agent.modules.tools.builtin.discovery.tools import ExecuteToolInput

    selection = tools if isinstance(tools, RunTools) else ToolResolver().for_run(tools, workspace, config or {})
    direct = {item.name: item for item in selection.direct}
    catalog = selection.catalog
    if catalog is None or "execute_tool" not in direct:
        raise ToolError(
            ToolErrorCode.PERMISSION_DENIED, "Tool dispatch is disabled for this agent."
        )
    deferred = selection.deferred
    effective = []
    targets = {}
    for call in calls:
        if call["name"] != "execute_tool":
            if call["name"] not in direct and call["id"] not in restored_ids:
                raise ToolError(
                    ToolErrorCode.PERMISSION_DENIED,
                    f"Tool '{call['name']}' is unavailable for direct calls.",
                )
            effective.append(call)
            continue
        request = ExecuteToolInput.model_validate(call["args"])
        name = request.tool_name
        if name in DISCOVERY_TOOL_NAMES:
            raise ToolError(
                ToolErrorCode.INVALID_INPUT,
                "Discovery tools cannot be dispatched recursively.",
            )
        if name in deferred:
            target = catalog.materialize(name)
        elif name in direct and name in catalog.preloaded:
            target = direct[name]
        else:
            raise ToolError(
                ToolErrorCode.PERMISSION_DENIED,
                f"Tool '{name}' is unavailable to this agent.",
            )
        targets[call["id"]] = target
        effective.append({**call, "name": name, "args": request.arguments})
    return effective, targets
