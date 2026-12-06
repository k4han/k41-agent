from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from agent.modules.channels import (
    ChannelSettingField,
    ChannelSettingSection,
    InboundMessage,
    OutboundMessage,
    get_channel_registry,
)


class ReplyRecorder:
    def __init__(self) -> None:
        self.messages: list[OutboundMessage] = []

    async def __call__(self, message: OutboundMessage) -> object:
        self.messages.append(message)
        return object()


def inbound(text: str, reply: ReplyRecorder | None = None) -> InboundMessage:
    return InboundMessage(
        platform="testchat",
        user_id="user-1",
        channel_id="channel-1",
        text=text,
        is_private=True,
        reply=reply,
    )


def test_command_registry_parses_platform_command_suffix() -> None:
    from agent.modules.channels.commands import get_default_command_registry

    parsed = get_default_command_registry().parse("/code@mybot list files")

    assert parsed is not None
    assert parsed.name == "code"
    assert parsed.raw_args == "list files"
    assert parsed.args == ["list", "files"]


@pytest.mark.asyncio
async def test_public_command_bypasses_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.modules.channels import pipeline

    async def fail_auth(_: InboundMessage) -> bool:
        raise AssertionError("public command should not authenticate")

    monkeypatch.setattr(pipeline, "_authenticate", fail_auth)
    replies = ReplyRecorder()

    await pipeline.process_inbound_message(inbound("/help", replies))

    assert replies.messages
    assert "Commands:" in replies.messages[0].text


@pytest.mark.asyncio
async def test_unknown_command_replies_after_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.modules.channels import pipeline

    async def pass_auth(_: InboundMessage) -> bool:
        return True

    monkeypatch.setattr(pipeline, "_authenticate", pass_auth)
    replies = ReplyRecorder()

    await pipeline.process_inbound_message(inbound("/missing", replies))

    assert replies.messages[0].text.startswith("Unknown command: /missing")


@pytest.mark.asyncio
async def test_plain_message_routes_to_default_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.modules.channels import pipeline

    calls: list[InboundMessage] = []

    async def pass_auth(_: InboundMessage) -> bool:
        return True

    async def fake_stream(message: InboundMessage) -> None:
        calls.append(message)

    monkeypatch.setattr(pipeline, "_authenticate", pass_auth)
    monkeypatch.setattr(pipeline, "stream_default_agent_response", fake_stream)

    await pipeline.process_inbound_message(inbound("hello"))

    assert [call.text for call in calls] == ["hello"]


class FakeChannelAdapter:
    name = "fakechat"
    title = "Fake Chat"
    summary = "Fake chat adapter for tests."
    tagline = "Test platform"
    capabilities = frozenset({"chat", "outbound"})
    settings_sections = (
        ChannelSettingSection(id="authentication", title="Authentication"),
    )
    settings_schema = (
        ChannelSettingField(
            name="enabled",
            label="Fake Chat Enabled",
            input_type="boolean",
            section="authentication",
            default=True,
        ),
        ChannelSettingField(
            name="api_token",
            label="Fake Chat API Token",
            input_type="password",
            required=True,
            secret=True,
            section="authentication",
        ),
    )

    def __init__(self) -> None:
        self.sent: list[tuple[str, OutboundMessage]] = []

    def create_runner(self):
        async def runner() -> None:
            return None

        return runner

    async def send(self, destination: str, message: OutboundMessage) -> bool:
        self.sent.append((destination, message))
        return True

    async def test_connection(self) -> Any:
        return None

    async def sync_commands(self, commands) -> None:
        return None


@pytest.mark.asyncio
async def test_notification_delegates_to_registered_adapter() -> None:
    from agent.modules.notifications import send_notification

    adapter = FakeChannelAdapter()
    registry = get_channel_registry()
    registry.register(adapter, replace=True)
    try:
        ok = await send_notification("fakechat", "dest-1", "hello", mode="plain")
    finally:
        registry.unregister("fakechat")

    assert ok is True
    assert adapter.sent == [("dest-1", OutboundMessage(text="hello", mode="plain"))]


