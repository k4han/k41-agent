from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from threading import Event
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agent.bootstrap.app import create_app
from agent.delivery.http.custom_webhook import MAX_BODY_BYTES
from agent.modules.admin_auth import auth
from agent.modules.admin_auth.models import AdminCredential
from agent.modules.channels import webhooks
from agent.modules.channels.contracts import InboundMessage
from agent.modules.channels.discord.adapter import DiscordChannelAdapter
from agent.modules.channels.models import CustomWebhook
from agent.modules.channels.pipeline import process_inbound_message
from agent.modules.channels.telegram.adapter import TelegramChannelAdapter
from agent.modules.channels.zalo import adapter as zalo
from agent.modules.conversations.models import ConversationThread
from agent.modules.users import User, UserIdentity, get_pairing_service
from agent.shared.infrastructure.db.engine import close_async_engine, initialize_async_engine
from agent.shared.infrastructure.db.session import get_async_session_maker

MANAGEMENT_PATH = "/dashboard-api/channels/webhooks"
DESTINATION = {"name": "Build alerts", "platform": "zalo", "channel_id": "room-42"}


@pytest.fixture
def webhook_app(isolated_container, monkeypatch):
    monkeypatch.setattr(auth, "get_secret_key", lambda: "custom-webhook-test-signing-secret")
    original_get_str = isolated_container.config_service.get_str

    def get_str(key, default=""):
        if key.startswith("channels.") and key.endswith(".bot_token"):
            return "test-bot-token"
        return original_get_str(key, default)

    monkeypatch.setattr(isolated_container.config_service, "get_str", get_str)

    telegram_send = AsyncMock(return_value=object())
    telegram = TelegramChannelAdapter()
    telegram.set_bot(SimpleNamespace(send_message=telegram_send))
    discord = DiscordChannelAdapter()
    discord_send = AsyncMock()
    discord_client = SimpleNamespace(
        get_channel=Mock(return_value=SimpleNamespace(send=discord_send)),
        is_ready=lambda: True,
        guilds=[],
    )
    discord.set_client(discord_client)
    no_mentions = object()
    discord_module = ModuleType("discord")
    discord_module.AllowedMentions = SimpleNamespace(none=lambda: no_mentions)
    monkeypatch.setitem(sys.modules, "discord", discord_module)
    zalo_send = AsyncMock(return_value=[object()])
    monkeypatch.setattr(zalo, "send_zalo_message", zalo_send)

    for adapter in (telegram, discord, zalo.ZaloChannelAdapter()):
        isolated_container.channel_registry.register(adapter)

    @asynccontextmanager
    async def lifespan(app):
        await initialize_async_engine(container=isolated_container)
        try:
            async with get_async_session_maker()() as session:
                admins = [
                    AdminCredential(username=username, password_hash="unused")
                    for username in ("primary", "secondary")
                ]
                session.add_all(admins)
                await session.commit()
                app.state.tokens = [
                    auth.create_access_token({"sub": str(admin.id), "ver": admin.session_version})
                    for admin in admins
                ]
            yield
        finally:
            await close_async_engine(container=isolated_container)

    bootstrap = replace(isolated_container.bootstrap_config, enable_dashboard=True)
    app = create_app(bootstrap_config=bootstrap, container=isolated_container)
    app.router.lifespan_context = lifespan
    with TestClient(app) as client:
        client.cookies.set("admin_token", app.state.tokens[0])
        initial = client.get(MANAGEMENT_PATH)
        assert initial.status_code == 200
        yield SimpleNamespace(
            client=client,
            csrf={"X-CSRF-Token": initial.headers["X-CSRF-Token"]},
            tokens=app.state.tokens,
            send_zalo=zalo_send,
            send_telegram=telegram_send,
            telegram=telegram,
            discord=discord,
            discord_client=discord_client,
            send_discord=discord_send,
            no_mentions=no_mentions,
        )


def _create(webhook_app, **changes):
    response = webhook_app.client.post(
        MANAGEMENT_PATH, json={**DESTINATION, **changes}, headers=webhook_app.csrf,
    )
    assert response.status_code == 201, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def _post(webhook_app, webhook, **body):
    return webhook_app.client.post(
        webhook["path"], headers={"X-Webhook-Secret": webhook["secret"]}, **body,
    )


