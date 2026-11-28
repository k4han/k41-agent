from __future__ import annotations

import logging
from typing import Any

from agent.modules.channels.agent_bridge import (
    MAX_VISIBLE_TOOL_CALLS,
    STATUS_EDIT_INTERVAL_SECONDS,
    format_status_text,
    stream_agent_response,
)
from agent.modules.channels.contracts import InboundMessage, OutboundMessage
from agent.modules.channels.telegram.sender import send_telegram_response

logger = logging.getLogger(__name__)

_format_status_text = format_status_text


async def handle_streaming_response(message: Any, params: dict[str, Any]) -> None:
    """Handle agent execution and stream UI updates for tool calls to Telegram."""
    async def reply(outbound: OutboundMessage) -> Any:
        if outbound.update_target is None:
            return await message.answer(outbound.text)
        if outbound.mode == "plain" and (
            outbound.text == "Processing..." or outbound.text.startswith("Processing...\n-")
        ):
            try:
                await outbound.update_target.edit_text(outbound.text)
            except Exception as exc:
                logger.warning("Failed to edit status message: %s", exc)
            return outbound.update_target
        await send_telegram_response(
            message,
            outbound.update_target,
            outbound.text,
            mode=outbound.mode,
        )
        return outbound.update_target

    from_user = getattr(message, "from_user", None)
    chat = getattr(message, "chat", None)
    chat_type = getattr(chat, "type", None)
    chat_type_value = getattr(chat_type, "value", str(chat_type)) if chat_type is not None else "private"
    inbound = InboundMessage(
        platform="telegram",
        user_id=str(getattr(from_user, "id", "") or ""),
        channel_id=str(getattr(chat, "id", "") or ""),
        text=str(getattr(message, "text", "") or params.get("user_input") or ""),
        is_private=chat_type_value == "private",
        raw=message,
        reply=reply,
    )
    await stream_agent_response(inbound, params)
