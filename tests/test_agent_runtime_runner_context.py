from tests.stream_fixtures import EventGraph

import asyncio
import base64
import importlib
import threading
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Command

import agent.modules.conversations as conversations_module
from agent.modules.agent_runtime import runner as runner_module
from agent.modules.agent_runtime.session import SessionManager
from agent.modules.tools.builtin.utility.ask_user import (
    ASK_USER_INTERRUPT_TYPE,
    ASK_USER_TOOL_NAME,
)
from agent.modules.tools.builtin.utility.plan_mode import (
    PLAN_MODE_TOOL_NAME,
    PLAN_REVIEW_INTERRUPT_TYPE,
)


@pytest.mark.asyncio
async def test_clear_agent_session_closes_shell_sessions_and_deletes_thread_tree(
    monkeypatch,
):
    shell_manager_module = importlib.import_module(
        "agent.modules.tools"
    )
    workflows_module = importlib.import_module("agent.modules.workflows")
    workspaces_module = importlib.import_module("agent.modules.workspaces")
    calls = []

    class FakeSessionManager:
        def close_thread_sessions(self, thread_id: str) -> int:
            calls.append(("close_shell", thread_id))
            return 1

    async def fake_delete_workflow_thread_tree(thread_id: str):
        calls.append(("delete_tree", thread_id))

    async def fake_delete_thread_workspace(thread_id: str):
        calls.append(("delete_workspace", thread_id))

    async def fake_release_thread_agent(thread_id: str):
        calls.append(("release_agent", thread_id))

    monkeypatch.setattr(
        "agent.modules.conversations.release_conversation_thread_agent",
        fake_release_thread_agent,
    )
    monkeypatch.setattr(shell_manager_module, "stop_thread_processes", FakeSessionManager().close_thread_sessions)
    monkeypatch.setattr(
        workspaces_module,
        "delete_thread_workspace",
        fake_delete_thread_workspace,
    )
    monkeypatch.setattr(
        workflows_module,
        "delete_workflow_thread_tree",
        fake_delete_workflow_thread_tree,
    )

    await runner_module.clear_agent_session(
        platform="api",
        user_id="dashboard",
        channel_id="thread-1",
    )

    thread_id = SessionManager.make_thread_id("api", "dashboard", "thread-1")
    assert calls == [
        ("close_shell", thread_id),
        ("delete_workspace", thread_id),
        ("delete_tree", thread_id),
        ("release_agent", thread_id),
    ]


@pytest.mark.asyncio
async def test_record_conversation_thread_schedules_title_generation_for_user_thread(
    monkeypatch,
):
    calls = {}

    async def fake_get_conversation_thread(thread_id: str):
        calls["get"] = thread_id
        return None

    async def fake_upsert_conversation_thread(**kwargs):
        calls["upsert"] = kwargs

    def fake_schedule_conversation_title_generation(**kwargs):
        calls["schedule_title"] = kwargs

    monkeypatch.setattr(
        conversations_module,
        "get_conversation_thread",
        fake_get_conversation_thread,
    )
    monkeypatch.setattr(
        conversations_module,
        "upsert_conversation_thread",
        fake_upsert_conversation_thread,
    )
    monkeypatch.setattr(
        conversations_module,
        "schedule_conversation_title_generation",
        fake_schedule_conversation_title_generation,
    )

    await runner_module._record_conversation_thread(
        thread_id="api:dashboard:thread-1",
        agent_name="default",
        title="How do I debug this login issue?",
        attachments=[{"name": "auth.py", "kind": "text"}],
    )

    assert calls["get"] == "api:dashboard:thread-1"
    assert calls["upsert"] == {
        "thread_id": "api:dashboard:thread-1",
        "agent_name": "default",
        "graph_family": "",
        "provider": None,
        "model": None,
        "title": "How do I debug this login issue?",
        "kind": "user",
    }
    assert calls["schedule_title"] == {
        "thread_id": "api:dashboard:thread-1",
        "title": "How do I debug this login issue?",
        "attachments": [{"name": "auth.py", "kind": "text"}],
    }


@pytest.mark.asyncio
async def test_record_conversation_thread_preserves_existing_manual_title(monkeypatch):
    calls = {"schedule_title": 0}

    async def fake_get_conversation_thread(thread_id: str):
        return {"thread_id": thread_id, "title": "Manual title"}

    async def fake_upsert_conversation_thread(**kwargs):
        calls["upsert"] = kwargs

    def fake_schedule_conversation_title_generation(**kwargs):
        calls["schedule_title"] += 1

    monkeypatch.setattr(
        conversations_module,
        "get_conversation_thread",
        fake_get_conversation_thread,
    )
    monkeypatch.setattr(
        conversations_module,
        "upsert_conversation_thread",
        fake_upsert_conversation_thread,
    )
    monkeypatch.setattr(
        conversations_module,
        "schedule_conversation_title_generation",
        fake_schedule_conversation_title_generation,
    )

    await runner_module._record_conversation_thread(
        thread_id="api:dashboard:thread-1",
        agent_name="default",
        title="New request",
    )

    assert calls["schedule_title"] == 0
    assert calls["upsert"] == {
        "thread_id": "api:dashboard:thread-1",
        "agent_name": "default",
        "graph_family": "",
        "provider": None,
        "model": None,
        "title": "",
        "kind": "user",
    }


