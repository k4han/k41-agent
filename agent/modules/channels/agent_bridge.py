from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Sequence
from typing import Any

from agent.modules.agent_runtime import (
    ChatStreamManager,
    SessionManager,
    build_run_params,
    get_chat_stream_manager,
    run_agent_protocol_stream,
    run_idle_stream,
)
from agent.modules.agents import resolve_catalog_agent_name
from agent.modules.channels.contracts import InboundMessage, OutboundMessage
from agent.modules.workflows import DEFAULT_WORKING_DIR
from agent.shared.config import get_config_service
from agent.shared.infrastructure.errors import classify_agent_error

logger = logging.getLogger(__name__)

STATUS_EDIT_INTERVAL_SECONDS = 1.0
MAX_VISIBLE_TOOL_CALLS = 8
BUSY_CHANNEL_MESSAGE = (
    "A response is already running for this conversation. Please wait for it to finish."
)


def format_status_text(tools_called: Sequence[str], total_tool_calls: int = 0) -> str:
    if not tools_called:
        return "Processing..."

    tools_ui = "\n".join(f"- {tool}" for tool in tools_called)
    hidden_count = total_tool_calls - len(tools_called)
    if hidden_count > 0:
        tools_ui = f"- {hidden_count} earlier tool call(s)\n{tools_ui}"
    return f"Processing...\n{tools_ui}"


def resolve_default_agent_name(platform: str) -> str:
    config = get_config_service()
    configured = config.get_str(f"channels.{platform}.default_agent", "")
    return (
        resolve_catalog_agent_name(configured, "channel-agent", "default-agent", "default")
        or "default"
    )


def resolve_code_agent_name(platform: str) -> str:
    config = get_config_service()
    configured = config.get_str(f"channels.{platform}.code_agent", "")
    return resolve_catalog_agent_name(configured, "code-agent", "coder", "default") or "default"


def resolve_research_agent_name(platform: str) -> str | None:
    config = get_config_service()
    configured = config.get_str(f"channels.{platform}.research_agent", "")
    return resolve_catalog_agent_name(configured, "research-agent", "researcher")


def build_channel_run_params(
    message: InboundMessage,
    agent_name: str | None,
    *,
    user_input: str | None = None,
    workflow: str | None = None,
    working_dir: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    # Forward attachments from InboundMessage if caller did not explicitly pass them.
    if "attachments" not in overrides and message.attachments:
        overrides["attachments"] = message.attachments
    return build_run_params(
        platform=message.platform,
        user_id=message.user_id,
        user_input=message.text if user_input is None else user_input,
        channel_id=message.channel_id,
        agent_name=agent_name or "default",
        workflow=workflow,
        working_dir=working_dir,
        **overrides,
    )


def _resolve_stream_manager(stream_manager: ChatStreamManager | None) -> tuple[ChatStreamManager, bool]:
    if stream_manager is not None:
        return stream_manager, False
    try:
        return get_chat_stream_manager(), False
    except RuntimeError:
        from agent.bootstrap.container import get_active_container

        if get_active_container() is not None:
            raise
        return ChatStreamManager(), True


async def stream_agent_response(
    message: InboundMessage,
    params: dict[str, Any],
    *,
    stream_manager: ChatStreamManager | None = None,
) -> None:
    if message.reply is None:
        logger.warning("Cannot stream response for %s without reply callback.", message.platform)
        return

    try:
        status_target = await message.reply(
            OutboundMessage(format_status_text([]), mode="plain")
        )
    except Exception as exc:
        logger.error("Failed to send initial channel status: %s", exc)
        return

    tools_called = deque(maxlen=MAX_VISIBLE_TOOL_CALLS)
    total_tool_calls = 0
    last_status_edit_at = 0.0

    thread_id = str(
        params.get("thread_id")
        or SessionManager.make_thread_id(message.platform, message.user_id, message.channel_id)
    )
    stream_params = {**params, "thread_id": thread_id}

    async def on_event(projected: dict[str, Any]) -> None:
        nonlocal total_tool_calls, last_status_edit_at
        if str(projected.get("type") or "") != "tool_call":
            return
        tool_name = str(projected.get("name") or "unknown")
        args = projected.get("args", {})
        arg_str = str(args) if args else ""
        if len(arg_str) > 50:
            arg_str = arg_str[:47] + "..."

        tools_called.append(f"{tool_name}({arg_str})")
        total_tool_calls += 1

        now = time.monotonic()
        should_edit = (
            total_tool_calls == 1
            or now - last_status_edit_at >= STATUS_EDIT_INTERVAL_SECONDS
        )
        if not should_edit:
            return

        try:
            await message.reply(
                OutboundMessage(
                    format_status_text(tools_called, total_tool_calls),
                    mode="plain",
                    update_target=status_target,
                )
            )
        except Exception as exc:
            logger.warning("Failed to update channel status for %s: %s", message.platform, exc)
        last_status_edit_at = now

    manager, owns_manager = _resolve_stream_manager(stream_manager)
    try:
        result = await run_idle_stream(
            thread_id,
            stream_params,
            run_fn=run_agent_protocol_stream,
            on_event=on_event,
            stream_manager=manager,
        )
    finally:
        if owns_manager:
            await manager.shutdown()
    if result is None:
        await message.reply(
            OutboundMessage(
                BUSY_CHANNEL_MESSAGE,
                mode="plain",
                update_target=status_target,
            )
        )
        return

    if result.error is not None or result.cancelled or result.exception is not None:
        if result.error is not None:
            error_text = str(
                result.error.get("message")
                or result.error.get("content")
                or "Execution failed."
            )
        elif result.cancelled:
            error_text = "Chat execution stopped."
        else:
            error_text = classify_agent_error(result.exception).message
        await message.reply(
            OutboundMessage(
                error_text,
                mode="plain",
                update_target=status_target,
            )
        )
        if isinstance(result.exception, (KeyboardInterrupt, SystemExit)):
            raise result.exception
        return

    await message.reply(
        OutboundMessage(
            result.text or (
                "Waiting for your input." if result.waiting_for_input else "No response."
            ),
            mode="markdown",
            update_target=status_target,
        )
    )


async def stream_default_agent_response(message: InboundMessage) -> None:
    params = build_channel_run_params(
        message,
        resolve_default_agent_name(message.platform),
        working_dir=DEFAULT_WORKING_DIR,
    )
    await stream_agent_response(message, params)


__all__ = [
    "build_channel_run_params",
    "format_status_text",
    "resolve_code_agent_name",
    "resolve_default_agent_name",
    "resolve_research_agent_name",
    "stream_agent_response",
    "stream_default_agent_response",
]
