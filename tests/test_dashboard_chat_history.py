"""Chat history loads independent data concurrently using the selected checkpoint."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from agent.delivery.http.dashboard.routes import conversations


@pytest.mark.asyncio
async def test_preview_history_page_skips_live_thread_lookups(monkeypatch):
    page = {"messages": [{"content": "Earlier"}], "active_checkpoint_id": "saved", "next_before": None}
    read = AsyncMock(return_value=page)
    metadata = AsyncMock(side_effect=AssertionError("Earlier pages only need messages"))
    monkeypatch.setattr(conversations, "get_thread_messages_page", read)
    monkeypatch.setattr(conversations, "get_conversation_thread", metadata)
    response = await conversations.get_chat_thread_messages(
        "thread", checkpoint_id="saved", limit=1, before=1, view="messages", tool_output="preview", admin="test",
    )
    assert response == {"thread_id": "thread", **page}
    read.assert_awaited_once_with("thread", checkpoint_id="saved", limit=1, before=1, preview_tool_outputs=True)
    metadata.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("persistence_ready", [False, True])
@pytest.mark.parametrize("has_metadata", [False, True])
async def test_chat_history_queries_overlap_and_use_resolved_checkpoint(monkeypatch, persistence_ready, has_metadata):
    from agent.bootstrap import container as container_module
    from agent.modules import agent_runtime

    thread_id = "api_dashboard_123"
    started = [set(), set()]
    ready = [asyncio.Event(), asyncio.Event()]
    expected = [3, 3 if persistence_ready else 2]

    async def synchronize(phase, name):
        started[phase].add(name)
        if len(started[phase]) == expected[phase]:
            ready[phase].set()
        await asyncio.wait_for(ready[phase].wait(), timeout=1)

    async def messages(thread, *, checkpoint_id, include_branch_metadata, limit, before):
        assert thread == thread_id
        assert checkpoint_id == "requested-checkpoint"
        assert include_branch_metadata is True
        assert limit == 100
        assert before is None
        await synchronize(0, "messages")
        return {
            "messages": [{"role": "user", "content": "hello"}],
            "active_checkpoint_id": "resolved-checkpoint", "total_messages": 1,
            "total_user_messages": 1,
            "has_more": False, "next_before": None,
        }

    async def metadata(thread):
        assert thread == thread_id
        await synchronize(0, "metadata")
        return {"agent_name": "reviewer"} if has_metadata else None

    async def workspace(thread, *, include_default):
        assert thread == thread_id
        assert include_default is False
        await synchronize(0, "workspace")
        return SimpleNamespace(model_dump=lambda: {"locator": "workspace"})

    async def permissions(thread, *, checkpoint_id, agent_name):
        assert thread == thread_id
        assert checkpoint_id == "resolved-checkpoint"
        assert agent_name == ("reviewer" if has_metadata else "default")
        await synchronize(1, "permissions")
        return [{"type": "permission_request"}]

    async def resume_error(thread, *, agent_name, checkpoint_id):
        assert thread == thread_id
        assert agent_name == ("reviewer" if has_metadata else "default")
        assert checkpoint_id == "resolved-checkpoint"
        await synchronize(1, "resume_error")
        return {"code": "execution_failed"}

    async def handoff(thread, owner):
        assert thread == thread_id
        assert owner == "admin:test_admin"
        await synchronize(1, "handoff")
        return {"id": "handoff-1"}

    container = SimpleNamespace(persistence_ready=persistence_ready)
    if persistence_ready:
        container.browser_service = SimpleNamespace(owned_handoff=handoff)
    monkeypatch.setattr(container_module, "require_active_container", lambda: container)
    monkeypatch.setattr(conversations, "get_thread_messages_page", messages)
    monkeypatch.setattr(conversations, "get_conversation_thread", metadata)
    monkeypatch.setattr(conversations, "workspace_ref_for_thread", workspace)
    monkeypatch.setattr(conversations, "get_thread_resume_error", resume_error)
    monkeypatch.setattr(agent_runtime, "get_pending_chat_requests", permissions)

    payload = await asyncio.wait_for(conversations.get_chat_thread_messages(
        thread_id, checkpoint_id="requested-checkpoint", admin="test_admin",
    ), timeout=3)

    assert payload["messages"] == [{"role": "user", "content": "hello"}]
    assert payload["active_checkpoint_id"] == "resolved-checkpoint"
    assert payload["workspace"] == {"locator": "workspace"}
    assert payload["pending_requests"] == [{"type": "permission_request"}]
    assert payload["resume_error"] == {"code": "execution_failed"}
    if persistence_ready:
        assert payload["pending_browser_handoffs"] == [{"id": "handoff-1"}]
    else:
        assert "pending_browser_handoffs" not in payload


@pytest.mark.asyncio
@pytest.mark.parametrize("error,status,detail", [
    (conversations.CheckpointNotFoundError(), 404, "Checkpoint not found."),
    (conversations.ConversationHistoryUnavailableError("History unavailable."), 503, "History unavailable."),
])
async def test_parallel_chat_history_preserves_checkpoint_errors(monkeypatch, error, status, detail):
    async def messages(*args, **kwargs):
        raise error

    async def no_metadata(*args, **kwargs):
        return None

    monkeypatch.setattr(conversations, "get_thread_messages_page", messages)
    monkeypatch.setattr(conversations, "get_conversation_thread", no_metadata)
    monkeypatch.setattr(conversations, "workspace_ref_for_thread", no_metadata)
    with pytest.raises(HTTPException) as caught:
        await conversations.get_chat_thread_messages("api_dashboard_123", checkpoint_id="missing", admin="admin")
    assert caught.value.status_code == status
    assert caught.value.detail == detail