@pytest.mark.asyncio
async def test_record_conversation_thread_skips_generation_for_background_thread(monkeypatch):
    calls = {"get": 0, "schedule_title": 0}

    async def fake_get_conversation_thread(thread_id: str):
        calls["get"] += 1
        return None

    async def fake_upsert_conversation_thread(**kwargs):
        calls["upsert"] = kwargs

    def fake_schedule_conversation_title_generation(**kwargs):
        calls["schedule_title"] += 1

    monkeypatch.setattr(
        conversations_module,
        "get_conversation_thread",
        fake_get_conversation_thread,
    )
    monkeypatch.setattr(
        conversations_module,
        "upsert_conversation_thread",
        fake_upsert_conversation_thread,
    )
    monkeypatch.setattr(
        conversations_module,
        "schedule_conversation_title_generation",
        fake_schedule_conversation_title_generation,
    )

    await runner_module._record_conversation_thread(
        thread_id="task_dashboard_123",
        agent_name="default",
        title="Run background task",
    )

    assert calls["get"] == 1
    assert calls["schedule_title"] == 0
    assert calls["upsert"] == {
        "thread_id": "task_dashboard_123",
        "agent_name": "default",
        "graph_family": "",
        "provider": None,
        "model": None,
        "title": "Run background task",
        "kind": "background",
    }


@pytest.mark.asyncio
async def test_run_agent_omits_context_for_graph_without_context_schema(monkeypatch):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="research_chain",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        context_schema = None

        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            yield {"messages": [AIMessage(content="done")]}

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    chunks = [
        chunk
        async for chunk in runner_module.run_agent(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert chunks == ["done"]
    assert "context" not in captured["kwargs"]


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed_tools", [None, [], ["read"]])
async def test_run_agent_passes_model_override_to_context(monkeypatch, allowed_tools):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            yield {"messages": [AIMessage(content="done")]}

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    chunks = [
        chunk
        async for chunk in runner_module.run_agent(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
            provider="openai-main",
            model="direct-model",
            reasoning_effort="high",
            allowed_tool_names=allowed_tools,
        )
    ]

    assert chunks == ["done"]
    assert captured["kwargs"]["context"]["provider"] == "openai-main"
    assert captured["kwargs"]["context"]["model"] == "direct-model"
    assert captured["kwargs"]["context"]["reasoning_effort"] == "high"
    assert captured["kwargs"]["context"]["allowed_tool_names"] == allowed_tools


@pytest.mark.asyncio
async def test_run_agent_resume_payload_marks_run_as_resume(monkeypatch):
    captured: dict = {}
    recorded: list[dict] = []

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            yield {"messages": [AIMessage(content="revised done", id="ai-final")]}

    async def _fake_record_conversation_thread(**kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )
    monkeypatch.setattr(
        runner_module,
        "_record_conversation_thread",
        _fake_record_conversation_thread,
    )

    chunks = [
        chunk
        async for chunk in runner_module.run_agent(
            user_input="",
            thread_id="thread-1",
            agent_name="default",
            resume_payload={"action": "revise", "feedback": "Make it shorter."},
        )
    ]

    assert chunks == ["revised done"]
    assert isinstance(captured["payload"], Command)
    assert captured["payload"].resume == {
        "action": "revise",
        "feedback": "Make it shorter.",
    }
    assert recorded == []


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed_tools", [None, [], ["read"]])
async def test_run_agent_stream_builds_multimodal_user_message(monkeypatch, allowed_tools):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            yield {"messages": [AIMessage(content="done", id="ai-final")]}

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    attachments = [
        {
            "name": "snippet.py",
            "mime_type": "text/x-python",
            "size": 1,
            "kind": "text",
            "content": "print('hi')",
        },
        {
            "name": "screen.png",
            "mime_type": "image/png",
            "size": 1,
            "kind": "image",
            "base64": "YWJjZA==",
        },
    ]

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="Review attachments",
            thread_id="thread-1",
            agent_name="default",
            attachments=attachments,
            allowed_tool_names=allowed_tools,
        )
    ]

    assert events == [{"type": "final", "content": "done"}]
    assert captured["kwargs"]["context"]["allowed_tool_names"] == allowed_tools
    user_message = captured["payload"]["messages"][0]
    assert isinstance(user_message, HumanMessage)
    assert user_message.content == [
        {"type": "text", "text": "Review attachments"},
        {
            "type": "text",
            "text": (
                "Attached text file: snippet.py\n"
                "MIME type: text/x-python\n"
                "Size: 11 bytes\n\n"
                "print('hi')"
            ),
        },
        {
            "type": "text",
            "text": "Attached image: screen.png\nMIME type: image/png\nSize: 4 bytes",
        },
        {"type": "image", "base64": "YWJjZA==", "mime_type": "image/png"},
    ]
    assert user_message.additional_kwargs["attachments"] == [
        {
            "name": "snippet.py",
            "mime_type": "text/x-python",
            "size": 11,
            "kind": "text",
        },
        {
            "name": "screen.png",
            "mime_type": "image/png",
            "size": 4,
            "kind": "image",
        },
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("run_name", ["run_agent", "run_agent_stream"])
async def test_runner_attachment_writes_allow_event_loop_progress(
    monkeypatch, tmp_path, run_name,
):
    from agent.modules.tools.runtime import thread_storage

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    storage = tmp_path / "storage"
    monkeypatch.setattr(thread_storage, "THREAD_STORAGE_BASE_DIR", storage)
    contents = {
        "notes.txt": b"Attached text.",
        "screen.png": b"image-bytes",
        "data.bin": b"\x00\xff\x01",
    }
    attachments = [
        {"kind": "text", "name": "notes.txt", "content": contents["notes.txt"].decode()},
        {"kind": "image", "name": "screen.png", "base64": base64.b64encode(contents["screen.png"]).decode()},
        {"kind": "file", "name": "data.bin", "base64": base64.b64encode(contents["data.bin"]).decode()},
    ]
    loop = asyncio.get_running_loop()
    event_loop_thread = threading.get_ident()
    write_threads = []
    loop_progress = []
    original_write_bytes = Path.write_bytes

    async def record_loop_progress():
        loop_progress.append(True)

    def blocking_write_bytes(path, data):
        if path.name in contents:
            write_threads.append(threading.get_ident())
            if threading.get_ident() != event_loop_thread:
                # Simulate a write waiting while another coroutine runs.
                asyncio.run_coroutine_threadsafe(record_loop_progress(), loop).result(timeout=5)
        return original_write_bytes(path, data)

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            assert len(loop_progress) == 2 * len(contents)
            assert all(thread != event_loop_thread for thread in write_threads)
            for name, data in contents.items():
                assert (workspace / ".k41-agent" / "uploads" / name).read_bytes() == data
                assert next(storage.rglob(name)).read_bytes() == data
            message = payload["messages"][0]
            assert isinstance(message, HumanMessage)
            assert [item["kind"] for item in message.additional_kwargs["attachments"]] == [
                "text", "image", "file",
            ]
            yield {"messages": [AIMessage(content="done", id="ai-final")]}

    catalog = SimpleNamespace(get_agent=lambda name: SimpleNamespace(
        graph_type="react_agent", context_compact_threshold=75, tools=[],
    ))
    monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: catalog)
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(runner_module, "_record_conversation_thread", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_module, "_ingest_attachments_to_sandbox", AsyncMock())
    monkeypatch.setattr(Path, "write_bytes", blocking_write_bytes)

    events = [event async for event in getattr(runner_module, run_name)(
        user_input="Review attachments",
        thread_id="thread-attachment-writes",
        workspace=str(workspace),
        attachments=attachments,
    )]

    assert events == (["done"] if run_name == "run_agent" else [{"type": "final", "content": "done"}])


