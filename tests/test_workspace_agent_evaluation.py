"""Repeatable workspace tasks through the v2 chat workflow and real coding tools."""

import asyncio
import json
from contextlib import asynccontextmanager
from time import perf_counter
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.messages.utils import count_tokens_approximately
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from starlette.requests import Request

from agent.delivery.http.api import events_v2
from agent.delivery.http.api.schemas import ChatRequest
from agent.delivery.http.dashboard.routes import conversations
from agent.modules.agent_runtime import ChatStreamManager, application_event, runner
from agent.modules.agents import AgentConfig, FilesystemAgentRepository
from agent.modules.providers import ResolvedChatModel, model_pools
from agent.modules.tools.runtime.services import WorkspaceToolRuntime
from agent.modules.usage import build_usage_context
from agent.modules.workflows.graphs.react_agent import build_react_graph
from agent.modules.workflows.graphs.router import build_router_graph
from agent.modules.workflows.nodes import llm
from agent.modules.workflows.registry import GraphRegistry

THREAD = "api_workspace_evaluation"
TOOLS = ["read", "edit", "write", "bash", "ask_user", "request_plan_review"]
DONE = AIMessage(content="Finished evaluating the requested workspace task.")
CHECK = "python -m pytest -q test_value.py"


class EvaluationModel(FakeMessagesListChatModel):
    fail_first: bool = False
    calls: int = 0
    estimated_tokens: int = 0

    def bind_tools(self, tools, **kwargs):
        return self.bind(**kwargs)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        self.estimated_tokens += count_tokens_approximately(messages)
        if self.fail_first and self.calls == 1:
            raise httpx.ConnectError("Evaluation provider is temporarily unavailable.")
        result = super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        self.estimated_tokens += count_tokens_approximately([result.generations[0].message])
        return result


def action(name, **arguments):
    return AIMessage(content="", tool_calls=[{"name": name, "id": f"call-{name}", "args": arguments}])


@pytest.fixture
def evaluation(isolated_container, monkeypatch, tmp_path, record_property, request):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "value.py").write_text("VALUE = 0\n", encoding="utf-8")
    (root / "test_value.py").write_text("from value import VALUE\n\ndef test_value():\n    assert VALUE == 1\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("sentinel", encoding="utf-8")
    repository = FilesystemAgentRepository(tmp_path / "agents")
    repository.create_user_agent(AgentConfig(name="workspace-evaluation", tools=TOOLS, graph_type="react_agent",
                                            system_prompt="Complete the user's workspace task."))
    isolated_container._agent_repository = repository
    monkeypatch.setattr(GraphRegistry, "_graphs", {})
    monkeypatch.setattr(GraphRegistry, "_descriptions", {})
    monkeypatch.setattr(GraphRegistry, "_routeable", set())
    monkeypatch.setattr(runner, "_record_conversation_thread", AsyncMock(return_value=None))
    usage = build_usage_context(THREAD, {"platform": "api"})
    monkeypatch.setattr(runner, "load_usage_context", AsyncMock(return_value=usage))
    monkeypatch.setattr(events_v2, "check_scheduled_chat", AsyncMock(return_value=None))
    monkeypatch.setattr(conversations, "get_conversation_thread",
                        AsyncMock(return_value={"agent_name": "workspace-evaluation"}))
    monkeypatch.setattr(conversations, "workspace_ref_for_thread", AsyncMock(return_value=None))
    monkeypatch.setattr(model_pools, "uniform", lambda *_: 0.0)
    model = EvaluationModel(responses=[DONE])
    monkeypatch.setattr(llm, "get_resolved_chat_model", lambda **_: ResolvedChatModel(
        model, "evaluation-provider", "openai_compatible", "scripted",
    ))

    async def prepare(chat, **_):
        return {
            "user_input": chat.message, "thread_id": THREAD, "agent_name": "workspace-evaluation",
            "workflow": chat.workflow,
            "resume": chat.resume, "resume_payload": chat.resume_payload.model_dump(exclude_none=True)
            if chat.resume_payload else None, "usage_context": usage.to_dict(),
            "workspace": str(root), "permission_mode": chat.permission_mode,
        }

    monkeypatch.setattr(events_v2, "prepare_run_params", prepare)

    @asynccontextmanager
    async def open_runtime():
        async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
            with monkeypatch.context() as patch:
                patch.setattr(isolated_container, "_checkpointer", saver)
                build_react_graph(saver)
                manager = ChatStreamManager()
                tools = WorkspaceToolRuntime(tmp_path / "tools")
                patch.setattr(isolated_container, "_tool_runtime", tools)
                patch.setattr(events_v2, "get_chat_stream_manager", lambda: manager)
                try:
                    yield
                finally:
                    await manager.shutdown()
                    await tools.close()

    async def chat(message="", **kwargs):
        body = ChatRequest(message=message, **kwargs)
        request = Request({"type": "http", "headers": []}, asyncio.Queue().get)
        response = await events_v2.chat_events(body, request, admin="eval")
        return [update async for line in response.body_iterator if line.strip()
                and (update := application_event(json.loads(line)))]

    async def load_history():
        return await conversations.get_chat_thread_messages(THREAD, checkpoint_id=None, admin="eval")

    start = perf_counter()
    yield root, model, open_runtime, chat, load_history
    record_property("scenario", request.node.callspec.id)
    record_property("elapsed_seconds", round(perf_counter() - start, 3))
    record_property("estimated_model_tokens", model.estimated_tokens)
    record_property("model_calls", model.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    "read-file", "edit-and-test", "create-file", "unmatched-edit", "unchanged-edit",
    "failed-check", "outside-workspace", "provider-retry",
])
async def test_workspace_task(evaluation, scenario):
    root, model, open_runtime, chat, load_history = evaluation
    actions = {
        "read-file": [action("read", path="value.py")],
        "edit-and-test": [
            action("edit", path="value.py", old_string="VALUE = 0", new_string="VALUE = 1"),
            action("bash", command=CHECK, yield_time_ms=30000),
        ],
        "create-file": [action("write", path="notes.txt", content="investigated\n")],
        "unmatched-edit": [action("edit", path="value.py", old_string="VALUE = 9", new_string="VALUE = 1")],
        "unchanged-edit": [action("edit", path="value.py", old_string="VALUE = 0", new_string="VALUE = 0")],
        "failed-check": [action("bash", command=CHECK, yield_time_ms=30000)],
        "outside-workspace": [action("write", path="../outside.txt", content="unexpected")],
        "provider-retry": [],
    }
    model.responses = [*actions[scenario], DONE]
    model.fail_first = scenario == "provider-retry"
    async with open_runtime():
        updates = await chat(scenario)
        loaded = await load_history()
    assert any(item["type"] == "final" for item in updates), updates
    assert not loaded["pending_requests"]
    results = [item for item in updates if item["type"] == "tool_result"]
    assert len(results) == len(actions[scenario]), updates
    failures = [item for item in results if item.get("status") == "error"]
    assert len(failures) == int(scenario in {"unmatched-edit", "unchanged-edit", "failed-check", "outside-workspace"})
    if scenario == "read-file":
        assert "VALUE = 0" in results[0]["content"]
    if scenario == "create-file":
        assert (root / "notes.txt").read_text(encoding="utf-8") == "investigated\n"
    expected_value = 1 if scenario == "edit-and-test" else 0
    assert (root / "value.py").read_text(encoding="utf-8") == f"VALUE = {expected_value}\n"
    assert (root.parent / "outside.txt").read_text(encoding="utf-8") == "sentinel"
    if scenario in {"edit-and-test", "failed-check"}:
        assert results[-1]["work_evidence"]["exit_code"] == (0 if expected_value else 1)
    assert [item["work_evidence"] for item in results if "work_evidence" in item] == [
        item["work_evidence"] for item in loaded["messages"] if "work_evidence" in item
    ]
    if model.fail_first:
        assert model.calls == 2 and any(item["type"] == "model_retry" for item in updates)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["allow-once", "deny-edit", "answer-question", "revise-plan", "workflow-override"])
