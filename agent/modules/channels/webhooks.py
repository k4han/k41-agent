from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator
from sqlalchemy import delete, select, update

from agent.modules.admin_auth.models import AdminCredential
from agent.modules.channels.contracts import ChatChannelAdapter
from agent.modules.channels.destinations import list_known_webhook_chats
from agent.modules.channels.models import CustomWebhook
from agent.modules.channels.registry import get_channel_registry
from agent.modules.channels.telegram.sender import prepare_telegram_chunks
from agent.modules.notifications.service import send_notification
from agent.shared.config import get_config_service
from agent.shared.infrastructure.db.session import get_async_session_maker
from agent.shared.infrastructure.validation import is_placeholder_value
from agent.shared.integrations import IntegrationUnavailableError

WebhookPlatform = Literal["telegram", "discord", "zalo"]
WEBHOOK_PLATFORMS: tuple[WebhookPlatform, ...] = ("telegram", "discord", "zalo")
WEBHOOK_PATH_PREFIX = "/channels/custom/webhook/"
WEBHOOK_SECRET_HEADER = "X-Webhook-Secret"
MAX_MESSAGE_LENGTH = 2_000
DELIVERY_TIMEOUT_SECONDS = 15


def _validate_channel_id(platform: str | None, value: str) -> None:
    if platform == "telegram" and not re.fullmatch(r"-?[1-9][0-9]{0,19}", value):
        raise ValueError("Enter a numeric Telegram chat ID.")
    if platform == "discord" and not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise ValueError("Enter a numeric Discord channel ID.")
    if not 1 <= len(value) <= 255 or not value.isprintable() or any(c.isspace() for c in value):
        raise ValueError("Enter a chat or channel ID without spaces.")


class WebhookSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    platform: WebhookPlatform
    channel_id: str = Field(min_length=1, max_length=255)
    enabled: bool = True

    @field_validator("channel_id")
    @classmethod
    def validate_channel_id(cls, value: str, info: ValidationInfo) -> str:
        _validate_channel_id(info.data.get("platform"), value)
        return value


class WebhookDestination(BaseModel):
    platform: WebhookPlatform
    channel_id: str
    name: str


class WebhookTargetUnavailable(Exception):
    pass


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def verify_webhook_secret(webhook: CustomWebhook, secret: str | None) -> bool:
    return secret is not None and secrets.compare_digest(webhook.secret_digest, _digest(secret))


async def list_webhooks(admin_id: int) -> list[CustomWebhook]:
    async with get_async_session_maker()() as session:
        records = await session.scalars(
            select(CustomWebhook)
            .where(CustomWebhook.admin_id == admin_id)
            .order_by(CustomWebhook.id.desc())
        )
        return list(records)


async def create_webhook(admin_id: int, settings: WebhookSettings) -> tuple[CustomWebhook, str]:
    secret = secrets.token_urlsafe(32)
    webhook = CustomWebhook(
        admin_id=admin_id,
        public_id=str(uuid4()),
        secret_digest=_digest(secret),
        **settings.model_dump(),
    )
    async with get_async_session_maker()() as session:
        session.add(webhook)
        await session.commit()
    return webhook, secret


def _owned_webhook(admin_id: int, public_id: str):
    return (CustomWebhook.admin_id == admin_id, CustomWebhook.public_id == public_id)


async def _update_webhook(admin_id: int, public_id: str, values: dict) -> CustomWebhook | None:
    async with get_async_session_maker()() as session:
        webhook = await session.scalar(
            update(CustomWebhook)
            .where(*_owned_webhook(admin_id, public_id))
            .values(**values)
            .returning(CustomWebhook)
        )
        await session.commit()
        return webhook


async def update_webhook(admin_id: int, public_id: str, settings: WebhookSettings) -> CustomWebhook | None:
    return await _update_webhook(admin_id, public_id, settings.model_dump(exclude_unset=True))


async def rotate_webhook_secret(admin_id: int, public_id: str) -> tuple[CustomWebhook, str] | None:
    secret = secrets.token_urlsafe(32)
    webhook = await _update_webhook(admin_id, public_id, {"secret_digest": _digest(secret)})
    return (webhook, secret) if webhook is not None else None


async def delete_webhook(admin_id: int, public_id: str) -> bool:
    async with get_async_session_maker()() as session:
        removed = await session.scalar(
            delete(CustomWebhook)
            .where(*_owned_webhook(admin_id, public_id))
            .returning(CustomWebhook.id)
        )
        await session.commit()
        return removed is not None


async def get_enabled_webhook(public_id: str) -> CustomWebhook | None:
    async with get_async_session_maker()() as session:
        return await session.scalar(
            select(CustomWebhook)
            .join(AdminCredential, CustomWebhook.admin_id == AdminCredential.id)
            .where(
                CustomWebhook.public_id == public_id,
                CustomWebhook.enabled.is_(True),
                AdminCredential.is_active.is_(True),
            )
        )


def validate_webhook_message(platform: str, message: str) -> None:
    if not message.strip():
        raise ValueError("Message text is required.")
    try:
        message.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Message text contains invalid Unicode.") from exc
    if len(message) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Message text exceeds {MAX_MESSAGE_LENGTH} characters.")
    if platform == "telegram":
        chunks, _ = prepare_telegram_chunks(message, mode="markdown")
        if len(chunks) > 1:
            raise ValueError("Formatted message is too long for one Telegram message.")


def _ready_adapter(platform: str) -> ChatChannelAdapter | None:
    prefix = f"channels.{platform}"
    config = get_config_service()
    registry = get_channel_registry()
    if (
        not config.get_bool(f"{prefix}.enabled", True)
        or is_placeholder_value(config.get_str(f"{prefix}.bot_token").strip())
        or not registry.availability(platform).available
    ):
        return None
    try:
        adapter = registry.load_adapter(platform)
    except IntegrationUnavailableError:
        return None
    return adapter if getattr(adapter, "outbound_ready", True) else None


async def list_webhook_destinations() -> list[WebhookDestination]:
    adapters = {
        platform: adapter
        for platform in WEBHOOK_PLATFORMS
        if (adapter := _ready_adapter(platform)) is not None
    }
    chats = await list_known_webhook_chats(set(adapters))
    discord_channels = getattr(adapters.get("discord"), "list_webhook_channels", None)
    if discord_channels is not None:
        for channel_id, name in discord_channels():
            chats["discord", channel_id] = name

    destinations = []
    for (platform, channel_id), name in chats.items():
        try:
            _validate_channel_id(platform, channel_id)
        except ValueError:
            continue
        destinations.append(WebhookDestination(platform=platform, channel_id=channel_id, name=name))
    return sorted(destinations, key=lambda item: (
        item.platform, not item.name, item.name.casefold(), item.channel_id,
    ))


async def deliver_webhook_message(webhook: CustomWebhook, message: str) -> bool:
    platform = webhook.platform
    if _ready_adapter(platform) is None:
        raise WebhookTargetUnavailable

    async with asyncio.timeout(DELIVERY_TIMEOUT_SECONDS):
        return await send_notification(
            platform,
            webhook.channel_id,
            message,
            channel_id=webhook.channel_id,
            mode="markdown",
            allow_mentions=False,
        )