def test_build_run_params_rejects_spoofed_text_attachment_size():
    with pytest.raises(ValueError, match="too large"):
        runner_module.build_run_params(
            platform="api",
            user_id="alice",
            user_input="Review this",
            attachments=[
                {
                    "name": "large.txt",
                    "mime_type": "text/plain",
                    "size": 1,
                    "kind": "text",
                    "content": "a" * (runner_module.MAX_TEXT_ATTACHMENT_BYTES + 1),
                }
            ],
        )


def test_build_run_params_rejects_spoofed_image_attachment_size():
    image_bytes = b"x" * (runner_module.MAX_IMAGE_ATTACHMENT_BYTES + 1)

    with pytest.raises(ValueError, match="too large"):
        runner_module.build_run_params(
            platform="api",
            user_id="alice",
            user_input="Review this",
            attachments=[
                {
                    "name": "large.png",
                    "mime_type": "image/png",
                    "size": 1,
                    "kind": "image",
                    "base64": base64.b64encode(image_bytes).decode("ascii"),
                }
            ],
        )


@pytest.mark.asyncio
async def test_run_agent_stream_omits_context_for_graph_without_context_schema(
    monkeypatch,
):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="research_chain",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        context_schema = None

        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            yield {"messages": [AIMessage(content="stream-done", id="msg-1")]}

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert events == [{"type": "final", "content": "stream-done"}]
    assert "context" not in captured["kwargs"]


