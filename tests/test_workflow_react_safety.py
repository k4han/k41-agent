"""Exercise the real ReAct graph with deterministic model responses and tool effects."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from agent.modules.agent_runtime.runner import _allow_pending_control_resume
from agent.modules.agents import AgentConfig
from agent.modules.conversations import is_valid_message_sequence
from agent.modules.tools import RiskLevel, ToolError, execution
from agent.modules.tools.builtin.utility.plan_mode import request_plan_review
from agent.modules.workflows.execution import loop_guard
from agent.modules.workflows.execution.response_validation import complete_tool_history
from agent.modules.workflows.graphs.react_agent import build_react_graph
from agent.modules.workflows.nodes import llm
from agent.modules.workflows.registry import GraphRegistry
from agent.modules.workflows.run_config import make_context


@pytest.mark.parametrize("key", ["workflow.max_repeated_failures", "workflow.max_tool_calls",
                                 "workflow.max_tokens", "workflow.timeout_seconds"])
def test_loop_settings_accept_only_nonnegative_integers(key):
    from agent.delivery.http.dashboard.routes.helpers.settings import (
        normalize_setting_value,
    )
    from agent.shared.config.constants import is_database_runtime_key, is_runtime_key

    assert is_database_runtime_key(key) and is_runtime_key(key)
    for value in [0, 1, 100]:
        assert normalize_setting_value(key, value) == value
    for value in [-1, 1.2, False, "invalid"]:
        with pytest.raises(HTTPException):
            normalize_setting_value(key, value)


def call(identifier, value="ok"):
    return {"name": "probe", "id": identifier, "args": {"value": value}}


def batch(*calls, **kwargs):
    return AIMessage(content="", tool_calls=list(calls), **kwargs)


@pytest.fixture
def react(monkeypatch, tmp_path, isolated_container):
    inputs, bindings, responses, effects = [], [], [], []
    limits = {}

    @tool
    async def probe(value: str) -> str:
        """Record each attempted operation."""
        effects.append(value)
        if value == "crash":
            raise RuntimeError("tool crashed")
        if value == "wait":
            await asyncio.Event().wait()
        if value == "slow":
            await asyncio.sleep(0.65)
        return value

    probe.metadata = {"permission_risk": RiskLevel.SAFE}

    class Model:
        def bind_tools(self, tools, **kwargs):
            bindings.append([item.name for item in tools])
            return self

        async def ainvoke(self, messages, config):
            inputs.append(messages)
            response = responses.pop(0)
            if response == "wait":
                await asyncio.Event().wait()
            return response

    cards = {name: AgentConfig(name=name, graph_type="react_agent", tools=[], provider="test")
             for name in ("planner", "worker", "default")}

    async def resolve(self, name, **kwargs):
        return [probe, request_plan_review] if name == "planner" else [probe]

    monkeypatch.setattr(loop_guard, "get_config_service", lambda: SimpleNamespace(get_int=limits.get))
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: SimpleNamespace(get_agent=cards.get))
    monkeypatch.setattr(llm, "get_resolved_chat_model", lambda **kwargs: SimpleNamespace(
        model=Model(), provider_name="test", provider_type="openai_compatible", model_name="demo",
    ))
    monkeypatch.setattr(llm, "get_runtime_prompt_variable_values", AsyncMock(return_value={}))
    monkeypatch.setattr(llm, "build_llm_system_prompt", lambda **kwargs: "system")
    monkeypatch.setattr(llm.ToolResolver, "aresolve_for_agent", resolve)
    monkeypatch.setattr(GraphRegistry, "_graphs", {})
    monkeypatch.setattr(GraphRegistry, "_descriptions", {})
    monkeypatch.setattr(GraphRegistry, "_routeable", set())
    build_react_graph(InMemorySaver())
    graph = GraphRegistry.get("react_agent")
    config = {"configurable": {"thread_id": "api_react", "approval_supported": True}}

    async def run(*replies, text="start", agent="default", resume=None, workflow="react_agent"):
        responses.extend(replies)
        data = Command(resume=resume) if resume else {"messages": [HumanMessage(content=text)]}
        context = make_context(working_dir=str(tmp_path), agent_name=agent)
        return await GraphRegistry.get(workflow).ainvoke(data, config, context=context)

    return SimpleNamespace(run=run, graph=graph, config=config, inputs=inputs,
                           bindings=bindings, effects=effects, limits=limits)


@pytest.mark.asyncio
async def test_checkpoint_keeps_reported_model_and_falls_back_to_resolved_model(react):
    await react.run(AIMessage(content="Configured model"))
    await react.run(AIMessage(content="Reported model", response_metadata={"model_name": "provider-version"}))
    saved = await react.graph.aget_state(react.config)
    assert [message.response_metadata["model_name"] for message in saved.values["messages"]
            if isinstance(message, AIMessage)] == ["demo", "provider-version"]


@pytest.mark.asyncio
@pytest.mark.parametrize("runner", [False, True])
@pytest.mark.parametrize("switch", [True, False])
async def test_direct_plan_replays_only_eligible_siblings(react, runner, switch):
    react.limits["workflow.timeout_seconds"] = 10
    plan = {"name": "request_plan_review", "id": "p", "args": {"plan": "Review changes"}}
    first = await react.run(batch(call("a", "before"), plan, call("b", "after")), agent="planner")
    pending = first["__interrupt__"][0]
    assert react.effects == ["before"]
    if runner:
        _allow_pending_control_resume(react.config, await react.graph.aget_state(react.config))
    reply = {"action": "approve", "target_agent": "worker"} if switch else {"action": "revise", "feedback": "Clarify"}
    result = await react.run(AIMessage(content="done"), agent="worker" if switch else "planner",
                             resume={pending.id: reply})
    receipts = [msg for msg in result["messages"] if isinstance(msg, ToolMessage)]
    assert [msg.tool_call_id for msg in receipts] == ["a", "p", "b"]
    assert [msg.status for msg in receipts] == ["success", "success", "error" if switch else "success"]
    assert react.effects == (["before"] if switch else ["before", "after"])
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_call_budget_survives_plan_interrupt(react):
    react.limits["workflow.max_tool_calls"] = 1
    plan = {"name": "request_plan_review", "id": "plan", "args": {"plan": "Review changes"}}
    await react.run(batch(plan), agent="planner")
    result = await react.run(AIMessage(content="summary"), agent="worker",
                             resume={"action": "approve", "target_agent": "worker"})
    assert react.bindings[-1] == []
    assert loop_guard.TOOL_LIMIT in react.inputs[-1][0].content
    assert result["loop_progress"] == {}


@pytest.mark.asyncio
async def test_plan_resume_charges_completed_tool_time_once(react):
    await react.run(batch(call("warmup")), AIMessage(content="ready"), agent="planner")
    react.limits["workflow.timeout_seconds"] = 1
    plan = {"name": "request_plan_review", "id": "plan", "args": {"plan": "Review changes"}}
    first = await react.run(batch(call("before", "slow"), plan, call("after", "slow"), call("late", "late")),
                            agent="planner")
    pending, = first["__interrupt__"]
    result = await react.run(AIMessage(content="unexpected"), agent="planner",
                             resume={pending.id: {"action": "revise", "feedback": "Clarify"}})
    receipts = [msg for msg in result["messages"] if isinstance(msg, ToolMessage)]
    assert [msg.status for msg in receipts[-4:]] == ["success", "success", "error", "error"]
    assert react.effects == ["ok", "slow", "slow"]
    assert result["messages"][-1].content == loop_guard.TIME_LIMIT
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_resume_preflight_timeout_preserves_completed_results(react, monkeypatch):
    await react.run(batch(call("warmup")), AIMessage(content="ready"), agent="planner")
    react.limits["workflow.timeout_seconds"] = 1
    plan = {"name": "request_plan_review", "id": "plan", "args": {"plan": "Review changes"}}
    first = await react.run(batch(call("saved", "before"), plan, call("late", "after")), agent="planner")
    pending, = first["__interrupt__"]

    async def stalled_resolver(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(llm.ToolResolver, "resolve_for_run", stalled_resolver)
    async with asyncio.timeout(5):
        result = await react.run(agent="worker", resume={pending.id: {"action": "approve", "target_agent": "worker"}})
    receipts = [msg for msg in result["messages"] if isinstance(msg, ToolMessage)][-3:]
    assert [msg.tool_call_id for msg in receipts] == ["saved", "plan", "late"]
    assert [msg.status for msg in receipts] == ["success", "error", "error"]
    assert receipts[0].content == "before"
    assert react.effects == ["ok", "before"]
    assert result["messages"][-1].content == loop_guard.TIME_LIMIT
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_first_tool_interrupt_charges_preflight_time(react, monkeypatch):
    from agent.modules.workflows.nodes import tool as tool_module

    await react.run(batch(call("warmup")), AIMessage(content="ready"), agent="planner")
    react.limits["workflow.timeout_seconds"] = 1
    plan = {"name": "request_plan_review", "id": "plan", "args": {"plan": "Review changes"}}
    prepare = tool_module.prepare_batch

    async def slow_preparation(*args, **kwargs):
        await asyncio.sleep(0.55)
        return await prepare(*args, **kwargs)

    with monkeypatch.context() as initial:
        initial.setattr(tool_module, "prepare_batch", slow_preparation)
        first = await react.run(batch(plan, call("after", "slow"), call("late", "late")), agent="planner")
    pending, = first["__interrupt__"]
    _allow_pending_control_resume(react.config, await react.graph.aget_state(react.config))
    result = await react.run(AIMessage(content="unexpected"), agent="planner",
                             resume={pending.id: {"action": "revise", "feedback": "Clarify"}})
    receipts = [msg for msg in result["messages"] if isinstance(msg, ToolMessage)][-3:]
    assert [msg.status for msg in receipts] == ["success", "error", "error"]
    assert react.effects == ["ok", "slow"]
    assert result["messages"][-1].content == loop_guard.TIME_LIMIT
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_decision_context_starts_new_budget_after_tool_crash(react, monkeypatch):
    from agent.modules.workflows.graphs.decision_agent import build_decision_agent_graph
    from agent.modules.workflows.nodes import decision

    monkeypatch.setattr(decision, "_resolve_decision_client", lambda **kwargs: SimpleNamespace(provider_type="test"))
    monkeypatch.setattr(decision, "_decide_candidate_files_clef", AsyncMock(return_value=[]))
    build_decision_agent_graph(InMemorySaver())
    react.limits["workflow.max_tool_calls"] = 1
    with pytest.raises(RuntimeError, match="tool crashed"):
        await react.run(batch(call("a", "crash")), workflow="decision_agent")
    result = await react.run(batch(call("b", "next")), AIMessage(content="done"),
                             text="New task", workflow="decision_agent")
    assert react.effects == ["crash", "next"]
    assert react.bindings[-1] == []
    assert result["messages"][-1].content == "done"
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_new_turn_after_tool_exception_closes_abandoned_call_once(react):
    with pytest.raises(RuntimeError, match="tool crashed"):
        await react.run(batch(call("lost", "crash")))
    snapshot = await react.graph.aget_state(react.config)
    assert snapshot.next == ("tool",)
    assert not is_valid_message_sequence(snapshot.values["messages"])
    await react.run(AIMessage(content="recovered"), text="Check what happened.")
    result = await react.run(AIMessage(content="ok"), text="Continue.")
    assert react.effects == ["crash"]
    for history in [*react.inputs[1:], result["messages"]]:
        assert is_valid_message_sequence(history)
        receipt, = [msg for msg in history if isinstance(msg, ToolMessage)]
        assert receipt.status == "error" and receipt.tool_call_id == "lost"
        assert "unknown" in receipt.content


@pytest.mark.asyncio
async def test_notice_cannot_hide_or_supply_skill_commands(react, monkeypatch, tmp_path, isolated_container):
    from agent.modules.skills import skill_commands
    from agent.modules.skills.repository import FilesystemSkillRepository
    from agent.modules.tools.builtin.skill.skill import skill

    directory = tmp_path / "skills" / "demo"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Test skill.\n---\nUse this instruction.\n", encoding="utf-8",
    )
    isolated_container._skill_repository = FilesystemSkillRepository(directory.parent)
    monkeypatch.setattr(llm.ToolResolver, "aresolve_for_agent", AsyncMock(return_value=[skill]))
    first = await react.run(AIMessage(content="loaded"), text="/skill demo")
    assert len(first["active_skills"]) == 1
    notice = HumanMessage(content="/skill demo", id="notice", additional_kwargs={"source": "async_subagent"})
    assert skill_commands([notice]) == ([], "")
    service = SimpleNamespace(model_updates=AsyncMock(return_value={
        "messages": [notice], "async_event_cursors": {"task": 1}, "async_tasks": {},
    }))
    monkeypatch.setattr("agent.modules.agent_runtime.active_async_subagent_service", lambda: service)
    second = await react.run(AIMessage(content="unloaded"), text="/skill unload demo")
    assert second["active_skills"] == {}
    assert second["async_event_cursors"] == {"task": 1}
    assert [m.id for m in second["messages"]].count("notice") == 1
    assert is_valid_message_sequence(second["messages"])


def test_partial_tool_results_and_reused_ids_across_turns():
    first = ToolMessage(content="saved", tool_call_id="a")
    messages = [batch(call("a"), call("b")), first, HumanMessage(content="continue"),
                batch(call("a")), ToolMessage(content="next", tool_call_id="a")]
    fixed = complete_tool_history(messages)
    assert is_valid_message_sequence(fixed)
    assert fixed[1] is first and fixed[2].tool_call_id == "b" and fixed[2].status == "error"
    assert complete_tool_history(fixed) is fixed


@pytest.mark.asyncio
@pytest.mark.parametrize("calls", [[call(None)], [call("")], [call("  ")], [call("same"), call("same")]])
async def test_bad_ids_never_enter_execution_or_checkpoint(react, calls):
    with pytest.raises(ToolError, match="nonempty ID"):
        execution.resolve_dispatched_calls(calls, [])
    result = await react.run(batch(*calls), batch(*calls))
    assert react.effects == []
    assert len(react.inputs) == 2
    assert "nonempty ID" in result["messages"][-1].content
    assert len(result["messages"]) == 2
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_legacy_checkpoint_rejects_invalid_batch_before_tool_effects(react):
    from agent.modules.workflows.nodes.tool import tool_node

    message = batch(call("duplicate"), call("duplicate"), id="legacy")
    result = await tool_node({"messages": [message]}, react.config, SimpleNamespace(context=make_context()))
    replacement, = result["messages"]
    assert replacement.id == message.id and not replacement.tool_calls
    assert "nonempty ID" in replacement.content
    assert not react.effects


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier", ["duplicate", ""])
@pytest.mark.parametrize("saved_result", [False, True])
async def test_new_turn_repairs_invalid_legacy_tool_batch(react, identifier, saved_result):
    legacy = batch(call(identifier), call("duplicate"), id="legacy")
    messages = [HumanMessage(content="Previous turn"), legacy]
    if saved_result:
        messages.append(ToolMessage(content="Saved tool result", tool_call_id="duplicate"))
    await react.graph.aupdate_state(react.config, {"messages": messages}, as_node="llm")
    snapshot = await react.graph.aget_state(react.config)
    assert not is_valid_message_sequence(snapshot.values["messages"])
    if not saved_result:
        assert snapshot.next == ("tool",)

    result = await react.run(AIMessage(content="Recovered"), text="Continue.")

    assert not react.effects
    for history in [react.inputs[0], result["messages"]]:
        assert is_valid_message_sequence(history)
        replacement, = [message for message in history if message.id == legacy.id]
        assert not replacement.tool_calls
        assert "nonempty ID" in replacement.content
        assert not any(isinstance(message, ToolMessage) for message in history)


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [
    {"normalized_finish_reason": "length"}, {"finish_reason": "length"},
    {"finish_reason": "MAX_TOKENS"}, {"stop_reason": "max_tokens"},
    {"normalized_finish_reason": "context_exceeded"}, {"stop_reason": "model_context_window_exceeded"},
])
async def test_truncated_stream_rejects_even_parseable_calls(react, metadata):
    from langchain_core.messages import AIMessageChunk, message_chunk_to_message

    chunk = AIMessageChunk(content="", response_metadata=metadata, tool_call_chunks=[
        {"name": "probe", "id": "first", "args": '{"value":"first"}', "index": 0},
        {"name": "probe", "id": "cut", "args": '{"value":"incom', "index": 1},
    ])
    truncated = message_chunk_to_message(chunk)
    assert not truncated.invalid_tool_calls and truncated.tool_calls[-1]["args"] == {"value": "incom"}
    fixed = batch(call("fixed", "complete"), response_metadata={"normalized_finish_reason": "tool_call"})
    result = await react.run(truncated, fixed, AIMessage(content="done"))
    assert react.effects == ["complete"]
    assert "cut short" in react.inputs[1][0].content
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_gemini_malformed_call_without_call_object_gets_one_correction(react):
    malformed = AIMessage(content="", response_metadata={
        "finish_reason": "MALFORMED_FUNCTION_CALL", "normalized_finish_reason": "error",
    })
    result = await react.run(malformed, batch(call("fixed", "corrected")), AIMessage(content="done"))
    assert "malformed" in react.inputs[1][0].content
    assert react.effects == ["corrected"]
    assert result["messages"][-1].content == "done"
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_empty_correction_is_a_visible_error(react):
    result = await react.run(batch(call(None)), AIMessage(content=""))
    assert "malformed" in result["messages"][-1].content
    assert not react.effects


@pytest.mark.asyncio
@pytest.mark.parametrize("corrected", [False, True])
async def test_malformed_batch_gets_one_correction_and_never_executes_partially(react, corrected):
    invalid = [{"name": "probe", "id": "bad", "args": "{", "error": "invalid json"}]
    bad = batch(call("valid", "original"), invalid_tool_calls=invalid)
    replacements = [batch(call("fixed", "corrected")), AIMessage(content="done")] if corrected else [
        batch(invalid_tool_calls=invalid),
    ]
    result = await react.run(bad, *replacements)
    assert react.effects == (["corrected"] if corrected else [])
    assert "malformed" in react.inputs[1][0].content
    assert not any(getattr(msg, "invalid_tool_calls", None) for msg in result["messages"])
    assert result["messages"][-1].content
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
async def test_repeated_failure_prompts_once_for_summary_and_stops_even_if_model_ignores_it(react):
    failures = [batch(call(str(i), "[error] failed")) for i in range(3)]
    result = await react.run(*failures, batch(call("extra")))
    assert react.effects == ["[error] failed"] * 3
    assert react.bindings[-1] == []
    assert "Summarize" in react.inputs[-1][0].content
    assert loop_guard.REPEATED_FAILURE in result["messages"][-1].content
    assert result["loop_progress"] == {}
    await react.run(batch(call("new")), AIMessage(content="done"))
    assert react.effects[-1] == "ok"


@pytest.mark.asyncio
async def test_success_resets_consecutive_failures_and_zero_disables_guard(react):
    react.limits["workflow.max_repeated_failures"] = 2
    failed = "[error] failed"
    await react.run(batch(call("a", failed)), batch(call("b")), batch(call("c", failed)), AIMessage(content="done"))
    assert all(react.bindings)
    react.limits["workflow.max_repeated_failures"] = 0
    await react.run(*(batch(call(str(i), failed)) for i in range(4)), AIMessage(content="done"))
    assert all(react.bindings)
    assert react.effects == [failed, "ok", failed, *([failed] * 4)]


@pytest.mark.asyncio
async def test_tool_budget_counts_individual_calls_and_preserves_whole_batches(react):
    react.limits["workflow.max_tool_calls"] = 2
    result = await react.run(batch(call("a")), batch(call("b"), call("c")))
    assert react.effects == ["ok"]
    assert loop_guard.TOOL_LIMIT in result["messages"][-1].content
    result = await react.run(batch(call("d"), call("e")), AIMessage(content="summary"))
    assert react.bindings[-1] == []
    assert result["messages"][-1].content == "summary"
    assert len(react.effects) == 3


@pytest.mark.asyncio
async def test_token_budget_includes_rejected_attempts_and_stops_before_more_tools(react):
    react.limits["workflow.max_tokens"] = 10000
    usage = {"input_tokens": 5000, "output_tokens": 10, "total_tokens": 5010}
    result = await react.run(batch(call(None), usage_metadata=usage), batch(call("b"), usage_metadata=usage))
    assert result["messages"][-1].content == loop_guard.TOKEN_LIMIT + " The requested tool batch was not run."
    assert react.effects == []
    react.limits["workflow.max_tokens"] = 1
    result = await react.run()
    assert result["messages"][-1].content == loop_guard.TOKEN_LIMIT
    assert len(react.inputs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("budget, oversized, expected_summaries", [
    (1, False, 0), (10000, False, 1), (10000, True, 1), (20000, False, 1),
])
async def test_compaction_checks_and_charges_turn_tokens(react, monkeypatch, budget, oversized, expected_summaries):
    from agent.modules.conversations import compaction

    await react.run(AIMessage(content="ready"), text="Old context. " * 1800)
    resolved = llm.get_resolved_chat_model()
    resolved.context_window = 5000
    monkeypatch.setattr(llm, "get_resolved_chat_model", lambda **kwargs: resolved)
    card = AgentConfig(name="conversation-compactor", graph_type="react_agent", provider="test", tools=[])
    monkeypatch.setattr(compaction, "get_catalog_service", lambda: SimpleNamespace(get_agent=lambda name: card))
    usage = {"input_tokens": 9900, "output_tokens": 100, "total_tokens": 10000}
    summary = "Too long " * 4000 if oversized else "Earlier work"
    summarize = AsyncMock(return_value=AIMessage(content=summary, usage_metadata=usage))
    monkeypatch.setattr(compaction, "get_resolved_chat_model", lambda **kwargs: SimpleNamespace(
        model=SimpleNamespace(ainvoke=summarize), provider_name="test", model_name="summary",
    ))
    react.limits["workflow.max_tokens"] = budget
    result = await react.run(AIMessage(content="done"), text="Continue")
    assert summarize.await_count == expected_summaries
    if budget > usage["total_tokens"]:
        assert len(react.inputs) == 2
        assert result["messages"][-1].content == "done"
    else:
        assert len(react.inputs) == 1
        assert result["messages"][-1].content == loop_guard.TOKEN_LIMIT
    assert is_valid_message_sequence(result["messages"])


@pytest.mark.asyncio
@pytest.mark.parametrize("slow_tool", [False, True])
async def test_timeout_keeps_completed_results_and_skips_later_effects(react, slow_tool):
    react.limits["workflow.timeout_seconds"] = 1
    response = batch(call("a"), call("b", "wait"), call("c", "late")) if slow_tool else "wait"
    async with asyncio.timeout(5):
        result = await react.run(response)
    assert result["messages"][-1].content == loop_guard.TIME_LIMIT
    assert is_valid_message_sequence(result["messages"])
    assert react.effects == (["ok", "wait"] if slow_tool else [])
    if slow_tool:
        assert [m.status for m in result["messages"] if isinstance(m, ToolMessage)] == ["success", "error", "error"]