def test_management_is_authenticated_and_scoped_to_owner(webhook_app):
    client = webhook_app.client
    assert client.post(MANAGEMENT_PATH, json=DESTINATION).status_code == 403
    client.cookies.delete("admin_token")
    assert client.get(MANAGEMENT_PATH).status_code == 401
    assert client.post(MANAGEMENT_PATH, json=DESTINATION, headers=webhook_app.csrf).status_code == 401
    client.cookies.set("admin_token", webhook_app.tokens[0])
    created = _create(webhook_app)
    public = {key: value for key, value in created.items() if key != "secret"}
    assert client.get(MANAGEMENT_PATH).json() == {"webhooks": [public]}

    async def read_digest():
        async with get_async_session_maker()() as session:
            return await session.scalar(select(CustomWebhook.secret_digest))

    digest = webhook_app.client.portal.call(read_digest)
    assert digest != created["secret"]
    assert len(digest) == 64

    client.cookies.set("admin_token", webhook_app.tokens[1])
    path = f"{MANAGEMENT_PATH}/{created['id']}"
    assert client.get(MANAGEMENT_PATH).json() == {"webhooks": []}
    assert client.put(path, json=DESTINATION, headers=webhook_app.csrf).status_code == 404
    assert client.post(f"{path}/rotate-secret", headers=webhook_app.csrf).status_code == 404
    assert client.delete(path, headers=webhook_app.csrf).status_code == 404
    assert client.get(created["path"], headers={"Accept": "text/html"}).status_code == 405


def test_destination_picker_combines_existing_chats_and_sendable_discord_rooms(webhook_app):
    client = webhook_app.client
    path = f"{MANAGEMENT_PATH}/destinations"

    async def seed_chats():
        async with get_async_session_maker()() as session:
            user = User()
            inactive = User(is_active=False)
            session.add_all([user, inactive])
            await session.flush()
            session.add_all([
                UserIdentity(platform="telegram", external_id="17", user_id=user.id),
                UserIdentity(platform="zalo", external_id="paired-user", user_id=user.id),
                UserIdentity(platform="zalo", external_id="inactive-user", user_id=inactive.id),
                ConversationThread(
                    thread_id="old-history-1", platform="zalo",
                    user_id="paired-user", channel_id="old-room",
                ),
                ConversationThread(
                    thread_id="old-history-2", platform="zalo",
                    user_id="paired-user", channel_id="old-room",
                ),
                ConversationThread(
                    thread_id="old-history-3", platform="zalo",
                    user_id="inactive-user", channel_id="inactive-room",
                ),
            ])
            await session.commit()
        await process_inbound_message(
            InboundMessage("telegram", "17", "-10042", "hello", False, channel_name="Build chat"),
            adapter=webhook_app.telegram,
        )
        await process_inbound_message(
            InboundMessage("telegram", "unpaired", "-10043", "hello", False, channel_name="Other chat"),
            adapter=webhook_app.telegram,
        )

    client.portal.call(seed_chats)
    member = object()
    allowed = SimpleNamespace(view_channel=True, send_messages=True)
    read_only = SimpleNamespace(view_channel=True, send_messages=False)
    hidden = SimpleNamespace(view_channel=False, send_messages=True)
    rooms = [
        SimpleNamespace(id=42, name="alerts", permissions_for=Mock(return_value=allowed)),
        SimpleNamespace(id=43, name="read-only", permissions_for=Mock(return_value=read_only)),
        SimpleNamespace(id=44, name="hidden", permissions_for=Mock(return_value=hidden)),
    ]
    webhook_app.discord_client.guilds = [SimpleNamespace(name="Engineering", me=member, text_channels=rooms)]

    result = client.get(path)
    assert result.status_code == 200
    assert result.json() == {"destinations": [
        {"platform": "discord", "channel_id": "42", "name": "Engineering / #alerts"},
        {"platform": "telegram", "channel_id": "-10042", "name": "Build chat"},
        {"platform": "telegram", "channel_id": "17", "name": ""},
        {"platform": "zalo", "channel_id": "old-room", "name": ""},
    ]}
    rooms[0].permissions_for.assert_called_once_with(member)
    webhook_app.telegram.set_bot(None)
    assert all(item["platform"] != "telegram" for item in client.get(path).json()["destinations"])
    client.cookies.delete("admin_token")
    assert client.get(path).status_code == 401