@pytest.mark.asyncio
async def test_run_agent_extracts_last_text_from_structured_content(monkeypatch):
    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="research_chain",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        context_schema = None

        async def events(self, payload, **kwargs):
            yield {
                "messages": [
                    AIMessage(
                        content=[
                            {"type": "thinking", "thinking": "internal"},
                            {"type": "text", "text": "visible response"},
                        ]
                    )
                ]
            }

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    chunks = [
        chunk
        async for chunk in runner_module.run_agent(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert chunks == ["visible response"]


@pytest.mark.asyncio
async def test_run_agent_stream_extracts_last_text_from_structured_content(monkeypatch):
    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="research_chain",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        context_schema = None

        async def events(self, payload, **kwargs):
            yield {
                "messages": [
                    AIMessage(
                        content=[
                            {"type": "thinking", "thinking": "internal"},
                            {"type": "text", "text": "visible response"},
                        ],
                        id="msg-structured",
                    )
                ]
            }

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert events == [{"type": "final", "content": "visible response"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True])
async def test_run_agent_stream_emits_message_chunks_and_final(monkeypatch, resume):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def aget_state(self, config):
            return SimpleNamespace(values={"messages": []})

        async def events(self, payload, **kwargs):
            captured["kwargs"] = kwargs
            yield ("custom", {"type": "ignored_event"})
            yield ("custom", {
                "type": "context_usage", "thread_id": "thread-1",
                "current_context_tokens": 100, "context_window": 128000, "estimated": True,
            })
            yield ("messages", (AIMessageChunk(content="hel"), {"langgraph_node": "llm"}))
            yield ("messages", (AIMessageChunk(content=" "), {"langgraph_node": "llm"}))
            yield (
                "messages",
                (
                    AIMessageChunk(content=[{"type": "text", "text": "lo"}]),
                    {"langgraph_node": "llm"},
                ),
            )
            yield ("values", {"messages": [AIMessage(content="hel lo", id="ai-final")]})

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
            resume=resume,
        )
    ]

    assert captured["kwargs"]["version"] == "v3"
    assert events == [
        {
            "type": "context_usage", "thread_id": "thread-1",
            "current_context_tokens": 100, "context_window": 128000, "estimated": True,
        },
        {"type": "message", "content": "hel"},
        {"type": "message", "content": " "},
        {"type": "message", "content": "lo"},
        {"type": "final", "content": "hel lo"},
    ]


@pytest.mark.asyncio
async def test_run_agent_stream_skips_checkpoint_messages_before_current_user(monkeypatch):
    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            user_message = payload["messages"][0]
            checkpoint_messages = [
                HumanMessage(content="old request", id="old-user"),
                AIMessage(content="old response", id="old-ai"),
                user_message,
            ]
            yield ("values", {"messages": checkpoint_messages})
            yield (
                "values",
                {
                    "messages": [
                        *checkpoint_messages,
                        AIMessage(content="current response", id="current-ai"),
                    ]
                },
            )

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="new request",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert events == [{"type": "final", "content": "current response"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("display_content", [None, "Changed source.txt\n+submitted-content"])
async def test_run_agent_stream_emits_tool_call_and_result(monkeypatch, display_content):
    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            yield {
                "messages": [
                    AIMessage(
                        content="",
                        id="ai-tool",
                        tool_calls=[
                            {
                                "id": "call-1",
                                "name": "list_dir",
                                "args": {"path": "."},
                            }
                        ],
                    )
                ]
            }
            yield {
                "messages": [
                    ToolMessage(
                        content="README.md\nagent/",
                        tool_call_id="call-1",
                        name="list_dir",
                        id="tool-result",
                        artifact={"display_content": display_content},
                    )
                ]
            }
            yield {"messages": [AIMessage(content="done", id="ai-final")]}

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert events == [
        {
            "type": "tool_call",
            "id": "call-1",
            "name": "list_dir",
            "args": {"path": "."},
        },
        {
            "type": "tool_result",
            "tool_call_id": "call-1",
            "name": "list_dir",
            "content": display_content if display_content is not None else "README.md\nagent/",
        },
        {"type": "final", "content": "done"},
    ]


@pytest.mark.asyncio
async def test_run_agent_stream_emits_text_attached_to_tool_call(monkeypatch):
    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            yield {
                "messages": [
                    AIMessage(
                        content="I will inspect the files.",
                        id="ai-tool",
                        tool_calls=[
                            {
                                "id": "call-1",
                                "name": "list_dir",
                                "args": {"path": "."},
                            }
                        ],
                    )
                ]
            }
            yield {
                "messages": [
                    ToolMessage(
                        content="README.md\nagent/",
                        tool_call_id="call-1",
                        name="list_dir",
                        id="tool-result",
                    )
                ]
            }
            yield {"messages": [AIMessage(content="done", id="ai-final")]}

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="hi",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert events == [
        {"type": "final", "content": "I will inspect the files."},
        {
            "type": "tool_call",
            "id": "call-1",
            "name": "list_dir",
            "args": {"path": "."},
        },
        {
            "type": "tool_result",
            "tool_call_id": "call-1",
            "name": "list_dir",
            "content": "README.md\nagent/",
        },
        {"type": "final", "content": "done"},
    ]


@pytest.mark.asyncio
async def test_run_agent_stream_resume(monkeypatch):
    captured: dict = {}

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def aget_state(self, config):
            class FakeState:
                values = {
                    "messages": [
                        HumanMessage(content="old-user-message", id="old-user"),
                        AIMessage(content="old-ai-message", id="old-ai")
                    ]
                }
            return FakeState()

        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            # Yield events as if continuing from the previous run
            yield ("values", {
                "messages": [
                    HumanMessage(content="old-user-message", id="old-user"),
                    AIMessage(content="old-ai-message", id="old-ai"),
                    AIMessage(content="resumed-ai-message", id="new-ai")
                ]
            })

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="",
            thread_id="thread-1",
            agent_name="default",
            resume=True,
        )
    ]

    assert events == [{"type": "final", "content": "resumed-ai-message"}]
    assert captured["payload"] is None


