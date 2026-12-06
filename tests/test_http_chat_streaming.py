import asyncio
import importlib
import json
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anyio
import pytest
from langchain_core.messages import AIMessage, RemoveMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, MessagesState, StateGraph
from starlette.requests import ClientDisconnect, Request

from agent.delivery.http.api.schemas import ChatRequest
from agent.delivery.http.common import streaming
from agent.modules.agent_runtime import runner
from agent.modules.agent_runtime.chat_stream_manager import ChatStreamManager
from agent.modules.agent_runtime.protocol import application_event, protocol_event
from agent.modules.conversations import history


api = importlib.import_module("agent.delivery.http.api.router")
events_api = importlib.import_module("agent.delivery.http.api.events_v2")


def connected_request(headers=()):
    return Request({"type": "http", "headers": list(headers)}, asyncio.Queue().get)


@pytest.mark.asyncio
async def test_v1_resume_stream_delivers_text_before_the_final_event(monkeypatch):
    manager = ChatStreamManager()
    proceed = asyncio.Event()

    async def run(**params):
        updates = [
            {"type": "thinking", "content": "private reasoning"},
            {"type": "message", "content": "Live ", "message_id": "reply"},
            {"type": "message", "content": "text", "message_id": "reply"},
            {"type": "final", "content": "Live text", "message_id": "lc_run--reply"},
            {"type": "final", "content": " and a final-only message", "message_id": "another-reply"},
        ]
        for index, update in enumerate(updates):
            yield protocol_event("custom:k41", {**update, "projection": "ui"})
            if index == 1:
                await proceed.wait()

    session = await manager.get_or_create_session("resuming", {}, run_fn=run)

    async def prepare(*args, **kwargs):
        return {"thread_id": session.thread_id}

    async def accept(*args, **kwargs):
        return session

    monkeypatch.setattr(api, "prepare_run_params", prepare)
    monkeypatch.setattr(api, "accept_chat_response", accept)
    request = ChatRequest(message="", resume_payload={"action": "browser_handoff", "handoff_id": "test", "decision": "return"})
    try:
        response = await api.chat_stream(request, connected_request(), admin="test")
        async with aclosing(response.body_iterator) as chunks:
            assert await asyncio.wait_for(anext(chunks), 1) == "Live "
            assert not session.done
            proceed.set()
            assert [chunk async for chunk in chunks] == ["text", " and a final-only message"]
    finally:
        proceed.set()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_idle_ndjson_heartbeats_preserve_slow_run_and_replay(monkeypatch):
    monkeypatch.setattr(streaming, "STREAM_HEARTBEAT_SECONDS", 0.01)
    manager = ChatStreamManager()
    proceed = asyncio.Event()
    starts = []

    async def run(**params):
        starts.append(params)
        await proceed.wait()
        yield protocol_event("custom:k41", {"type": "final", "content": "done", "projection": "ui"})

    session = await manager.get_or_create_session("heartbeat", {}, run_fn=run)
    response = events_api.stream_response(connected_request(), session)
    try:
        async with aclosing(response.body_iterator) as chunks:
            for _ in range(3):
                assert await asyncio.wait_for(anext(chunks), 1) == "\n"
            assert len(starts) == 1
            assert session.last_seq == 0
            assert not session.task.done()
            proceed.set()
            event = json.loads(await asyncio.wait_for(anext(chunks), 1))
            assert event["seq"] == 1
            assert [chunk async for chunk in chunks] == []
        assert not session.queues
        replay = events_api.stream_response(connected_request(), session)
        assert [json.loads(chunk) async for chunk in replay.body_iterator] == [event]
    finally:
        proceed.set()
        await response.body_iterator.aclose()
        await manager.shutdown()


