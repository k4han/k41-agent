"""Bound dashboard message payloads while preserving checkpoint history semantics."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from agent.delivery.http.dashboard.routes import conversations
from agent.modules.admin_auth import get_current_admin
from agent.modules.conversations import history
from agent.shared.infrastructure.cache import InMemoryCache


def checkpoint(checkpoint_id, messages, parent_id=None):
    return SimpleNamespace(
        config={"configurable": {"checkpoint_id": checkpoint_id}},
        parent_config={"configurable": {"checkpoint_id": parent_id}} if parent_id else None,
        checkpoint={"id": checkpoint_id, "channel_values": {"messages": messages}},
    )


@pytest.mark.asyncio
async def test_history_reuses_pinned_snapshot_and_fetches_full_tool_output(monkeypatch):
    from agent.bootstrap import container

    cache = InMemoryCache(maxsize=4)
    monkeypatch.setattr(container, "get_active_container", lambda: SimpleNamespace(history_snapshot_cache=cache))
    full_output = "sample log\n" * 1000
    messages = [HumanMessage(content="Question"), ToolMessage(
        id="tool-message", name="read", tool_call_id="read", content="Model text",
        artifact={"display_content": full_output},
    )]
    try:
        async with AsyncSqliteSaver.from_conn_string(":memory:") as saver:
            monkeypatch.setattr(history, "get_history_checkpointer", lambda: saver)
            read = AsyncMock(wraps=saver.aget_tuple)
            monkeypatch.setattr(saver, "aget_tuple", read)
            root = {"configurable": {"thread_id": "test-thread", "checkpoint_ns": ""}}
            saved = await saver.aput(root, {**empty_checkpoint(), "id": "first",
                                           "channel_values": {"messages": messages}}, {}, {})

            page = await history.get_thread_messages_page("test-thread", limit=1, preview_tool_outputs=True)
            [tool] = page["messages"]
            assert page["active_checkpoint_id"] == "first"
            assert tool["content"].startswith("sample log") and len(tool["content"]) < 100
            assert tool["tool_output"] == {"checkpoint_id": "first", "message_index": 1}
            assert await conversations.get_chat_tool_output("test-thread", **tool["tool_output"], admin="test") == {
                "content": full_output,
            }
            earlier = await history.get_thread_messages_page("test-thread", checkpoint_id="first", limit=1, before=1)
            assert earlier["messages"][0]["content"] == "Question"
            assert (await history.get_thread_messages_page("test-thread"))["messages"][1]["content"] == full_output
            read.assert_awaited_once()

            await saver.aput(saved, {**empty_checkpoint(), "id": "second", "channel_values": {
                "messages": [*messages, AIMessage(content="Updated head")],
            }}, {}, {})
            assert (await history.get_thread_messages_page("test-thread"))["active_checkpoint_id"] == "second"
            assert (await history.get_thread_messages_page("test-thread", checkpoint_id="first"))["total_messages"] == 2

            await saver.adelete_thread("test-thread")
            with pytest.raises(history.CheckpointNotFoundError):
                await history.get_thread_messages_page("test-thread", checkpoint_id="first")
    finally:
        cache.clear()


@pytest.fixture
def message_history(monkeypatch):
    messages = [
        message
        for index in range(126)
        for message in (
            HumanMessage(content=f"question-{index}", id=f"human-{index}"),
            AIMessage(content=f"answer-{index}", id=f"assistant-{index}"),
        )
    ]
    saved = checkpoint("saved", messages)
    checkpoints = {"saved": saved}
    state = SimpleNamespace(latest="saved")

    class Checkpointer:
        async def aget_tuple(self, config):
            selected = config["configurable"].get("checkpoint_id") or state.latest
            return checkpoints.get(selected)

        async def alist(self, config):
            for item in reversed(list(checkpoints.values())):
                yield item

    monkeypatch.setattr(history, "get_history_checkpointer", lambda: Checkpointer())
    return SimpleNamespace(messages=messages, checkpoints=checkpoints, state=state)


@pytest.mark.asyncio
async def test_pages_stay_on_selected_checkpoint_and_preserve_absolute_indices(message_history):
    latest = await history.get_thread_messages_page("thread", include_branch_metadata=True)
    assert len(latest["messages"]) == 100
    assert latest["messages"][0]["message_index"] == 152
    assert latest["messages"][-1]["message_index"] == 251
    assert latest["messages"][0]["source_checkpoint_id"] == "saved"
    assert latest["total_messages"] == 252
    assert latest["total_user_messages"] == 126
    assert latest["has_more"] is True
    assert latest["next_before"] == 152

    message_history.checkpoints["new"] = checkpoint("new", [
        *message_history.messages, HumanMessage(content="new question"), AIMessage(content="new answer"),
    ], "saved")
    message_history.state.latest = "new"
    middle = await history.get_thread_messages_page(
        "thread", checkpoint_id="saved", before=152, include_branch_metadata=True,
    )
    first = await history.get_thread_messages_page(
        "thread", checkpoint_id="saved", before=middle["next_before"], include_branch_metadata=True,
    )
    assert middle["active_checkpoint_id"] == first["active_checkpoint_id"] == "saved"
    assert middle["total_messages"] == 252
    assert middle["total_user_messages"] == first["total_user_messages"] == 126
    assert (await history.get_thread_messages_page("thread"))["total_user_messages"] == 127
    assert middle["next_before"] == 52
    assert first["has_more"] is False
    assert first["next_before"] is None
    combined = first["messages"] + middle["messages"] + latest["messages"]
    assert [message["id"] for message in combined] == [message.id for message in message_history.messages]
    assert [message["message_index"] for message in combined] == list(range(252))


@pytest.mark.asyncio
async def test_history_returns_the_model_saved_on_each_reply(message_history):
    message_history.messages[-5].response_metadata = {"model": "provider-model-a"}
    message_history.messages[-3].response_metadata = {"model_name": "provider-model-b", "model": "alias"}
    latest = await history.get_thread_messages_page("thread", limit=6)
    assert [message.get("model_name") for message in latest["messages"]] == [
        None, "provider-model-a", None, "provider-model-b", None, None,
    ]
    assert "model_name" not in latest["messages"][-1]


@pytest.mark.asyncio
async def test_only_selected_messages_are_serialized_and_enriched(message_history, monkeypatch):
    from agent.modules import agent_runtime

    serialize = history._serialize_thread_messages
    visited = []

    def serialize_page(messages, **kwargs):
        result = serialize(messages, **kwargs)
        visited.extend(result)
        return result

    enrich = AsyncMock(side_effect=lambda messages, thread_id: messages)
    monkeypatch.setattr(history, "_serialize_thread_messages", serialize_page)
    monkeypatch.setattr(agent_runtime, "enrich_delegated_calls", enrich)
    page = await history.get_thread_messages_page("thread", limit=3, before=200)
    assert len(visited) == 3
    assert visited == page["messages"]
    enrich.assert_awaited_once_with(page["messages"], "thread")
    assert page["next_before"] == 197


@pytest.mark.asyncio
@pytest.mark.parametrize("before,expected_count,next_before", [(0, 0, None), (1, 1, None), (999, 100, 152)])
async def test_message_page_boundaries(message_history, before, expected_count, next_before):
    page = await history.get_thread_messages_page("thread", before=before)
    assert len(page["messages"]) == expected_count
    assert page["next_before"] == next_before
    assert page["total_user_messages"] == 126


@pytest.mark.asyncio
async def test_missing_checkpoint_and_empty_history(message_history):
    with pytest.raises(history.CheckpointNotFoundError):
        await history.get_thread_messages_page("thread", checkpoint_id="missing")
    message_history.state.latest = "missing"
    assert await history.get_thread_messages_page("thread") == {
        "messages": [], "active_checkpoint_id": "", "total_messages": 0,
        "total_user_messages": 0,
        "has_more": False, "next_before": None,
    }


@pytest.mark.asyncio
async def test_page_preserves_branch_and_tool_metadata(message_history):
    shared = [HumanMessage(content="first"), AIMessage(content="first answer")]
    original = checkpoint("original", [*shared, HumanMessage(content="original"), AIMessage(content="old")])
    edited = checkpoint("edited", [
        *shared, HumanMessage(content="edited"),
        AIMessage(content="", tool_calls=[{"id": "call", "name": "read_file", "args": {}}]),
        ToolMessage(content="file content", tool_call_id="call", name="read_file"),
        AIMessage(content="new"),
    ])
    message_history.checkpoints.clear()
    message_history.checkpoints.update(original=original, edited=edited)
    message_history.state.latest = "edited"
    page = await history.get_thread_messages_page("thread", limit=4, include_branch_metadata=True)
    user, call, result, answer = page["messages"]
    assert user["message_index"] == 2
    assert user["branch"]["total"] == 2
    assert {option["checkpoint_id"] for option in user["branch"]["options"]} == {"original", "edited"}
    assert call["tool_calls"][0]["id"] == result["tool_call_id"] == "call"
    assert result["content"] == "file content"
    assert answer["message_index"] == 5
    assert answer["source_checkpoint_id"] == "edited"


@pytest.mark.asyncio
async def test_internal_history_still_returns_all_messages(message_history):
    messages, selected = await history.get_thread_messages_payload("thread")
    assert len(messages) == 252
    assert selected == "saved"


@pytest.fixture
def history_client(message_history, monkeypatch):
    from agent.bootstrap import container as container_module

    monkeypatch.setattr(container_module, "require_active_container", lambda: SimpleNamespace(persistence_ready=False))
    monkeypatch.setattr(conversations, "get_conversation_thread", AsyncMock(return_value=None))
    monkeypatch.setattr(conversations, "workspace_ref_for_thread", AsyncMock(return_value=None))
    monkeypatch.setattr(conversations, "get_thread_resume_error", AsyncMock(return_value=None))
    monkeypatch.setattr("agent.modules.agent_runtime.get_pending_chat_requests", AsyncMock(return_value=[]))
    app = FastAPI()
    app.include_router(conversations.router)
    app.dependency_overrides[get_current_admin] = lambda: "admin"
    with TestClient(app) as client:
        yield client


def test_http_history_defaults_to_bounded_latest_page(history_client):
    response = history_client.get("/dashboard-api/chat-history/thread")
    assert response.status_code == 200
    page = response.json()
    assert len(page["messages"]) == 100
    assert page["active_checkpoint_id"] == "saved"
    assert page["total_messages"] == 252
    assert page["total_user_messages"] == 126
    assert page["next_before"] == 152
    response = history_client.get("/dashboard-api/chat-history/thread", params={
        "checkpoint_id": page["active_checkpoint_id"], "before": page["next_before"], "limit": 25,
    })
    assert response.status_code == 200
    assert len(response.json()["messages"]) == 25
    assert response.json()["next_before"] == 127
    assert response.json()["total_user_messages"] == 126


def test_http_user_message_total_follows_selected_branch(history_client, message_history):
    message_history.checkpoints["branch"] = checkpoint("branch", [
        HumanMessage(content="branch question"), AIMessage(content="branch answer"),
    ])
    response = history_client.get("/dashboard-api/chat-history/thread", params={
        "checkpoint_id": "branch", "limit": 1,
    })
    assert response.status_code == 200
    assert response.json()["messages"][0]["role"] == "assistant"
    assert response.json()["total_user_messages"] == 1


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": -1}, {"limit": 501}, {"limit": "all"},
    {"before": -1, "checkpoint_id": "saved"}, {"before": "invalid", "checkpoint_id": "saved"},
    {"before": 100},
])
def test_http_history_rejects_invalid_pagination(history_client, params):
    assert history_client.get("/dashboard-api/chat-history/thread", params=params).status_code == 422


def test_http_history_missing_checkpoint_returns_404(history_client):
    response = history_client.get("/dashboard-api/chat-history/thread", params={"checkpoint_id": "missing"})
    assert response.status_code == 404


def test_http_history_can_read_content_and_actions_separately(history_client, monkeypatch):
    path = "/dashboard-api/chat-history/thread"
    get_actions = AsyncMock(wraps=history._checkpoint_actions)
    monkeypatch.setattr(history, "_checkpoint_actions", get_actions)
    params = {"checkpoint_id": "saved", "before": 7, "limit": 4}
    content = history_client.get(path, params={**params, "view": "messages"})
    assert content.status_code == 200
    get_actions.assert_not_awaited()
    assert [message["id"] for message in content.json()["messages"]] == [
        "assistant-1", "human-2", "assistant-2", "human-3",
    ]
    assert all("message_index" not in message for message in content.json()["messages"])

    actions = history_client.get(path, params={**params, "view": "actions"})
    assert actions.status_code == 200
    assert actions.json() == {
        "thread_id": "thread", "active_checkpoint_id": "saved", "start": 3, "end": 7,
        "actions": [
            {"message_index": index, "source_checkpoint_id": "saved", **({"parent_checkpoint_id": ""} if index % 2 == 0 else {})}
            for index in range(3, 7)
        ],
    }
    assert history_client.get(path, params={"view": "actions"}).status_code == 422
    get_actions.side_effect = history.ConversationHistoryUnavailableError("Conversation actions are temporarily unavailable.")
    assert history_client.get(path, params={**params, "view": "actions"}).status_code == 503
    assert history_client.get(path, params={**params, "view": "messages"}).json() == content.json()


@pytest.mark.asyncio
async def test_long_sqlite_history_shares_action_builds_and_detects_new_branches(monkeypatch, request):
    from agent.bootstrap import container
    from agent.modules import workflows
    from agent.shared.infrastructure.cache import InMemoryCache

    cache = InMemoryCache()
    request.addfinalizer(cache.clear)
    monkeypatch.setattr(container, "get_active_container", lambda: SimpleNamespace(cache=cache))
    # The real app has a container; enrichment is unrelated to these queries.
    monkeypatch.setattr("agent.modules.agent_runtime.enrich_delegated_calls", AsyncMock(side_effect=lambda messages, _: messages))
    project = AsyncMock(wraps=workflows.read_root_checkpoint_messages)
    with monkeypatch.context() as patch:
        patch.setattr(workflows, "read_root_checkpoint_messages", project)
        async with AsyncSqliteSaver.from_conn_string(":memory:") as saver:
            patch.setattr(history, "get_history_checkpointer", lambda: saver)
            root = {"configurable": {"thread_id": "thread", "checkpoint_ns": ""}}

            async def save(parent, checkpoint_id, messages):
                return await saver.aput(parent, {**empty_checkpoint(), "id": checkpoint_id,
                                                "channel_values": {"messages": messages}}, {}, {})

            config = root
            messages = []
            for turn in range(400):
                messages.extend((HumanMessage(content=f"Question {turn}", id=f"u-{turn}"),
                                 AIMessage(content=f"Answer {turn}", id=f"a-{turn}")))
                config = await save(config, f"{turn:04d}", messages)
                if turn == 349:
                    fork_parent = config

            page = await history.get_thread_messages_page("thread")
            assert len(page["messages"]) == 100
            project.assert_not_awaited()

            async def actions(before=None):
                return await history.get_thread_message_actions_page("thread", checkpoint_id="0399", before=before)

            latest, earlier = await asyncio.gather(actions(), actions(700))
            assert [latest["start"], earlier["start"]] == [700, 600]
            assert {entry["source_checkpoint_id"] for entry in latest["actions"][:2]} == {"0350"}
            read_ids = [checkpoint_id for call in project.await_args_list for checkpoint_id in call.args[2]]
            assert read_ids == [f"{turn:04d}" for turn in range(399)]

            project.reset_mock()
            assert await actions() == latest
            project.assert_not_awaited()

            sibling = [*messages[:700], HumanMessage(content="Edited question", id="u-350")]
            other = await save(fork_parent, "0400", sibling)
            await save(other, "0401", [*sibling, AIMessage(content="Edited answer", id="a-alternative")])
            changed = await actions()
            assert {option["checkpoint_id"] for option in changed["actions"][0]["branch"]["options"]} == {"0399", "0401"}
            read_ids = {checkpoint_id for call in project.await_args_list for checkpoint_id in call.args[2]}
            assert "0401" in read_ids
            assert "0400" not in read_ids