@pytest.mark.asyncio
async def test_run_agent_stream_resumes_failed_checkpoint_without_repeating_completed_work(
    monkeypatch, isolated_container,
):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, MessagesState, StateGraph

    calls = {"read": 0, "respond": 0}

    async def read_file(state):
        calls["read"] += 1
        return {"messages": [
            AIMessage(content="", id="read-call", tool_calls=[{
                "id": "read-tool", "name": "read", "args": {"path": "source.txt"},
            }]),
            ToolMessage(content="File contents", id="read-result", tool_call_id="read-tool", name="read"),
        ]}

    async def respond(state):
        calls["respond"] += 1
        if calls["respond"] == 1:
            raise TimeoutError("Provider timed out")
        return {"messages": [AIMessage(content="Recovered answer", id="recovered")]}

    builder = StateGraph(MessagesState)
    builder.add_node("read_file", read_file)
    builder.add_node("respond", respond)
    builder.add_edge(START, "read_file")
    builder.add_edge("read_file", "respond")
    builder.add_edge("respond", END)
    graph = builder.compile(checkpointer=InMemorySaver())

    agent_config = SimpleNamespace(
        graph_type="react_agent", context_compact_threshold=75, tools=["read"],
    )
    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: SimpleNamespace(get_agent=lambda name: agent_config),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: graph)
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module, "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    async def skip_title(**kwargs):
        return None

    monkeypatch.setattr(runner_module, "_record_conversation_thread", skip_title)
    with pytest.raises(TimeoutError, match="Provider timed out"):
        async for _ in runner_module.run_agent_stream(
            user_input="Read the file and answer", thread_id="failed-turn", agent_name="default",
        ):
            pass

    events = [event async for event in runner_module.run_agent_stream(
        user_input="", thread_id="failed-turn", agent_name="default", resume=True,
    )]
    state = await graph.aget_state({"configurable": {"thread_id": "failed-turn"}})
    assert calls == {"read": 1, "respond": 2}
    assert [msg.content for msg in state.values["messages"] if isinstance(msg, HumanMessage)] == [
        "Read the file and answer",
    ]
    assert any(event == {"type": "final", "content": "Recovered answer"} for event in events)
    assert not any(event["type"] in {"tool_call", "tool_result"} for event in events)


@pytest.mark.asyncio
async def test_run_agent_stream_emits_plan_review_interrupt(monkeypatch):
    plan = "1. Inspect\n2. Implement"

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=[PLAN_MODE_TOOL_NAME],
            )

    class _FakeInterrupt:
        id = "interrupt-1"
        value = {
            "type": PLAN_REVIEW_INTERRUPT_TYPE,
            "tool_call_id": "call-plan",
            "plan": plan,
        }

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            yield (
                "values",
                {
                    "messages": [
                        AIMessage(
                            content="",
                            id="ai-plan",
                            tool_calls=[
                                {
                                    "name": PLAN_MODE_TOOL_NAME,
                                    "args": {"plan": plan},
                                    "id": "call-plan",
                                }
                            ],
                        )
                    ],
                    "__interrupt__": (_FakeInterrupt(),),
                },
            )

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="make a plan",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert events == [
        {
            "type": PLAN_REVIEW_INTERRUPT_TYPE,
            "tool_call_id": "call-plan",
            "interrupt_id": "interrupt-1",
            "plan": plan,
        }
    ]


@pytest.mark.asyncio
async def test_run_agent_stream_emits_user_input_request_interrupt(monkeypatch):
    questions = [
        {
            "id": "mode",
            "question": "Which mode should be used?",
            "selection_mode": "single",
            "required": True,
            "options": [{"id": "fast", "label": "Fast"}],
            "free_text": {"enabled": True, "label": "Notes"},
        }
    ]

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=[ASK_USER_TOOL_NAME],
            )

    class _FakeInterrupt:
        id = "interrupt-ask"
        value = {
            "type": ASK_USER_INTERRUPT_TYPE,
            "tool_call_id": "call-ask",
            "title": "Choose mode",
            "questions": questions,
            "submit_label": "Continue",
        }

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            yield (
                "values",
                {
                    "messages": [
                        AIMessage(
                            content="",
                            id="ai-ask",
                            tool_calls=[
                                {
                                    "name": ASK_USER_TOOL_NAME,
                                    "args": {
                                        "title": "Choose mode",
                                        "questions": questions,
                                    },
                                    "id": "call-ask",
                                }
                            ],
                        )
                    ],
                    "__interrupt__": (_FakeInterrupt(),),
                },
            )

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="ask me",
            thread_id="thread-1",
            agent_name="default",
        )
    ]

    assert events == [
        {
            "type": ASK_USER_INTERRUPT_TYPE,
            "tool_call_id": "call-ask",
            "interrupt_id": "interrupt-ask",
            "title": "Choose mode",
            "questions": questions,
            "submit_label": "Continue",
        }
    ]