@pytest.mark.asyncio
async def test_dashboard_stream_defers_large_output_and_preserves_full_replay(monkeypatch, isolated_container):
    manager = ChatStreamManager()
    output = "sample output\n" * 1000 + "\nCommand exited with code 2."
    thread_id = "deferred"
    config = {"configurable": {"thread_id": thread_id}}

    async def work(state):
        return {"messages": [ToolMessage(content=output, id="saved", tool_call_id="call", name="bash", status="error")]}

    async def finish(state):
        return {"messages": [RemoveMessage(id="saved"), AIMessage(content="Finished.")]}

    builder = StateGraph(MessagesState)
    builder.add_node(work)
    builder.add_node(finish)
    builder.add_edge(START, "work")
    builder.add_edge("work", "finish")
    builder.add_edge("finish", END)

    async with AsyncSqliteSaver.from_conn_string(":memory:") as saver:
        graph = builder.compile(checkpointer=saver)
        monkeypatch.setattr(runner, "get_workflow_graph", lambda name: graph)
        monkeypatch.setattr(runner, "_record_conversation_thread", AsyncMock(return_value=None))
        monkeypatch.setattr("agent.modules.agents.get_catalog_service", lambda: SimpleNamespace(
            get_agent=lambda name: SimpleNamespace(graph_type="react_agent"),
        ))
        monkeypatch.setattr(events_api, "get_chat_stream_manager", lambda: manager)
        monkeypatch.setattr(history, "get_history_checkpointer", lambda: saver)

        session = await manager.get_or_create_session(thread_id, {"thread_id": thread_id, "user_input": "Run a tool."})
        try:
            preview_request = connected_request(((b"x-k41-tool-output", b"preview"),))
            preview = events_api.stream_response(preview_request, session)
            events = [json.loads(chunk) async for chunk in preview.body_iterator if chunk.strip()]
            assert all(event["method"] != "values" for event in events)
            assert json.dumps(output) not in json.dumps(events)
            [finished] = [event for event in events if event["method"] == "tools"]
            assert finished["params"]["data"]["output"] == {"name": "bash", "status": "error"}
            [(seq, result)] = [(event["seq"], projected) for event in events
                               if (projected := application_event(event)) and projected["type"] == "tool_result"]
            assert len(result["content"]) < 256
            assert result["content"].endswith("Command exited with code 2.")
            assert result["status"] == "error"
            reference = result["tool_output"]
            assert reference == {"run_id": session.run_id, "seq": seq, "message_id": "saved"}

            resumed = events_api.stream_response(preview_request, session, after_seq=finished["seq"])
            assert [json.loads(chunk) async for chunk in resumed.body_iterator if chunk.strip()] == [
                event for event in events if event["seq"] > finished["seq"]
            ]
            replay = events_api.stream_response(connected_request(), session)
            records = [json.loads(chunk) async for chunk in replay.body_iterator if chunk.strip()]
            assert any(message["content"] == output for record in records if record["method"] == "values"
                       for message in record["params"]["data"]["messages"])
            original = application_event(next(record for record in records if record["seq"] == seq))
            assert original["content"] == output
            assert "tool_output" not in original
            assert await events_api.get_stream_tool_output(thread_id, **reference) == {"content": output}

            await manager.remove_session(thread_id, session)
            compacted = await saver.aget_tuple(config)
            assert compacted.metadata["k41_stream_run_id"] == session.run_id
            assert all(message.id != "saved" for message in compacted.checkpoint["channel_values"]["messages"])
            saved = await saver.aget_tuple(compacted.parent_config)
            await graph.aupdate_state(
                {**saved.parent_config, "metadata": {"k41_stream_run_id": "another-run"}},
                {"messages": [ToolMessage(content="Another branch result", id="saved", tool_call_id="call", name="bash")]},
                as_node="work",
            )
            assert (await saver.aget_tuple(config)).metadata["k41_stream_run_id"] == "another-run"
            assert await events_api.get_stream_tool_output(thread_id, **reference) == {"content": output}
        finally:
            await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
