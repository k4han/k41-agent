"""Dynamic LLM node — resolves model, system prompt, and tools from agent config at runtime."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer

from agent.modules.providers import (
    DEFAULT_CONTEXT_WINDOW,
    execute_model_call,
    get_resolved_chat_model,
    invoke_chat_model,
    model_response_reserve,
)
from agent.modules.workflows.model_effort import get_workflow_reasoning_effort_kwargs
from agent.modules.usage import estimate_context_breakdown, with_usage_tracking
from agent.modules.prompt_variables import get_runtime_prompt_variable_values
from agent.modules.workflows.message_history import normalize_messages_for_chat_model
from agent.modules.workflows.model_context import emit_reported_context_usage, prepare_model_context
from agent.modules.workflows.decision_context import bind_decision_context_tool
from agent.modules.workflows.execution.loop_guard import LoopGuard, TIME_LIMIT, TOKEN_LIMIT, TokenLimitExceeded
from agent.modules.workflows.execution.model_request import ModelHistory
from agent.modules.workflows.execution.response_validation import tool_call_error
from agent.shared.infrastructure.parsing import extract_final_text_content, extract_message_model_name
from agent.modules.workflows.prompt_builders import (
    build_llm_system_prompt,
    get_run_project_instructions,
    git_commit_attribution_context,
    prompt_tool_names,
)
from agent.modules.workflows.system_prompt_cache import (
    build_system_prompt_cache_key,
    get_cached_system_prompt,
    store_system_prompt,
)
from agent.modules.tools import ToolResolver
from agent.modules.tools import bind_tool_catalogs
from agent.modules.tools import get_thread_id

if TYPE_CHECKING:
    from langgraph.runtime import Runtime
    from agent.modules.workflows.run_config import (
        WorkflowContext,
    )

logger = logging.getLogger(__name__)


async def _system_prompt(ctx, agent_name, agent_config, catalog, tools, deferred, thread_id):
    working_dir = ctx.get_working_dir()
    workspace = ctx.get_workspace()
    from agent.modules.skills import get_repository_skill_dir

    try:
        repository_skill_dir = get_repository_skill_dir()
    except ValueError as exc:
        logger.debug("Invalid repository skill dir: %s", exc)
        repository_skill_dir = ""
    cache_key = build_system_prompt_cache_key(
        agent_name=agent_name,
        working_dir=working_dir,
        workspace_label=workspace.display_label(),
        tool_names=prompt_tool_names(tools, deferred=deferred),
        allowed_skill_names=ctx.get_allowed_skill_names(),
        thread_id=thread_id,
        workspace=workspace,
        repository_skill_dir=repository_skill_dir,
    )
    prompt_sections: dict[str, str] = {}
    system_prompt = get_cached_system_prompt(cache_key, sections=prompt_sections)

    if system_prompt is None:
        prompt_variables = await get_runtime_prompt_variable_values(workspace, thread_id=thread_id or "")
        skills_catalog_xml = None
        if any(getattr(tool, "name", "") == "skill" for tool in tools):
            from agent.modules.skills import get_effective_skills_catalog_xml

            skills_catalog_xml = await get_effective_skills_catalog_xml(
                allowed_names=ctx.get_allowed_skill_names(),
                workspace=workspace,
                repository_dir=repository_skill_dir,
                thread_id=thread_id,
            )
        system_prompt = build_llm_system_prompt(
            system_prompt_template=agent_config.system_prompt,
            working_dir=prompt_variables.get("working_dir", working_dir),
            workspace=workspace.display_label(),
            agent_name=agent_name,
            tools=tools,
            deferred_tool_names=deferred,
            catalog=catalog,
            prompt_variables=prompt_variables,
            skills_catalog_xml=skills_catalog_xml,
            scratchpad_path=".k41-agent/scratchpad/",
            sections=prompt_sections,
        )
        store_system_prompt(cache_key, system_prompt, sections=prompt_sections)

    from agent.modules.projects import project_secret_context
    system_prompt += await get_run_project_instructions(ctx, thread_id=thread_id)
    system_prompt += await project_secret_context(workspace, thread_id=thread_id or "")
    system_prompt += git_commit_attribution_context(tools, deferred=deferred)
    return system_prompt, prompt_sections


def _emit_retry(retry: int, max_retries: int, delay: float, reason: str) -> None:
    try:
        writer = get_stream_writer()
    except RuntimeError:
        return
    writer({
        "type": "model_retry",
        "retry": retry,
        "max_retries": max_retries,
        "delay_seconds": delay,
        "reason": reason,
    })


async def llm_node(state, config: RunnableConfig, runtime: Runtime[WorkflowContext]):
    """Bound a complete model step, including pool retries, to the turn budget."""
    guard = LoopGuard.start(state)
    remaining = guard.remaining_time()
    if remaining is not None and remaining <= 0:
        return {"messages": [AIMessage(content=TIME_LIMIT)], "loop_progress": {}}
    timer = asyncio.timeout(remaining)
    try:
        async with timer:
            updates = await _run_model(state, config, runtime.context, guard)
    except TimeoutError:
        if not timer.expired():
            raise
        from agent.modules.workflows.execution.response_validation import complete_tool_history
        from langchain_core.messages import RemoveMessage
        from langgraph.graph.message import REMOVE_ALL_MESSAGES

        history = complete_tool_history(state["messages"])
        prefix = [] if history is state["messages"] else [RemoveMessage(id=REMOVE_ALL_MESSAGES), *history]
        updates = {"messages": [*prefix, AIMessage(content=TIME_LIMIT)]}
    if state.get("loop_progress"):
        updates.setdefault("loop_progress", {})
    return updates


async def _run_model(state, config, ctx, guard):
    from agent.modules.agents import get_catalog_service
    from agent.modules.agent_runtime import active_async_subagent_service

    subagents = active_async_subagent_service()
    notifications = await subagents.model_updates(state, config) if subagents is not None else {}
    agent_name = ctx.get_agent_name()
    catalog = get_catalog_service()
    agent_config = catalog.get_agent(agent_name)
    if agent_config is None:
        logger.warning("Unknown agent '%s'; falling back to 'default'.", agent_name)
        agent_name = "default"
        agent_config = catalog.get_agent(agent_name)

    run_tools = await ToolResolver().resolve_for_run(
        agent_name, workspace=ctx.get_workspace(), config=config, override_tool_names=ctx.get_allowed_tool_names(),
    )
    tools = bind_decision_context_tool(run_tools.direct, state)
    deferred = run_tools.deferred
    thread_id = get_thread_id(config)
    skill_tools = [*tools, deferred["skill"]] if "skill" in deferred else tools
    inputs = ModelHistory(state, notifications, ctx, thread_id, agent_name, skill_tools)
    if error := await inputs.prepare():
        return error
    if guard.tokens_exhausted():
        return inputs.commit(AIMessage(content=TOKEN_LIMIT))

    summary_reason = guard.summary_reason()
    if summary_reason:
        tools, deferred = [], {}
    system_prompt, prompt_sections = await _system_prompt(
        ctx, agent_name, agent_config, catalog, tools, deferred, thread_id,
    )
    if summary_reason:
        system_prompt += (
            f"\n\n{summary_reason} No more tools are available this turn. "
            "Summarize completed work and explain the limit and any unfinished steps."
        )
    resolved = get_resolved_chat_model(
        provider_name=ctx.get_provider() or agent_config.provider, model=ctx.get_model() or agent_config.model or None,
        disable_retries=True,
    )
    initial_trim = getattr(ctx, "channel_trim_applied", False)
    correction = ""

    async def attempt(resolved):
        nonlocal correction
        if error := await inputs.prepare():
            return error
        bound_tools = bind_tool_catalogs(tools, prompt_sections, keep_skill=True)
        model_kwargs = get_workflow_reasoning_effort_kwargs(ctx, agent_config, resolved)
        model = resolved.model.bind_tools(bound_tools, **model_kwargs)
        # One correction for the whole node, even when a pool changes members.
        for _ in range(2):
            ctx.channel_trim_applied = initial_trim
            system = SystemMessage(content=system_prompt + correction)
            history, history_updates = await prepare_model_context(
                inputs.history, system=system, tools=bound_tools, context=ctx,
                agent_config=agent_config, resolved=resolved, config=config, active_skills=inputs.active_skills,
                token_budget=guard if guard.max_tokens else None,
                **({"retain_from_id": inputs.insertions[0].id} if inputs.insertions else {}),
            )
            response = await _invoke(
                model, resolved, agent_name, config, system, history, bound_tools, prompt_sections, guard,
            )
            error = tool_call_error(response)
            if (correction or summary_reason) and not error and not getattr(response, "tool_calls", None):
                if not extract_final_text_content(response.content):
                    reason = summary_reason or "The model could not correct the malformed tool call."
                    return inputs.commit(AIMessage(content=reason))
            if not error:
                response, progress = guard.finish(response, summary_reason)
                updates = inputs.commit(response, history_updates)
                if progress:
                    updates["loop_progress"] = progress
                return updates
            if correction or summary_reason or guard.tokens_exhausted():
                return inputs.commit(AIMessage(content=f"Tool execution stopped: {error} No tools were run in this batch."))
            correction = f"\n\n{error} The previous batch was rejected. Reissue the complete corrected response."
            _emit_retry(1, 1, 0, "invalid_tool_calls")

    try:
        return await execute_model_call(resolved, attempt, on_retry=_emit_retry)
    except TokenLimitExceeded:
        return inputs.commit(AIMessage(content=TOKEN_LIMIT))


async def _invoke(model, resolved, agent_name, config, system, history, tools, prompt_sections, guard):
    messages: list[BaseMessage] = await asyncio.to_thread(normalize_messages_for_chat_model, [system, *history])
    context_breakdown = await asyncio.to_thread(
        estimate_context_breakdown, messages, tools=tools, prompt_sections=prompt_sections,
    )
    context_prompt_breakdown = await asyncio.to_thread(
        estimate_context_breakdown, [system], tools=tools, prompt_sections=prompt_sections,
    )
    estimated_input = sum(context_breakdown.values())
    if guard.tokens_exhausted(estimated_input):
        return AIMessage(content=TOKEN_LIMIT)
    response = await invoke_chat_model(
        model,
        messages,
        on_retry=_emit_retry,
        config=with_usage_tracking(
            config,
            agent_name=agent_name,
            provider_name=resolved.provider_name,
            model_name=resolved.model_name,
            call_kind="agent",
            context_breakdown=context_breakdown,
            context_prompt_breakdown=context_prompt_breakdown,
            context_window=getattr(resolved, "context_window", DEFAULT_CONTEXT_WINDOW),
            reserved_tokens=model_response_reserve(resolved),
        ),
    )
    if not extract_message_model_name(response):
        response.response_metadata["model_name"] = resolved.model_name
    emit_reported_context_usage(response, resolved=resolved, config=config, context_breakdown=context_breakdown)
    guard.record_usage(response, estimated_input)
    return response