@pytest.mark.asyncio
async def test_run_agent_stream_answer_resume_payload_does_not_switch_agent(
    monkeypatch,
):
    captured: dict = {}
    updated: list[tuple[str, str]] = []

    class _FakeCatalog:
        def get_agent(self, name: str):
            if name != "default":
                return None
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=[ASK_USER_TOOL_NAME],
            )

    class _FakeGraph(EventGraph):
        async def aget_state(self, config):
            return SimpleNamespace(
                values={
                    "messages": [
                        HumanMessage(content="old-user", id="old-user"),
                        AIMessage(content="", id="old-ai"),
                    ]
                }
            )

        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            yield (
                "values",
                {
                    "messages": [
                        HumanMessage(content="old-user", id="old-user"),
                        AIMessage(content="", id="old-ai"),
                        AIMessage(content="answer accepted", id="new-ai"),
                    ]
                },
            )

    async def _fake_update_thread_agent(thread_id: str, agent_name: str, graph_family: str = ""):
        updated.append((thread_id, agent_name))

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )
    monkeypatch.setattr(runner_module, "_update_thread_agent", _fake_update_thread_agent)

    resume_payload = {
        "action": "answer",
        "answers": [
            {
                "question_id": "mode",
                "selected_option_ids": ["fast"],
                "custom_text": "Keep it simple.",
            }
        ],
        "summary": "User answers:\n- Mode: Fast, Keep it simple.",
    }
    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="",
            thread_id="thread-1",
            agent_name="default",
            resume_payload=resume_payload,
        )
    ]

    assert events == [{"type": "final", "content": "answer accepted"}]
    assert isinstance(captured["payload"], Command)
    assert captured["payload"].resume == resume_payload
    assert captured["kwargs"]["context"]["agent_name"] == "default"
    assert updated == []


@pytest.mark.asyncio
async def test_run_agent_stream_resume_payload_switches_agent(monkeypatch):
    captured: dict = {}
    updated: list[tuple[str, str]] = []

    class _FakeCatalog:
        def get_agent(self, name: str):
            if name not in {"planner", "worker"}:
                return None
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["read"],
            )

        def get_agent_card(self, name: str):
            if name == "planner":
                return SimpleNamespace(
                    internal=False,
                    valid=True,
                    plan_approval_targets=["worker"],
                )
            if name == "worker":
                return SimpleNamespace(internal=False, valid=True)
            return None

    class _FakeGraph(EventGraph):
        async def aget_state(self, config):
            return SimpleNamespace(
                values={
                    "messages": [
                        HumanMessage(content="old-user", id="old-user"),
                        AIMessage(content="", id="old-ai"),
                    ]
                }
            )

        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            yield (
                "values",
                {
                    "messages": [
                        HumanMessage(content="old-user", id="old-user"),
                        AIMessage(content="", id="old-ai"),
                        AIMessage(content="worker done", id="new-ai"),
                    ]
                },
            )

    async def _fake_update_thread_agent(thread_id: str, agent_name: str, graph_family: str = ""):
        updated.append((thread_id, agent_name))

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )
    monkeypatch.setattr(runner_module, "_update_thread_agent", _fake_update_thread_agent)

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="",
            thread_id="thread-1",
            agent_name="planner",
            resume_payload={"action": "approve", "target_agent": "worker"},
        )
    ]

    assert events == [{"type": "final", "content": "worker done"}]
    assert isinstance(captured["payload"], Command)
    assert captured["payload"].resume == {
        "action": "approve",
        "target_agent": "worker",
    }
    assert captured["kwargs"]["context"]["agent_name"] == "worker"
    assert updated == [("thread-1", "worker")]


@pytest.mark.asyncio
async def test_run_agent_stream_resume_payload_rejects_disallowed_plan_target(
    monkeypatch,
):
    class _FakeCatalog:
        def get_agent(self, name: str):
            if name not in {"planner", "worker", "reviewer"}:
                return None
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["read"],
            )

        def get_agent_card(self, name: str):
            if name == "planner":
                return SimpleNamespace(
                    internal=False,
                    valid=True,
                    plan_approval_targets=["reviewer"],
                )
            if name in {"worker", "reviewer"}:
                return SimpleNamespace(internal=False, valid=True)
            return None

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )

    with pytest.raises(ValueError, match="not allowed as a plan approval target"):
        [
            event
            async for event in runner_module.run_agent_stream(
                user_input="",
                thread_id="thread-1",
                agent_name="planner",
                resume_payload={"action": "approve", "target_agent": "worker"},
            )
        ]


def test_plan_resume_rejects_missing_source_agent_card():
    class _FakeCatalog:
        def get_agent(self, name: str):
            if name == "worker":
                return SimpleNamespace(
                    graph_type="react_agent",
                    context_compact_threshold=75,
                    tools=["read"],
                )
            return None

        def get_agent_card(self, name: str):
            if name == "worker":
                return SimpleNamespace(internal=False, valid=True)
            return None

    resume_payload = runner_module._normalize_plan_resume_payload(
        {"action": "approve", "target_agent": "worker"}
    )

    with pytest.raises(ValueError, match="cannot be validated for plan approval"):
        runner_module._resolve_agent_name_for_resume(
            _FakeCatalog(),
            "planner",
            resume_payload,
            source_agent_name="planner",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("allowed_tools", "command_mode"), [(None, None), ([], "dashboard"), (["read"], None)])