@pytest.mark.parametrize("background", [False, True])
async def test_disconnect_closes_silent_stream(monkeypatch, spec_version, background):
    monkeypatch.setattr(streaming, "DISCONNECT_POLL_SECONDS", 0.01)
    started = asyncio.Event()
    closed = asyncio.Event()
    disconnect = asyncio.Event()
    manager = ChatStreamManager()

    async def prepare(*args, **kwargs):
        return {}

    async def run(**params):
        try:
            started.set()
            await asyncio.Event().wait()
            yield protocol_event("custom:k41", {"type": "final"}) if background else "unreachable"
        finally:
            closed.set()

    async def receive():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            assert not message.get("body")

    monkeypatch.setattr(api, "prepare_run_params", prepare)
    monkeypatch.setattr(api, "run_agent", run)
    scope = {"type": "http", "headers": [], "asgi": {"spec_version": spec_version}}
    request = Request(scope, receive)
    if background:
        session = await manager.get_or_create_session("silent-disconnect", {}, run_fn=run)
        response = events_api.stream_response(request, session)
    else:
        response = await api.chat_stream(ChatRequest(message="hello"), request, admin="test")
    task = asyncio.create_task(response(scope, receive, send))
    try:
        await asyncio.wait_for(started.wait(), 1)
        disconnect.set()
        await asyncio.wait_for(task, 1)
        if background:
            assert not session.queues
            assert not session.task.done()
            assert not closed.is_set()
        else:
            assert closed.is_set()
    finally:
        disconnect.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_send_failure_closes_transport_iterator(monkeypatch, background):
    started = asyncio.Event()
    closed = asyncio.Event()
    proceed = asyncio.Event()
    manager = ChatStreamManager()

    async def run(**params):
        try:
            started.set()
            yield protocol_event("custom:k41", {"type": "message", "content": "first"}) if background else "first"
            await proceed.wait()
        finally:
            closed.set()

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        if message["type"] == "http.response.body":
            raise OSError("Client disconnected")

    scope = {"type": "http", "headers": [], "asgi": {"spec_version": "2.4"}}
    request = Request(scope, receive)
    if background:
        session = await manager.get_or_create_session("send-failure", {}, run_fn=run)
        response = events_api.stream_response(request, session)
    else:
        async def prepare(*args, **kwargs):
            return {}

        monkeypatch.setattr(api, "prepare_run_params", prepare)
        monkeypatch.setattr(api, "run_agent", run)
        response = await api.chat_stream(ChatRequest(message="hello"), request, admin="test")
    try:
        with pytest.raises(ClientDisconnect):
            await asyncio.wait_for(response(scope, receive, send), 1)
        assert started.is_set()
        if background:
            assert not session.queues
            assert not session.task.done()
            assert not closed.is_set()
        else:
            assert closed.is_set()
    finally:
        proceed.set()
        await manager.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_producer_keeps_cancel_scope_in_one_task(monkeypatch, cancel):
    monkeypatch.setattr(streaming, "STREAM_HEARTBEAT_SECONDS", 0.01)
    proceed = asyncio.Event()

    async def source():
        with anyio.CancelScope():
            yield "first"
            await proceed.wait()
            yield "last"

    async with aclosing(streaming.stream_chat_chunks(source(), connected_request(), heartbeat="\n")) as chunks:
        assert await anext(chunks) == "first"
        assert await asyncio.wait_for(anext(chunks), 1) == "\n"
        if cancel:
            return
        proceed.set()
        assert await asyncio.wait_for(anext(chunks), 1) == "last"
        assert [chunk async for chunk in chunks] == []


@pytest.mark.asyncio
async def test_burst_stream_preserves_order_without_per_chunk_disconnect_polls(monkeypatch):
    monkeypatch.setattr(streaming, "DISCONNECT_POLL_SECONDS", 60)
    request = connected_request()
    is_disconnected = request.is_disconnected
    polls = 0

    async def count_polls():
        nonlocal polls
        polls += 1
        return await is_disconnected()

    monkeypatch.setattr(request, "is_disconnected", count_polls)
    expected = [str(index) for index in range(256)]

    async def source():
        for chunk in expected:
            yield chunk

    assert [chunk async for chunk in streaming.stream_chat_chunks(source(), request)] == expected
    assert polls == 1


@pytest.mark.asyncio
async def test_burst_stream_keeps_bounded_read_ahead_and_closes():
    produced = 0
    closed = asyncio.Event()

    async def source():
        nonlocal produced
        try:
            for index in range(10000):
                produced += 1
                yield str(index)
        finally:
            closed.set()

    async with aclosing(streaming.stream_chat_chunks(source(), connected_request())) as chunks:
        assert await anext(chunks) == "0"
        await asyncio.sleep(0)
        assert produced < 10000
        assert not closed.is_set()
    assert closed.is_set()


@pytest.mark.asyncio
async def test_disconnect_closes_busy_stream(monkeypatch):
    monkeypatch.setattr(streaming, "DISCONNECT_POLL_SECONDS", 0.01)
    disconnect = asyncio.Event()
    closed = asyncio.Event()

    async def receive():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def source():
        try:
            while True:
                yield "chunk"
        finally:
            closed.set()

    async def drain(chunks):
        async for chunk in chunks:
            assert chunk == "chunk"
            await asyncio.sleep(0)

    request = Request({"type": "http"}, receive)
    async with aclosing(streaming.stream_chat_chunks(source(), request)) as chunks:
        assert await anext(chunks) == "chunk"
        disconnect.set()
        await asyncio.wait_for(drain(chunks), 1)
    assert closed.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("chunk_count", [1, 256])
async def test_producer_error_is_forwarded_and_closed(chunk_count):
    closed = asyncio.Event()

    async def source():
        try:
            for index in range(chunk_count):
                yield str(index)
            raise ValueError("broken stream")
        finally:
            closed.set()

    async with aclosing(streaming.stream_chat_chunks(source(), connected_request())) as chunks:
        for index in range(chunk_count):
            assert await anext(chunks) == str(index)
        with pytest.raises(ValueError, match="broken stream"):
            await asyncio.wait_for(anext(chunks), 1)
    assert closed.is_set()
