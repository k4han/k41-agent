from __future__ import annotations

import logging

from sqlalchemy import and_, literal, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from agent.modules.channels.contracts import InboundMessage
from agent.modules.channels.models import WebhookChat
from agent.modules.users.models import User, UserIdentity
from agent.shared.infrastructure.db.session import get_async_session_maker

logger = logging.getLogger(__name__)


async def remember_webhook_chat(message: InboundMessage) -> None:
    if (
        message.channel_name is None
        or not message.channel_id
        or len(message.channel_id) > 255
        or message.platform not in {"telegram", "zalo", "discord"}
        or (message.platform == "discord" and not message.is_private)
    ):
        return

    name = message.channel_name.strip()[:255]
    identity = (
        select(UserIdentity.id, literal(message.channel_id), literal(name))
        .join(User, User.id == UserIdentity.user_id)
        .where(
            UserIdentity.platform == message.platform,
            UserIdentity.external_id == message.user_id,
            User.is_active.is_(True),
        )
    )
    try:
        async with get_async_session_maker()() as session:
            insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
            statement = insert(WebhookChat).from_select(["identity_id", "channel_id", "name"], identity)
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[WebhookChat.identity_id, WebhookChat.channel_id],
                    set_={"name": statement.excluded.name},
                    where=and_(statement.excluded.name != "", WebhookChat.name != statement.excluded.name),
                )
            )
            await session.commit()
    except (SQLAlchemyError, RuntimeError) as exc:
        logger.warning("Could not remember %s webhook chat: %s", message.platform, type(exc).__name__)


async def list_known_webhook_chats(platforms: set[str]) -> dict[tuple[str, str], str]:
    if not platforms:
        return {}
    from agent.modules.conversations.models import ConversationThread

    async with get_async_session_maker()() as session:
        history = await session.execute(
            select(ConversationThread.platform, ConversationThread.channel_id)
            .join(UserIdentity, and_(
                UserIdentity.platform == ConversationThread.platform,
                UserIdentity.external_id == ConversationThread.user_id,
            ))
            .join(User, User.id == UserIdentity.user_id)
            .where(
                ConversationThread.platform.in_(platforms & {"telegram", "zalo"}),
                ConversationThread.kind == "user",
                ConversationThread.deleted_at.is_(None),
                ConversationThread.channel_id != "",
                User.is_active.is_(True),
            )
            .distinct()
        )
        chats = {(platform, channel_id): "" for platform, channel_id in history}

        if "telegram" in platforms:
            telegram_users = await session.scalars(
                select(UserIdentity.external_id)
                .join(User, User.id == UserIdentity.user_id)
                .where(UserIdentity.platform == "telegram", User.is_active.is_(True))
            )
            chats.update({("telegram", user_id): "" for user_id in telegram_users})

        observed = await session.execute(
            select(UserIdentity.platform, WebhookChat.channel_id, WebhookChat.name)
            .join(WebhookChat, WebhookChat.identity_id == UserIdentity.id)
            .join(User, User.id == UserIdentity.user_id)
            .where(UserIdentity.platform.in_(platforms), User.is_active.is_(True))
            .order_by(WebhookChat.id)
        )
        for platform, channel_id, name in observed:
            if name:
                chats[platform, channel_id] = name
            else:
                chats.setdefault((platform, channel_id), "")
        return chats