def test_dashboard_catalog_and_channels_include_adapter_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent.delivery.http.dashboard.router import router
    from agent.delivery.http.dashboard.routes import dashboard as dashboard_routes
    from agent.modules.admin_auth import get_current_admin
    from agent.shared.config import ConfigService
    from agent.shared.config.default_source import DefaultConfigSource

    async def fake_paired_identities() -> list[dict[str, object]]:
        return []

    async def mock_admin(_: Request) -> str:
        return "admin"

    monkeypatch.setattr(dashboard_routes, "paired_identities", fake_paired_identities)
    registry = get_channel_registry()
    registry.register(FakeChannelAdapter(), replace=True)
    try:
        app = FastAPI()
        app.include_router(router)
        app.state.config_service = ConfigService(sources=[DefaultConfigSource()])
        app.dependency_overrides[get_current_admin] = mock_admin
        client = TestClient(app)

        catalog = client.get("/dashboard-api/catalog").json()
        channels = client.get("/dashboard-api/channels").json()
    finally:
        registry.unregister("fakechat")

    assert any(item["name"] == "fakechat" for item in catalog["channels"])
    assert "fakechat" in channels["by_channel"]
    assert "channels.fakechat.api_token" in channels["settings"]


def test_resolve_default_agent_name_prefers_channel_agent() -> None:
    from agent.modules.agents import reload_agents
    from agent.modules.channels.agent_bridge import resolve_default_agent_name

    # The container-scoped catalog starts empty; load builtin agents first.
    reload_agents()

    # When no default_agent is configured for a platform, it should prefer "channel-agent"
    agent_name = resolve_default_agent_name("telegram")
    assert agent_name == "channel-agent"


@pytest.mark.asyncio
async def test_channel_stream_uses_chat_stream_manager_and_supports_reconnect(
    isolated_container,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import json
    from contextlib import aclosing

    from fastapi import Request

    import agent.modules.agent_runtime.runner as runner_module
    from agent.delivery.http.api.events_v2 import reconnect
    from agent.delivery.http.api.schemas import ReconnectRequest
    from agent.modules.agent_runtime import SessionManager, application_event
    from agent.modules.channels.agent_bridge import stream_agent_response

    tool_sent = asyncio.Event()
    release = asyncio.Event()

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "tool_call", "name": "read", "args": {"path": "README.md"}}
        tool_sent.set()
        await release.wait()
        yield {"type": "message", "content": "Hello ", "message_id": "m1"}
        yield {"type": "final", "content": "Hello world", "message_id": "m1"}

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)

    sent: list[OutboundMessage] = []

    async def reply(outbound: OutboundMessage):
        sent.append(outbound)
        return "status-target-1"

    thread_id = SessionManager.make_thread_id("discord", "user-1", "chan-1")
    inbound = InboundMessage(
        platform="discord",
        user_id="user-1",
        channel_id="chan-1",
        text="check readme",
        is_private=True,
        reply=reply,
    )

    task = asyncio.create_task(
        stream_agent_response(inbound, {"user_input": "check readme", "thread_id": thread_id})
    )

    async def receive():
        await asyncio.Future()

    try:
        async with asyncio.timeout(5):
            await tool_sent.wait()
            session = await isolated_container.chat_stream_manager.get_session(thread_id)
            assert session is not None
            response = await reconnect(
                ReconnectRequest(thread_id=thread_id),
                Request({"type": "http", "headers": []}, receive),
            )
            release.set()
            projected_types: list[str] = []
            async with aclosing(response.body_iterator) as chunks:
                async for line in chunks:
                    if not line.strip():
                        continue
                    projected = application_event(json.loads(line))
                    if projected:
                        projected_types.append(str(projected.get("type")))
            await task
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert "tool_call" in projected_types
    assert "final" in projected_types
    assert sent[0].text == "Processing..."
    assert any("read(" in item.text for item in sent)
    assert sent[-1] == OutboundMessage("Hello world", mode="markdown", update_target="status-target-1")