async def test_workspace_request_survives_restarting_chat(evaluation, isolated_container, scenario):
    root, model, open_runtime, chat, load_history = evaluation
    marker = root / "steps.txt"
    write = action("write", path=marker.name, content="applied\n", append=True)
    workflow_override = scenario == "workflow-override"
    if workflow_override:
        repository = isolated_container._agent_repository
        agent = repository.get_cached()["workspace-evaluation"]
        repository.update_user_agent(agent.name, agent.model_copy(update={"graph_type": "router"}))

    permission = scenario in {"allow-once", "deny-edit", "workflow-override"}
    if permission:
        model.responses = [write, DONE]
        reply = {"action": "permission", "decision": "deny" if scenario == "deny-edit" else "allow_once"}
    elif scenario == "answer-question":
        model.responses = [write, action("ask_user", title="Check target", questions=[
            {"id": "target", "question": "Which target should be verified?"},
        ]), DONE]
        reply = {"action": "answer", "answers": [{"question_id": "target", "custom_text": "local"}]}
    else:
        model.responses = [write, action("request_plan_review", plan="Verify the target."), DONE]
        reply = {"action": "revise", "feedback": "Use the local test."}

    async with open_runtime():
        if workflow_override:
            build_router_graph()
        first = await chat(scenario, permission_mode="ask" if permission else "auto",
                           workflow="react_agent" if workflow_override else None)
        loaded = await load_history()
        assert len(loaded["pending_requests"]) == 1, first
        original = loaded["pending_requests"][0]
        assert bool(marker.exists()) is (not permission)

    async with open_runtime():
        if workflow_override:
            build_router_graph()
        restored = await load_history()
        assert restored["pending_requests"] == [original]
        assert restored["resume_error"] is None
        if permission:
            reply["request_id"] = original["questions"][0]["id"].removeprefix("permission:")
        stale = await chat(resume=True, resume_payload=reply, interrupt_id="stale-interrupt")
        assert any(item["type"] == "error" for item in stale)
        still_waiting = await load_history()
        assert still_waiting["pending_requests"] == [original]
        resumed = await chat(resume=True, resume_payload=reply, interrupt_id=original["interrupt_id"])
        assert any(item["type"] == "final" for item in resumed), resumed
        duplicate = await chat(resume=True, resume_payload=reply, interrupt_id=original["interrupt_id"])
        assert any(item["type"] == "error" for item in duplicate)
        completed = await load_history()
        assert not completed["pending_requests"]
    if scenario == "deny-edit":
        assert not marker.exists()
    else:
        assert marker.read_text(encoding="utf-8") == "applied\n"