def test_pairing_remembers_the_zalo_chat_id_and_unpairing_hides_it(webhook_app):
    async def pair_zalo():
        pairing = get_pairing_service()
        code, _ = await pairing.create_pairing_root_user_and_code()
        await zalo.handle_zalo_update({
            "event_name": "message.text.received",
            "message": {
                "from": {"id": "zalo-user", "display_name": "Zalo operator"},
                "chat": {"id": "zalo-chat", "chat_type": "PRIVATE"},
                "text": f"/pair {code}",
            },
        })
        identity = await pairing.get_or_create_identity("zalo", "zalo-user")
        assert identity.user_id is not None
        return identity.id

    client = webhook_app.client
    identity = client.portal.call(pair_zalo)
    path = f"{MANAGEMENT_PATH}/destinations"
    assert client.get(path).json() == {
        "destinations": [{"platform": "zalo", "channel_id": "zalo-chat", "name": "Zalo operator"}],
    }
    created = _create(webhook_app, channel_id="zalo-chat")
    assert _post(webhook_app, created, json={"text": "Ready"}).status_code == 200
    webhook_app.send_zalo.assert_awaited_with("zalo-chat", "Ready", mode="markdown")

    client.portal.call(lambda: get_pairing_service().unpair_identity(identity))
    assert client.get(path).json() == {"destinations": []}


def test_update_rotate_disable_and_delete_without_changing_url(webhook_app):
    client = webhook_app.client
    created = _create(webhook_app)
    path = f"{MANAGEMENT_PATH}/{created['id']}"
    rotated = client.post(f"{path}/rotate-secret", headers=webhook_app.csrf)
    assert rotated.status_code == 200
    assert rotated.headers["Cache-Control"] == "no-store"
    new = rotated.json()
    assert new["path"] == created["path"]
    assert new["secret"] != created["secret"]
    assert _post(webhook_app, created, json={"text": "Old key"}).status_code == 401

    disabled = client.put(
        path, json={**DESTINATION, "channel_id": "new-chat", "enabled": False}, headers=webhook_app.csrf,
    )
    assert disabled.status_code == 200
    assert disabled.json()["path"] == created["path"]
    assert "secret" not in disabled.json()
    edited = client.put(
        path, json={**DESTINATION, "name": "Updated alerts"}, headers=webhook_app.csrf,
    )
    assert edited.status_code == 200
    assert edited.json()["enabled"] is False
    assert _post(webhook_app, new, json={"text": "Disabled"}).status_code == 404

    assert client.put(
        path, json={**DESTINATION, "channel_id": "new-chat", "enabled": True}, headers=webhook_app.csrf,
    ).status_code == 200
    assert _post(webhook_app, new, json={"text": "Enabled"}).json() == {"status": "sent"}
    webhook_app.send_zalo.assert_awaited_once_with("new-chat", "Enabled", mode="markdown")
    assert client.delete(path, headers=webhook_app.csrf).status_code == 204
    assert _post(webhook_app, new, json={"text": "Deleted"}).status_code == 404


@pytest.mark.parametrize("content_type", ["text/plain; charset=utf-8", "text/markdown", "application/json"])
def test_direct_content_reaches_destination_unchanged(webhook_app, content_type):
    created = _create(webhook_app)
    message = " **Build** complete\n{{order.id}} \U0001F680\n"
    headers = {"X-Webhook-Secret": created["secret"], "Content-Type": content_type}
    webhook_app.client.cookies.delete("admin_token")
    body = (
        {"json": {"text": message, "channel_id": "other-room"}}
        if content_type == "application/json"
        else {"content": message.encode("utf-8")}
    )
    response = webhook_app.client.post(created["path"], headers=headers, **body)
    assert response.status_code == 200
    assert response.json() == {"status": "sent"}
    webhook_app.send_zalo.assert_awaited_once_with("room-42", message, mode="markdown")


