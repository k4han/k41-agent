from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage


WORKSPACE_COMMAND_KWARG = "workspace_command"
_SKIPPED_ASSISTANT_BLOCK_TYPES = {
    "reasoning_content",
    "thinking",
    "tool_use",
}
# The model sees the latest desktop screenshots only; each stays saved in the workspace.
# Older ones are dropped a chunk at a time, so the request prefix (and a provider's prompt
# cache) stays the same between drops.
KEPT_SCREENSHOTS = 3
SCREENSHOT_DROP_CHUNK = 3


def remember_workspace_command(message: HumanMessage, rendered: str | None, *, text_block: int = 0) -> HumanMessage:
    if rendered is None and WORKSPACE_COMMAND_KWARG not in message.additional_kwargs:
        return message
    metadata = dict(message.additional_kwargs)
    metadata.pop(WORKSPACE_COMMAND_KWARG, None)
    if rendered is not None:
        metadata[WORKSPACE_COMMAND_KWARG] = {"text": rendered, "text_block": text_block}
    return message.model_copy(update={"additional_kwargs": metadata})


def workspace_command_text(message: BaseMessage) -> str | None:
    command = message.additional_kwargs.get(WORKSPACE_COMMAND_KWARG) if isinstance(message, HumanMessage) else None
    if isinstance(command, dict) and isinstance(command.get("text"), str):
        return command["text"]
    return None


def project_workspace_command(message: HumanMessage) -> HumanMessage:
    """Project the rendered caption for model calls while preserving attachments."""
    rendered = workspace_command_text(message)
    if rendered is None:
        return message
    content = message.content
    if isinstance(content, list):
        index = message.additional_kwargs[WORKSPACE_COMMAND_KWARG]["text_block"]
        content = list(content)
        content[index] = {"type": "text", "text": rendered}
    else:
        content = rendered
    return remember_workspace_command(message.model_copy(update={"content": content}), None)


def _assistant_text_from_part(part: Any) -> tuple[str, bool]:
    if isinstance(part, str):
        return part, True

    if isinstance(part, dict):
        part_type = str(part.get("type", "") or "").strip().lower()
        if part_type in _SKIPPED_ASSISTANT_BLOCK_TYPES:
            return "", True

        text_value = part.get("text")
        if isinstance(text_value, str):
            return text_value, True

        content_value = part.get("content")
        if isinstance(content_value, str):
            return content_value, True
        if isinstance(content_value, list):
            return _assistant_text_from_content_list(content_value)

        return "", False

    text_attr = getattr(part, "text", None)
    if isinstance(text_attr, str):
        return text_attr, True

    return "", False


def _assistant_text_from_content_list(content: list[Any]) -> tuple[str, bool]:
    text_parts: list[str] = []
    saw_text_or_skipped_block = False

    for part in content:
        text, handled = _assistant_text_from_part(part)
        if handled:
            saw_text_or_skipped_block = True
            text_parts.append(text)

    return "".join(text_parts), saw_text_or_skipped_block


def _has_assistant_signature(content: list[Any]) -> bool:
    """Keep signed blocks intact so providers can replay their original state."""
    for part in content:
        if isinstance(part, dict):
            extras = part.get("extras")
            if (
                part.get("signature")
                or part.get("thought_signature")
                or (isinstance(extras, dict) and extras.get("signature"))
            ):
                return True
    return False


def _human_text_from_part(part: Any) -> tuple[str, bool]:
    if isinstance(part, str):
        return part, True

    if isinstance(part, dict):
        part_type = str(part.get("type", "") or "").strip().lower()
        if part_type != "text":
            return "", False

        text_value = part.get("text")
        if isinstance(text_value, str):
            return text_value, True

        return "", False

    text_attr = getattr(part, "text", None)
    if isinstance(text_attr, str):
        return text_attr, True

    return "", False


def _human_text_from_content_list(content: list[Any]) -> tuple[str, bool]:
    if not content:
        return "", False

    text_parts: list[str] = []
    for part in content:
        text, handled = _human_text_from_part(part)
        if not handled:
            return "", False
        text_parts.append(text)

    return "\n\n".join(text_parts).strip(), True


def _is_image_part(part: Any) -> bool:
    if not isinstance(part, dict):
        return False
    part_type = str(part.get("type") or "").strip().lower()
    if part_type in ("image", "image_url"):
        return True
    image_url = part.get("image_url")
    if isinstance(image_url, (str, dict)):
        return True
    return False


def _tool_content_has_image(content: list[Any]) -> bool:
    for part in content:
        if isinstance(part, dict):
            if _is_image_part(part):
                return True
            nested = part.get("content")
            if isinstance(nested, list) and _tool_content_has_image(nested):
                return True
    return False