async def test_run_agent_edit_stream_forks_from_parent_and_preserves_attachments(
    monkeypatch, tmp_path, isolated_container, allowed_tools, command_mode,
):
    from agent.modules.workflows.message_history import normalize_messages_for_chat_model, remember_workspace_command

    updated = "Updated request"
    if command_mode:
        commands = tmp_path / ".agent" / "commands"
        commands.mkdir(parents=True)
        (commands / "review.md").write_text("Review $ARGUMENTS", encoding="utf-8")
        updated = '/review "Updated request"'
    captured: dict = {}
    original_message = HumanMessage(
        content=[
            {"type": "text", "text": "Review this"},
            {"type": "text", "text": "Attached text file: notes.txt\n\nold"},
        ],
        id="user-1",
        additional_kwargs={
            "attachments": [
                {
                    "name": "notes.txt",
                    "mime_type": "text/plain",
                    "size": 3,
                    "kind": "text",
                }
            ]
        },
    )
    original_message = remember_workspace_command(original_message, "Old prompt snapshot")

    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    class _FakeGraph(EventGraph):
        async def aget_state_history(self, config):
            yield SimpleNamespace(
                config={
                    "configurable": {
                        "thread_id": "thread-1",
                        "checkpoint_id": "source-1",
                    }
                },
                parent_config={
                    "configurable": {
                        "thread_id": "thread-1",
                        "checkpoint_id": "parent-1",
                    }
                },
                values={"messages": [original_message]},
            )

        async def aget_state(self, config):
            captured["state_config"] = config
            return SimpleNamespace(values={"messages": []})

        async def events(self, payload, **kwargs):
            captured["payload"] = payload
            captured["kwargs"] = kwargs
            edited = payload["messages"][0]
            yield ("custom", {"type": "context_usage", "current_context_tokens": 120, "context_window": 128000})
            yield ("values", {"messages": [edited, AIMessage(content="edited response", id="ai-1")]})

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )

    events = [
        event
        async for event in runner_module.run_agent_edit_stream(
            user_input=updated,
            thread_id="thread-1",
            agent_name="default",
            message_index=0,
            source_checkpoint_id="source-1",
            permission_mode="ask",
            allowed_tool_names=allowed_tools,
            workspace=str(tmp_path),
            workspace_command_mode=command_mode,
            _checkpoint_metadata={"k41_stream_run_id": "edit-run"},
        )
    ]

    assert events == [
        {"type": "context_usage", "current_context_tokens": 120, "context_window": 128000},
        {"type": "final", "content": "edited response"},
    ]
    assert captured["kwargs"]["version"] == "v3"
    assert captured["kwargs"]["context"]["permission_mode"] == "ask"
    assert captured["kwargs"]["context"]["allowed_tool_names"] == allowed_tools
    assert captured["kwargs"]["config"]["configurable"]["checkpoint_id"] == "parent-1"
    assert captured["kwargs"]["config"]["metadata"]["k41_stream_run_id"] == "edit-run"
    assert captured["kwargs"]["config"]["metadata"]["k41_run_workflow"] == "react_agent"
    edited_message = captured["payload"]["messages"][0]
    assert edited_message.id == "user-1"
    assert edited_message.content[0]["text"] == "Attached text file: notes.txt\n\nold"
    assert edited_message.content[1]["text"] == updated
    assert edited_message.additional_kwargs["attachments"] == original_message.additional_kwargs["attachments"]
    projected = normalize_messages_for_chat_model([edited_message])[0]
    expected = 'Review "Updated request"' if command_mode else updated
    assert projected.content == f"Attached text file: notes.txt\n\nold\n\n{expected}"


def _title_stream_mocks(monkeypatch) -> None:
    class _FakeCatalog:
        def get_agent(self, name: str):
            return SimpleNamespace(
                graph_type="react_agent",
                context_compact_threshold=75,
                tools=["list_dir"],
            )

    monkeypatch.setattr(
        "agent.modules.agents.get_catalog_service",
        lambda: _FakeCatalog(),
    )
    monkeypatch.setattr(runner_module, "make_run_context", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        runner_module,
        "make_run_config",
        lambda **kwargs: {"configurable": {"thread_id": kwargs["thread_id"]}},
    )


@pytest.mark.asyncio
async def test_run_agent_stream_emits_thread_title_while_generating(monkeypatch):
    _title_stream_mocks(monkeypatch)

    async def fake_record_conversation_thread(**kwargs):
        async def _generate_title():
            await asyncio.sleep(0)
            return {
                "thread_id": kwargs["thread_id"],
                "title": "Login Bug Fix",
            }

        return asyncio.create_task(_generate_title())

    monkeypatch.setattr(
        runner_module,
        "_record_conversation_thread",
        fake_record_conversation_thread,
    )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            yield ("messages", (AIMessageChunk(content="working"), {"langgraph_node": "llm"}))
            # Give the title task a few loop ticks to land mid-stream.
            for _ in range(5):
                await asyncio.sleep(0)
            yield ("values", {"messages": [AIMessage(content="done", id="ai-1")]})

    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="fix the login bug",
            thread_id="api:dashboard:t1",
            agent_name="default",
        )
    ]

    assert {"type": "thread_title", "thread_id": "api:dashboard:t1", "title": "Login Bug Fix"} in events
    title_index = events.index(
        {"type": "thread_title", "thread_id": "api:dashboard:t1", "title": "Login Bug Fix"}
    )
    final_index = events.index({"type": "final", "content": "done"})
    assert title_index < final_index