def test_telegram_and_discord_use_channel_ids_and_discord_suppresses_mentions(webhook_app):
    telegram = _create(webhook_app, platform="telegram", channel_id="-100123")
    discord = _create(webhook_app, platform="discord", channel_id="123456789012345678")
    assert _post(webhook_app, telegram, json={"text": "**Build**"}).status_code == 200
    webhook_app.send_telegram.assert_awaited_once_with(
        chat_id="-100123", text="<b>Build</b>", parse_mode="HTML",
    )

    assert _post(webhook_app, discord, json={"text": "**Build** @everyone"}).status_code == 200
    webhook_app.discord._client.get_channel.assert_called_once_with(123456789012345678)
    webhook_app.send_discord.assert_awaited_once_with(
        "**Build** @everyone", allowed_mentions=webhook_app.no_mentions,
    )


def test_invalid_auth_does_not_read_body_and_unknown_webhooks_return_404(webhook_app):
    created = _create(webhook_app)

    def body():
        pytest.fail("An unauthenticated request must not read the body.")
        yield b""

    assert webhook_app.client.post(created["path"], content=body()).status_code == 401
    assert webhook_app.client.post(
        created["path"], headers={"X-Webhook-Secret": "incorrect"}, content=body(),
    ).status_code == 401
    for webhook_id in (uuid4(), "not-a-uuid"):
        assert webhook_app.client.post(f"{webhooks.WEBHOOK_PATH_PREFIX}{webhook_id}").status_code == 404
    webhook_app.send_zalo.assert_not_called()


@pytest.mark.parametrize(("content_type", "body", "status"), [
    ("application/octet-stream", b"data", 415),
    ("text/plain", b"\xff", 400),
    ("application/json", b"{", 400),
    ("application/json", b'{"text":"ok","number":NaN}', 400),
    ("application/json", b'{"text":"\\ud800"}', 422),
    ("application/json", b'{"text":42}', 422),
    ("application/json", b"[]", 422),
    ("text/plain", b"  \n ", 422),
    ("text/plain", b"x" * 2001, 422),
    ("text/plain", b"x" * (MAX_BODY_BYTES + 1), 413),
])
def test_invalid_bodies_are_rejected_without_delivery(webhook_app, content_type, body, status):
    created = _create(webhook_app)
    response = webhook_app.client.post(
        created["path"], content=body,
        headers={"Content-Type": content_type, "X-Webhook-Secret": created["secret"]},
    )
    assert response.status_code == status
    webhook_app.send_zalo.assert_not_called()


def test_oversized_stream_stops_reading_as_soon_as_it_crosses_the_limit(webhook_app):
    webhook = _create(webhook_app)

    async def body():
        yield b"x" * MAX_BODY_BYTES
        yield b"x"
        pytest.fail("The body should not be read past the size limit.")

    async def post_stream():
        transport = httpx.ASGITransport(app=webhook_app.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.post(
                webhook["path"], content=body(),
                headers={"Content-Type": "text/plain", "X-Webhook-Secret": webhook["secret"]},
            )

    response = webhook_app.client.portal.call(post_stream)
    assert response.status_code == 413
    webhook_app.send_zalo.assert_not_called()


def test_telegram_rejects_expansion_that_would_be_split(webhook_app):
    webhook = _create(webhook_app, platform="telegram", channel_id="42")
    assert _post(webhook_app, webhook, json={"text": "&" * 2000}).status_code == 422
    webhook_app.send_telegram.assert_not_called()


def test_destination_failure_and_inactive_bot_are_reported(webhook_app):
    telegram = _create(webhook_app, platform="telegram", channel_id="42")
    webhook_app.telegram.set_bot(None)
    assert _post(webhook_app, telegram, json={"text": "Inactive"}).status_code == 503
    zalo_webhook = _create(webhook_app)
    webhook_app.send_zalo.return_value = []
    assert _post(webhook_app, zalo_webhook, json={"text": "Failure"}).status_code == 502


def test_timeout_returns_504_and_cancels_send(webhook_app, monkeypatch):
    created = _create(webhook_app)
    cancelled = Event()

    async def slow_send(*args, **kwargs):
        try:
            await anyio.sleep_forever()
        finally:
            cancelled.set()

    webhook_app.send_zalo.side_effect = slow_send
    monkeypatch.setattr(webhooks, "DELIVERY_TIMEOUT_SECONDS", 0.01)
    assert _post(webhook_app, created, json={"text": "Slow send"}).status_code == 504
    assert cancelled.is_set()
