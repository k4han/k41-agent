"""Execute a validated tool batch, preserving durable results across interrupts."""

import asyncio
import logging
from types import SimpleNamespace

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.errors import GraphInterrupt
from langgraph.func import task
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime
from langgraph.types import Command

from agent.modules.tools import (
    ToolResolver,
    coding_authorization_scope,
    permission_execution,
    retain_tool_messages,
)
from agent.modules.tools import get_runtime_context_value as get_context_value
from agent.modules.workflows.execution.loop_guard import TIME_LIMIT, ToolDeadline
from agent.modules.workflows.execution.response_validation import tool_call_error
from agent.modules.workflows.execution.tool_batch import (
    execution_batches,
    prepare_batch,
)
from agent.modules.workflows.execution.tool_resume import restore_tool_calls
from agent.modules.workflows.run_config import WorkflowContext

logger = logging.getLogger(__name__)

MAX_PARALLEL_TOOL_CALLS = 8


def make_tool_node(tools: list[BaseTool]) -> ToolNode:
    """Create a ToolNode from a list of tools."""
    return ToolNode(tools)


async def tool_node(
    state,
    config: RunnableConfig,
    runtime: Runtime[WorkflowContext],
):
    """Resolve the executable tool set at runtime to match llm_node bindings."""
    allowed_tool_names = get_context_value(runtime.context, "allowed_tool_names", None)
    agent_name = get_context_value(runtime.context, "agent_name", "default")
    last = state["messages"][-1] if state.get("messages") else None
    if error := tool_call_error(last):
        # A legacy checkpoint may already contain an unaddressable batch.
        return {"messages": [AIMessage(id=last.id, content=f"Tool execution stopped: {error}")]}
    calls = getattr(last, "tool_calls", [])
    progress = state.get("loop_progress", {})
    if not progress.get("timeout"):
        return await _run_tools(state, config, runtime, calls, agent_name, allowed_tool_names)

    timer = ToolDeadline(progress)
    try:
        result = await _run_tools(state, config, runtime, calls, agent_name, allowed_tool_names, timer)
    except GraphInterrupt as exc:
        # The node cannot commit state until it resumes. Save active time with
        # its interrupt even if no tool has returned a checkpointed result yet.
        elapsed = timer.elapsed
        for pending in exc.args[0]:
            if isinstance(pending.value, dict):
                pending.value = {**pending.value, "tool_elapsed": elapsed}
        raise
    update = {"loop_progress": {**progress, "elapsed": timer.elapsed}}
    if isinstance(result, list):
        result.append(Command(update=update))
    else:
        result.update(update)
    return result


def _timeout_result(call):
    return ToolMessage(
        content=f"{TIME_LIMIT} No confirmed result. Check for changes before retrying.",
        name=call["name"], tool_call_id=call["id"], status="error",
    )