@pytest.mark.asyncio
async def test_run_agent_stream_delivers_ready_thread_title_before_close(monkeypatch):
    _title_stream_mocks(monkeypatch)
    release_generation = asyncio.Event()

    async def fake_record_conversation_thread(**kwargs):
        async def _generate_title():
            await release_generation.wait()
            return {
                "thread_id": kwargs["thread_id"],
                "title": "Slow Generated Title",
            }

        return asyncio.create_task(_generate_title())

    monkeypatch.setattr(
        runner_module,
        "_record_conversation_thread",
        fake_record_conversation_thread,
    )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            yield ("values", {"messages": [AIMessage(content="quick answer", id="ai-1")]})
            release_generation.set()
            for _ in range(5):
                await asyncio.sleep(0)

    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="quick question",
            thread_id="api:dashboard:t2",
            agent_name="default",
        )
    ]

    assert events == [
        {"type": "final", "content": "quick answer"},
        {
            "type": "thread_title",
            "thread_id": "api:dashboard:t2",
            "title": "Slow Generated Title",
        },
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_end", ["complete", "close", "cancel"])
async def test_run_agent_stream_leaves_pending_title_generation_in_background(
    monkeypatch, stream_end,
):
    from agent.modules.conversations import service as conversation_service

    _title_stream_mocks(monkeypatch)
    generation_started = asyncio.Event()
    release_generation = asyncio.Event()
    message_delivered = asyncio.Event()
    keep_graph_open = asyncio.Event()
    title_tasks = []
    updates = []
    events = []

    async def fake_generate_conversation_title(**kwargs):
        generation_started.set()
        await release_generation.wait()
        return "Generated Background Title"

    async def fake_update_conversation_thread_title_if_current(**kwargs):
        updates.append(kwargs)
        return {"thread_id": kwargs["thread_id"], "title": kwargs["title"]}

    async def fake_record_conversation_thread(**kwargs):
        task = conversations_module.schedule_conversation_title_generation(
            thread_id=kwargs["thread_id"], title=kwargs["title"],
        )
        title_tasks.append(task)
        return task

    monkeypatch.setattr(
        conversation_service, "generate_conversation_title", fake_generate_conversation_title,
    )
    monkeypatch.setattr(
        conversation_service,
        "update_conversation_thread_title_if_current",
        fake_update_conversation_thread_title_if_current,
    )
    monkeypatch.setattr(
        runner_module, "_record_conversation_thread", fake_record_conversation_thread,
    )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            await generation_started.wait()
            yield ("messages", (AIMessageChunk(content="working"), {"langgraph_node": "llm"}))
            if stream_end == "cancel":
                await keep_graph_open.wait()
            yield ("values", {"messages": [AIMessage(content="quick answer", id="ai-1")]})

    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())

    async def consume_stream():
        async with aclosing(runner_module.run_agent_stream(
            user_input="quick question",
            thread_id="api:dashboard:pending-title",
            agent_name="default",
        )) as stream:
            async for event in stream:
                events.append(event)
                message_delivered.set()
                if stream_end == "close":
                    break

    consumer = asyncio.create_task(consume_stream())
    try:
        if stream_end == "cancel":
            await asyncio.wait_for(message_delivered.wait(), timeout=1)
            consumer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await consumer
        else:
            await asyncio.wait_for(consumer, timeout=1)

        await asyncio.sleep(0)
        assert not title_tasks[0].done()
        assert updates == []
        assert events == [
            {"type": "message", "content": "working"},
            *([{"type": "final", "content": "quick answer"}] if stream_end == "complete" else []),
        ]
    finally:
        release_generation.set()
        await asyncio.gather(*title_tasks, return_exceptions=True)

    assert updates == [{
        "thread_id": "api:dashboard:pending-title",
        "title": "Generated Background Title",
        "current_titles": ["api:dashboard:pending-title", "quick question"],
    }]


@pytest.mark.asyncio
async def test_run_agent_stream_without_title_task_has_no_title_events(monkeypatch):
    _title_stream_mocks(monkeypatch)

    async def fake_record_conversation_thread(**kwargs):
        return None

    monkeypatch.setattr(
        runner_module,
        "_record_conversation_thread",
        fake_record_conversation_thread,
    )

    class _FakeGraph(EventGraph):
        async def events(self, payload, **kwargs):
            yield ("values", {"messages": [AIMessage(content="hello", id="ai-1")]})

    monkeypatch.setattr(runner_module, "get_workflow_graph", lambda name: _FakeGraph())

    events = [
        event
        async for event in runner_module.run_agent_stream(
            user_input="hi again",
            thread_id="api:dashboard:t3",
            agent_name="default",
        )
    ]

    assert events == [{"type": "final", "content": "hello"}]
