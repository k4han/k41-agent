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
from agent.modules.workflows.decision_context import bind_decision_context_tool, restore_legacy_decision_context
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


async def llm_node(state, config: RunnableConfig, runtime: Runtime[WorkflowContext]):
    """Dynamic node: reads agent_name from context, resolves full config at runtime."""
    from agent.modules.agents import get_catalog_service
    from agent.modules.agent_runtime import active_async_subagent_service

    notification_updates = {}
    subagents = active_async_subagent_service()
    if subagents is not None:
        notification_updates = await subagents.model_updates(state, config)
        if notification_updates:
            state = {**state, **notification_updates,
                     "messages": [*state["messages"], *notification_updates["messages"]]}

    ctx = runtime.context
    agent_name = ctx.get_agent_name()
    working_dir = ctx.get_working_dir()
    workspace = ctx.get_workspace()

    # Load agent config from catalog
    catalog = get_catalog_service()
    agent_config = catalog.get_agent(agent_name)

    # Fallback to "default" agent if the requested agent is not found.
    # The builtin default is always guaranteed to exist after catalog.load().
    # Fall back the full resolution (provider/model/tools) so an unknown
    # agent behaves like default instead of running with no tools.
    if agent_config is None:
        logger.warning("Unknown agent '%s'; falling back to 'default'.", agent_name)
        agent_name = "default"
        agent_config = catalog.get_agent("default")

    # config is guaranteed non-None at this point (builtin default always present).
    provider = ctx.get_provider() or agent_config.provider
    model = ctx.get_model() or agent_config.model or None
    system_prompt_template = agent_config.system_prompt

    # Override tools if specified in context (for sub-agent calls)
    ctx_tool_names = ctx.get_allowed_tool_names()

    run_tools = await ToolResolver().resolve_for_run(
        agent_name,
        workspace=workspace,
        config=config,
        override_tool_names=ctx_tool_names,
    )
    tools = bind_decision_context_tool(run_tools.direct, state)
    deferred = run_tools.deferred

    thread_id = get_thread_id(config)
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
            system_prompt_template=system_prompt_template,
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

    from agent.modules.skills import active_context, skill_commands

    pool_tools = tools
    skill_tools = [*tools, deferred["skill"]] if "skill" in deferred else tools
    initial_trim_applied = getattr(ctx, "channel_trim_applied", False)
    queue_turn = getattr(ctx, "chat_queue_turn", None)
    insertions = []
    model_state = state
    history_context = None

    async def prepare_history():
        nonlocal model_state, history_context
        added = await queue_turn.take_insertions(thread_id, workspace) if queue_turn is not None else []
        if added:
            insertions.extend(added)
            model_state = {**state, "messages": [*state["messages"], *insertions]}
        if history_context is None or added:
            history = model_state["messages"]
            active_skills = model_state.get("active_skills", {})
            processed_skill_messages = model_state.get("processed_skill_messages", [])
            try:
                command_groups = [skill_commands(state["messages"])]
                command_groups.extend(skill_commands((message,)) for message in insertions)
                if active_skills or any(commands for commands, _ in command_groups):
                    history, active_skills, processed_skill_messages = await active_context(
                        model_state, workspace=workspace, thread_id=thread_id or "", agent_name=agent_name,
                        names=ctx.get_allowed_skill_names(), tools=skill_tools, command_groups=command_groups,
                    )
            except (PermissionError, FileNotFoundError, ValueError) as exc:
                return {
                    "messages": [*insertions, AIMessage(content=f"Unable to use the requested skill: {exc}")],
                    "active_skills": active_skills if any(tool.name == "skill" for tool in skill_tools) else {},
                }
            history, decision_updates = await restore_legacy_decision_context(model_state, history, working_dir)
            history_context = history, active_skills, processed_skill_messages, decision_updates
        return None

    skill_error = await prepare_history()
    if skill_error is not None:
        return skill_error
    resolved = get_resolved_chat_model(provider_name=provider, model=model, disable_retries=True)

    def emit_retry(retry: int, max_retries: int, delay: float, reason: str) -> None:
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

    async def attempt(resolved):
        skill_error = await prepare_history()
        if skill_error is not None:
            return skill_error
        history, active_skills, processed_skill_messages, decision_updates = history_context
        tools = pool_tools
        ctx.channel_trim_applied = initial_trim_applied
        system = SystemMessage(content=system_prompt)
        tools = bind_tool_catalogs(tools, prompt_sections, keep_skill=True)
        history, history_updates = await prepare_model_context(
            history, system=system, tools=tools, context=ctx,
            agent_config=agent_config, resolved=resolved, config=config, active_skills=active_skills,
            **({"retain_from_id": insertions[0].id} if insertions else {}),
        )
        if not history_updates and history is not model_state["messages"]:
            from langchain_core.messages import RemoveMessage
            from langgraph.graph.message import REMOVE_ALL_MESSAGES
            history_updates = [RemoveMessage(id=REMOVE_ALL_MESSAGES), *history]
        messages: list[BaseMessage] = await asyncio.to_thread(normalize_messages_for_chat_model, [system, *history])
        context_breakdown = await asyncio.to_thread(
            estimate_context_breakdown, messages, tools=tools, prompt_sections=prompt_sections,
        )
        context_prompt_breakdown = await asyncio.to_thread(
            estimate_context_breakdown, [system], tools=tools, prompt_sections=prompt_sections,
        )
        model_kwargs = get_workflow_reasoning_effort_kwargs(ctx, agent_config, resolved)
        llm = resolved.model.bind_tools(tools, **model_kwargs)
        response = await invoke_chat_model(
            llm,
            messages,
            on_retry=emit_retry,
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
        emit_reported_context_usage(response, resolved=resolved, config=config, context_breakdown=context_breakdown)
        messages_to_save = history_updates or [*notification_updates.get("messages", []), *insertions]
        updates = {"messages": [*messages_to_save, response]}
        updates.update(decision_updates)
        if notification_updates:
            updates.update(async_tasks=notification_updates["async_tasks"],
                           async_event_cursors=notification_updates["async_event_cursors"])
        if active_skills or state.get("active_skills") or processed_skill_messages:
            updates.update(active_skills=active_skills, processed_skill_messages=processed_skill_messages)
        return updates

    return await execute_model_call(resolved, attempt, on_retry=emit_retry)