async def _run_tools(state, config, runtime, calls, agent_name, allowed_tool_names, timer=None):
    # Fall back to "default" like llm_node so bindings and execution agree
    # when the requested agent was deleted or renamed mid-run.
    try:
        from agent.modules.agents import get_catalog_service

        if get_catalog_service().get_agent(agent_name) is None:
            logger.warning("Unknown agent '%s'; falling back to 'default'.", agent_name)
            agent_name = "default"
    except Exception:
        logger.debug("Could not check the agent catalog before tool resolution", exc_info=True)

    workspace = get_context_value(runtime.context, "workspace", None)
    if workspace is None:
        workspace = get_context_value(runtime.context, "working_dir", None)
    from agent.modules.workflows.decision_context import bind_decision_context_tool
    original_active = state.get("active_skills", {})
    state = {**state, "active_skills": dict(original_active)}
    next_config = {**config, "configurable": dict(config.get("configurable", {}))}
    planned = []
    tools = []
    with coding_authorization_scope():
        if calls:
            next_config["configurable"]["coding_message_id"] = str(getattr(state["messages"][-1], "id", "") or "")
        preflight = asyncio.timeout_at(timer.deadline if timer is not None else None)
        try:
            async with preflight:
                batch = await restore_tool_calls(
                    calls, config, runtime, agent_name, allowed_tool_names, timed=timer is not None,
                )
                if timer is not None and batch.elapsed:
                    timer.previous = max(timer.previous, batch.elapsed)
                    preflight.reschedule(timer.deadline)
                run_tools = await ToolResolver().resolve_for_run(
                    agent_name, workspace=workspace, config=config, override_tool_names=allowed_tool_names,
                )
                tools = run_tools.direct = bind_decision_context_tool(run_tools.direct, state)
                await batch.bind_targets(tools, config)
                if calls and not batch.cancel_reason:
                    planned, error = await prepare_batch(batch, run_tools, state, next_config, runtime.context)
                    if error is not None:
                        return error
                # Preparation can cancel siblings if access changed during review.
                if batch.cancel_reason:
                    planned = [(call, None) for call in batch.calls]
        except TimeoutError:
            if not preflight.expired():
                raise
            # Replay the same task positions to recover committed results.
            # Only uncached tasks enter invoke_tool and receive a timeout.
            planned = [(call, None) for call in calls]

        async def invoke_tool(call):
            if preflight.expired():
                return {"messages": [_timeout_result(call)]}
            # Each completed call has a durable result. Later interrupts replay only
            # their own call, including business interrupts such as ask_user.
            target = batch.targets.get(call["id"])
            if batch.cancel_reason and target is None:
                return {"messages": [ToolMessage(
                    content=batch.cancel_reason,
                    name=call["name"], tool_call_id=call["id"], status="error",
                )]}
            single = {**state, "messages": [*state["messages"][:-1],
                      state["messages"][-1].model_copy(update={"tool_calls": [call]})]}
            from langgraph.config import get_config
            task_config = get_config()
            task_config = {**task_config, "configurable": {
                **task_config.get("configurable", {}),
                "coding_message_id": next_config["configurable"].get("coding_message_id", ""),
            }}
            with permission_execution():
                available = tools
                if target is not None:
                    available = [item for item in tools if item.name != target.name] + [target]
                deadline = timer.deadline if timer is not None else None
                if deadline is not None and asyncio.get_running_loop().time() >= deadline:
                    return {"messages": [_timeout_result(call)]}
                timeout = asyncio.timeout_at(deadline)
                try:
                    async with timeout:
                        return await ToolNode(available).ainvoke(single, config=task_config, runtime=runtime)
                except TimeoutError:
                    if not timeout.expired():
                        raise
                    return {"messages": [_timeout_result(call)]}

        @task
        async def execute_tool_call(call):
            value = await invoke_tool(call)
            return timer.checkpoint(call["id"], value) if timer is not None else value

        result = []
        for group in execution_batches(planned, MAX_PARALLEL_TOOL_CALLS):
            # Keep task positions stable on replay, including completed siblings
            # and siblings cancelled after a handoff or a policy change.
            values = await asyncio.gather(*(execute_tool_call(call) for call in group))
            for call, value in zip(group, values, strict=True):
                if timer is not None:
                    value = timer.restore(call["id"], value)
                parts = value if isinstance(value, list) else [value]
                result.extend(parts)
        if not calls and not preflight.expired():
            result = await ToolNode(tools).ainvoke(state, config=next_config, runtime=runtime)
        elif all(isinstance(part, dict) for part in result):
            result = {"messages": [message for part in result for message in part.get("messages", [])]}
        else:
            result = [Command(update=part) if isinstance(part, dict) else part for part in result]

    from agent.modules.skills import skill_events

    def messages_in(value):
        if isinstance(value, Command):
            return messages_in(value.update)
        if isinstance(value, dict):
            return value.get("messages", [])
        if isinstance(value, list):
            return [message for item in value for message in messages_in(item)]
        return []

    active = skill_events(messages_in(result), state.get("active_skills", {}))
    if active != original_active:
        if isinstance(result, dict):
            result["active_skills"] = active
        elif isinstance(result, list):
            result.append(Command(update={"active_skills": active}))
    from agent.modules.agent_runtime import annotate_delegation_results
    result = await annotate_delegation_results(result, str(next_config.get("configurable", {}).get("thread_id") or ""))
    return await retain_tool_messages(result, SimpleNamespace(context=runtime.context, config=next_config))
