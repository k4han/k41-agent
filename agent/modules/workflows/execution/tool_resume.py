"""Restore interrupted tools without changing checkpointed task positions."""

from dataclasses import dataclass

from langchain_core.runnables import RunnableConfig
from langgraph._internal._constants import CONFIG_KEY_RESUMING, NS_SEP
from langgraph.checkpoint.serde.types import INTERRUPT
from langgraph.constants import CONFIG_KEY_CHECKPOINTER
from langgraph.func import task
from langgraph.runtime import Runtime

from agent.modules.tools import (
    ASK_USER_INTERRUPT_TYPE,
    ASK_USER_TOOL_NAME,
    PLAN_MODE_TOOL_NAME,
    PLAN_REVIEW_INTERRUPT_TYPE,
    get_tool_by_name,
)


@dataclass
class ToolResume:
    calls: list
    targets: dict
    pending_controls: dict
    cancel_reason: str
    elapsed: float

    async def bind_targets(self, tools, config):
        if not self.cancel_reason:
            self.targets.update(await _resumed_browser_handoff_targets(self.calls, tools, config))
        if self.targets:
            self.calls = [
                {**call, "name": self.targets[call["id"]].name, "args": call["args"].get("arguments", {})}
                if call["id"] in self.targets and call["name"] == "execute_tool" else call
                for call in self.calls
            ]


async def _pending_interrupts(
    config: RunnableConfig, runtime: Runtime, control_calls: dict, timed: bool,
) -> tuple[dict[str, str | None], float]:
    configurable = config.get("configurable", {})
    pending_ids = configurable.get("pending_control_tool_call_ids") or ()
    planners = configurable.get("pending_plan_agents", {})
    pending = {call_id: planners.get(call_id) for call_id in pending_ids}
    # Permission interrupts can occur before the first execution task.
    needs_elapsed = timed and configurable.get(CONFIG_KEY_RESUMING)
    needs_controls = control_calls and not pending
    if not needs_elapsed and not needs_controls:
        return pending, 0

    # Direct graph resumes and retries can omit the runner's list of pending IDs.
    # Read the interrupt writes for this node in the checkpoint it is replaying.
    checkpointer = configurable.get(CONFIG_KEY_CHECKPOINTER)
    execution = getattr(runtime, "execution_info", None)
    if checkpointer is None or execution is None or not execution.thread_id or not execution.checkpoint_id:
        return pending, 0
    saved = await checkpointer.aget_tuple({"configurable": {
        "thread_id": execution.thread_id,
        "checkpoint_id": execution.checkpoint_id,
        "checkpoint_ns": execution.checkpoint_ns.rpartition(NS_SEP)[0],
    }})
    pending_writes = saved.pending_writes if saved else None
    values = [
        item.value
        for task_id, channel, interrupts in pending_writes or ()
        if task_id == execution.task_id and channel == INTERRUPT
        for item in interrupts if isinstance(item.value, dict)
    ]
    if not pending:
        pending = {
            value["tool_call_id"]: value.get("planner_agent") or (saved.metadata or {}).get("k41_run_agent_name")
            for value in values
            if value.get("type") in (PLAN_REVIEW_INTERRUPT_TYPE, ASK_USER_INTERRUPT_TYPE)
            and value.get("tool_call_id")
        }
    return pending, max((value.get("tool_elapsed", 0) for value in values), default=0)


def _call_target_name(call):
    return call["args"].get("tool_name") if call["name"] == "execute_tool" else call["name"]


async def _resumed_browser_handoff_targets(calls, tools, config):
    """Restore only calls with a recorded handoff, including old dispatches."""
    has_browser_handoff = any(tool.name == "browser_handoff" for tool in tools)
    calls = [
        call for call in calls if _call_target_name(call) == "browser_handoff"
        and (not has_browser_handoff or call["name"] == "execute_tool")
        and call.get("id")
    ]
    if not calls:
        return {}
    from agent.bootstrap.container import require_active_container

    container = require_active_container()
    thread_id = config.get("configurable", {}).get("thread_id")
    if not container.persistence_ready or not thread_id:
        return {}
    pending_tool = get_tool_by_name("browser_handoff")
    if pending_tool is None:
        return {}
    browser = container.browser_service
    targets = {}
    for call in calls:
        prior = await browser.repository.invocation(browser.canonical(thread_id), call["id"])
        if prior is not None and prior.status in {"handoff", "expired", "completed"}:
            targets[call["id"]] = pending_tool
    return targets


async def restore_tool_calls(calls, config, runtime, agent_name, allowed_tool_names, *, timed) -> ToolResume:
    """Only the reviewed plan may cross to another agent on approval."""
    control_calls = {}
    for call in calls:
        name = _call_target_name(call)
        if name in (PLAN_MODE_TOOL_NAME, ASK_USER_TOOL_NAME):
            control_calls[call.get("id")] = name
    dispatched_plan_ids = {
        call.get("id") for call in calls
        if call["name"] == "execute_tool" and control_calls.get(call.get("id")) == PLAN_MODE_TOOL_NAME
    }
    dispatch_planner = agent_name
    if dispatched_plan_ids:
        # Keep this as the first LangGraph task for dispatched plans. Its position
        # and the execution task positions below are part of existing checkpoints.
        @task
        async def plan_dispatch_scope(name, allowed_names):
            return name, allowed_names

        dispatch_planner, _ = await plan_dispatch_scope(agent_name, allowed_tool_names)

    pending, elapsed = await _pending_interrupts(config, runtime, control_calls, timed)
    # Older direct calls have no scope task. When neither the interrupt nor the
    # checkpoint identifies the planner, do not replay unconfirmed siblings.
    plan_handoff = any(
        (dispatch_planner if call_id in dispatched_plan_ids else planner) != agent_name
        for call_id, planner in pending.items() if control_calls.get(call_id) == PLAN_MODE_TOOL_NAME
    )
    pending_controls = {}
    for call_id, name in control_calls.items():
        if call_id not in pending or (plan_handoff and name != PLAN_MODE_TOOL_NAME):
            continue
        if pending_tool := get_tool_by_name(name):
            pending_controls[call_id] = pending_tool
    cancel_reason = (
        "This tool call was cancelled because plan approval switched agents." if plan_handoff else ""
    )
    return ToolResume(calls, dict(pending_controls), pending_controls, cancel_reason, elapsed)