def _normalize_tool_content_for_model(content: list[Any]) -> list[Any]:
    """Keep text and image blocks, replace other non-text blocks with placeholders."""
    normalized: list[Any] = []
    for part in content:
        if isinstance(part, dict):
            if _is_image_part(part):
                normalized.append(part)
                continue
            text, handled = _human_text_from_part(part)
            if handled:
                normalized.append(part)
                continue
            content_value = part.get("content")
            if isinstance(content_value, str):
                normalized.append(part)
                continue
            if isinstance(content_value, list):
                normalized.append(
                    {**part, "content": _normalize_tool_content_for_model(content_value)}
                )
                continue
            normalized.append(
                {"type": "text", "text": _tool_omitted_content_text(part)}
            )
            continue
        normalized.append(part)
    return normalized


def _tool_metadata_value(part: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = part.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _tool_omitted_content_text(part: dict[str, Any]) -> str:
    part_type = str(part.get("type") or "content").strip().lower()
    metadata: list[str] = []

    mime_type = _tool_metadata_value(part, "mime_type", "mimeType")
    if mime_type:
        metadata.append(f"mime_type={mime_type}")

    if _tool_metadata_value(part, "base64", "data"):
        metadata.append("source=base64")

    url = _tool_metadata_value(part, "url")
    if url:
        if url.startswith("data:"):
            metadata.append("source=data_url")
        else:
            metadata.append(f"url={url}")

    file_id = _tool_metadata_value(part, "file_id", "id")
    if file_id:
        metadata.append(f"id={file_id}")

    suffix = f": {', '.join(metadata)}" if metadata else ""
    return f"[{part_type} content omitted{suffix}]"


def _tool_text_from_part(part: Any) -> str:
    text, handled = _human_text_from_part(part)
    if handled:
        return text

    if isinstance(part, dict):
        content_value = part.get("content")
        if isinstance(content_value, str):
            return content_value
        if isinstance(content_value, list):
            return _tool_text_from_content_list(content_value)
        return _tool_omitted_content_text(part)

    return str(part)


def _tool_text_from_content_list(content: list[Any]) -> str:
    text_parts = [_tool_text_from_part(part) for part in content]
    text_content = "\n\n".join(part for part in text_parts if part).strip()
    return text_content or "[tool returned non-text content]"


def _stale_screenshot_indexes(messages: list[BaseMessage]) -> set[int]:
    """Positions of desktop screenshots that the model no longer needs to see."""
    names: frozenset[str] | None = None
    indexes: list[int] = []
    for index, message in enumerate(messages):
        if not isinstance(message, ToolMessage) or not isinstance(message.content, list):
            continue
        if not _tool_content_has_image(message.content):
            continue
        if names is None:
            from agent.modules.tools import computer_tool_names

            names = computer_tool_names()
        if message.name in names:
            indexes.append(index)
    dropped = max(0, (len(indexes) - KEPT_SCREENSHOTS) // SCREENSHOT_DROP_CHUNK) * SCREENSHOT_DROP_CHUNK
    return set(indexes[:dropped])


def normalize_messages_for_chat_model(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Normalize persisted message history before sending it to chat providers."""
    normalized_messages: list[BaseMessage] = []
    stale_screenshots = _stale_screenshot_indexes(messages)
    dispatched_ids = set()

    for index, message in enumerate(messages):
        if isinstance(message, AIMessage):
            dispatched_ids = {call["id"] for call in message.tool_calls if call["name"] == "execute_tool"}
        if isinstance(message, ToolMessage):
            from agent.modules.tools import coding_message_for_model

            message = coding_message_for_model(message)
            if message.tool_call_id in dispatched_ids:
                # Function responses must name the function in the provider's original call.
                message = message.model_copy(update={"name": "execute_tool"})
        if isinstance(message, HumanMessage):
            message = project_workspace_command(message)
        content = getattr(message, "content", None)
        if isinstance(message, HumanMessage) and isinstance(content, list):
            text_content, handled = _human_text_from_content_list(content)
            if handled:
                normalized_messages.append(
                    message.model_copy(update={"content": text_content})
                )
                continue

        if isinstance(message, ToolMessage) and isinstance(content, list):
            if _tool_content_has_image(content) and index not in stale_screenshots:
                normalized_messages.append(
                    message.model_copy(
                        update={
                            "content": _normalize_tool_content_for_model(content)
                        }
                    )
                )
                continue
            normalized_messages.append(
                message.model_copy(
                    update={"content": _tool_text_from_content_list(content)}
                )
            )
            continue

        if isinstance(message, AIMessage) and isinstance(content, list):
            if _has_assistant_signature(content):
                normalized_messages.append(message)
                continue
            text_content, handled = _assistant_text_from_content_list(content)
            if handled:
                normalized_messages.append(
                    message.model_copy(update={"content": text_content})
                )
                continue

        normalized_messages.append(message)

    return normalized_messages


__all__ = ["normalize_messages_for_chat_model"]