@pytest.mark.asyncio
async def test_channel_stream_replies_busy_when_thread_is_active(
    isolated_container,
) -> None:
    import asyncio

    from agent.modules.agent_runtime import SessionManager, protocol_event
    from agent.modules.channels.agent_bridge import BUSY_CHANNEL_MESSAGE, stream_agent_response

    started = asyncio.Event()
    release = asyncio.Event()

    async def active_dashboard_run(**params):
        started.set()
        await release.wait()
        yield protocol_event("custom:k41", {"type": "final", "content": "dashboard done", "projection": "ui"})

    thread_id = SessionManager.make_thread_id("telegram", "10", "20")
    await isolated_container.chat_stream_manager.get_or_create_session(
        thread_id, {"user_input": "from dashboard"}, run_fn=active_dashboard_run,
    )
    await asyncio.wait_for(started.wait(), timeout=2)

    sent: list[OutboundMessage] = []

    async def reply(outbound: OutboundMessage):
        sent.append(outbound)
        return "status-target"

    inbound = InboundMessage(
        platform="telegram",
        user_id="10",
        channel_id="20",
        text="from telegram",
        is_private=True,
        reply=reply,
    )
    try:
        await stream_agent_response(inbound, {"user_input": "from telegram", "thread_id": thread_id})
    finally:
        release.set()
        session = await isolated_container.chat_stream_manager.get_session(thread_id)
        if session and session.task:
            await asyncio.gather(session.task, return_exceptions=True)

    assert sent[-1] == OutboundMessage(BUSY_CHANNEL_MESSAGE, mode="plain", update_target="status-target")


@pytest.mark.asyncio
async def test_channel_stream_surfaces_cancellation_from_dashboard_stop(
    isolated_container,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import agent.modules.agent_runtime.runner as runner_module
    from agent.modules.agent_runtime import SessionManager
    from agent.modules.channels.agent_bridge import stream_agent_response

    started = asyncio.Event()

    async def hanging_run_agent_stream(**kwargs):
        started.set()
        await asyncio.Event().wait()
        yield {"type": "final", "content": "never"}

    monkeypatch.setattr(runner_module, "run_agent_stream", hanging_run_agent_stream)

    sent: list[OutboundMessage] = []

    async def reply(outbound: OutboundMessage):
        sent.append(outbound)
        return "status-target"

    thread_id = SessionManager.make_thread_id("zalo", "u1", "c1")
    inbound = InboundMessage(
        platform="zalo",
        user_id="u1",
        channel_id="c1",
        text="long task",
        is_private=True,
        reply=reply,
    )
    task = asyncio.create_task(
        stream_agent_response(inbound, {"user_input": "long task", "thread_id": thread_id})
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    session = await isolated_container.chat_stream_manager.get_session(thread_id)
    assert session is not None
    session.cancel(force=True)
    await asyncio.wait_for(task, timeout=2)

    assert sent[-1] == OutboundMessage("Chat execution stopped.", mode="plain", update_target="status-target")


@pytest.mark.asyncio
async def test_channel_stream_tolerates_status_edit_failure_and_closes_fallback_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.bootstrap.container as container_module
    import agent.modules.agent_runtime.runner as runner_module
    import agent.modules.channels.agent_bridge as agent_bridge
    from agent.modules.agent_runtime import ChatStreamManager, SessionManager
    from agent.modules.channels.agent_bridge import stream_agent_response

    async def fake_run_agent_stream(**kwargs):
        yield {"type": "tool_call", "name": "read", "args": {"path": "README.md"}}
        yield {"type": "final", "content": "Done"}

    monkeypatch.setattr(runner_module, "run_agent_stream", fake_run_agent_stream)
    monkeypatch.setattr(container_module, "get_active_container", lambda: None)
    monkeypatch.setattr(
        agent_bridge,
        "get_chat_stream_manager",
        lambda: (_ for _ in ()).throw(RuntimeError("no active container")),
    )

    created_managers: list[ChatStreamManager] = []
    original_init = ChatStreamManager.__init__

    def tracked_init(self):
        original_init(self)
        created_managers.append(self)

    monkeypatch.setattr(agent_bridge.ChatStreamManager, "__init__", tracked_init)

    sent: list[OutboundMessage] = []

    async def reply(outbound: OutboundMessage):
        sent.append(outbound)
        if outbound.update_target is not None and outbound.text.startswith("Processing...\n-"):
            raise RuntimeError("transient edit error")
        return "status-target"

    thread_id = SessionManager.make_thread_id("discord", "u2", "c2")
    inbound = InboundMessage(
        platform="discord",
        user_id="u2",
        channel_id="c2",
        text="hello",
        is_private=True,
        reply=reply,
    )
    await stream_agent_response(inbound, {"user_input": "hello", "thread_id": thread_id})

    assert sent[-1] == OutboundMessage("Done", mode="markdown", update_target="status-target")
    assert len(created_managers) == 1
    assert created_managers[0].closing is True
    assert await created_managers[0].get_session(thread_id) is None
