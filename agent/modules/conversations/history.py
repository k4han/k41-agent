"""Read conversation history (threads, messages, branches) from workflow checkpoints."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import aclosing
from sys import getsizeof
from typing import Any, NamedTuple, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel

from agent.modules.acp import ACP_LIVE_KWARG
from agent.modules.conversations.service import (
    THREAD_KIND_BACKGROUND,
    THREAD_KIND_USER,
    infer_thread_kind,
    list_conversation_threads,
    parse_thread_metadata,
)
from agent.shared.infrastructure.parsing import (
    extract_final_text_content,
    extract_message_model_name,
    extract_message_thinking,
    extract_tool_display_content,
    extract_tool_work_evidence,
    tool_output_preview,
)
from agent.shared.infrastructure.errors import friendly_agent_error_message
from agent.shared.thread_ids import resolve_thread_id

logger = logging.getLogger(__name__)
CHECKPOINT_STATS_CONCURRENCY = 4
_ACTION_CHECKPOINT_BATCH_SIZE = 32
_SNAPSHOT_MAX_BYTES = 16 * 1024 * 1024
_SNAPSHOT_TTL_SECONDS = 90


class ConversationHistoryUnavailableError(RuntimeError):
    """Raised when the workflow checkpointer backing thread history is not available."""


class CheckpointNotFoundError(LookupError):
    """Raised when a requested checkpoint does not exist for a thread."""


class ThreadMessagesPage(TypedDict):
    messages: list[dict[str, Any]]
    active_checkpoint_id: str
    total_messages: int
    total_user_messages: int
    has_more: bool
    next_before: int | None


class ThreadMessageActionsPage(TypedDict):
    active_checkpoint_id: str
    start: int
    end: int
    actions: list[dict[str, Any]]


class _MessageSnapshot(NamedTuple):
    checkpoint_id: str
    parent_checkpoint_id: str
    timestamp: str
    messages: list[Any]
    total_user_messages: int
    wakeups: dict[int, dict[str, Any]]


def get_history_checkpointer():
    from agent.modules.workflows import get_checkpointer

    try:
        return get_checkpointer()
    except RuntimeError as exc:
        raise ConversationHistoryUnavailableError(str(exc)) from exc


async def get_checkpoint_stats(thread_id: str) -> dict[str, Any]:
    """Read root checkpoint statistics without loading persistent state payloads."""
    thread_id = resolve_thread_id(thread_id)
    try:
        checkpointer = get_history_checkpointer()
    except ConversationHistoryUnavailableError:
        return {"latest_checkpoint_id": "", "checkpoint_count": 0}

    from agent.modules.workflows import get_checkpoint_stats_batch

    try:
        stats = await get_checkpoint_stats_batch(checkpointer, [thread_id])
        if stats is not None:
            return stats[thread_id]
    except Exception as exc:
        logger.warning("Failed to get checkpoint stats for %s: %s", thread_id, exc)
        return {"latest_checkpoint_id": "", "checkpoint_count": 0}

    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    latest_checkpoint_id = ""
    checkpoint_count = 0

    try:
        async for checkpoint_tuple in checkpointer.alist(config):
            checkpoint_count += 1
            if latest_checkpoint_id:
                continue

            tuple_config = getattr(checkpoint_tuple, "config", {}) or {}
            configurable = tuple_config.get("configurable", {})
            if isinstance(configurable, dict):
                latest_checkpoint_id = str(configurable.get("checkpoint_id", "") or "")

            if not latest_checkpoint_id:
                checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
                if isinstance(checkpoint, dict):
                    latest_checkpoint_id = str(checkpoint.get("id", "") or "")
    except Exception as exc:
        logger.warning("Failed to get checkpoint stats for %s: %s", thread_id, exc)
        return {"latest_checkpoint_id": "", "checkpoint_count": 0}

    return {
        "latest_checkpoint_id": latest_checkpoint_id,
        "checkpoint_count": checkpoint_count,
    }


async def list_legacy_threads_from_checkpoints(
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Fallback for checkpoint-only threads created before thread metadata existed."""
    try:
        checkpointer = get_history_checkpointer()
    except ConversationHistoryUnavailableError:
        return []

    from agent.modules.workflows import list_checkpoint_summaries

    try:
        checkpoint_summaries = await list_checkpoint_summaries(checkpointer)
    except Exception as exc:
        logger.warning("Failed to list legacy checkpoint threads: %s", exc)
        return []
    if checkpoint_summaries is not None:
        rows = [
            {
                **summary,
                "agent_name": "",
                "title": summary["thread_id"],
                "kind": THREAD_KIND_USER,
                "created_at": None,
                "updated_at": None,
                **parse_thread_metadata(summary["thread_id"]),
            }
            for summary in checkpoint_summaries
            if summary["thread_id"] and infer_thread_kind(summary["thread_id"]) == THREAD_KIND_USER
        ]
        rows = rows[offset:]
        return rows if limit is None else rows[:limit]

    summaries: dict[str, dict[str, Any]] = {}
    try:
        async for checkpoint_tuple in checkpointer.alist(None):
            tuple_config = getattr(checkpoint_tuple, "config", {}) or {}
            configurable = tuple_config.get("configurable", {})
            if not isinstance(configurable, dict):
                continue

            thread_id = str(configurable.get("thread_id", "") or "")
            if not thread_id or infer_thread_kind(thread_id) != THREAD_KIND_USER:
                continue

            checkpoint_ns = str(configurable.get("checkpoint_ns", "") or "")
            if checkpoint_ns:
                continue

            checkpoint_id = str(configurable.get("checkpoint_id", "") or "")
            summary = summaries.get(thread_id)
            if summary is None:
                summary = {
                    "thread_id": thread_id,
                    "latest_checkpoint_id": checkpoint_id,
                    "checkpoint_count": 0,
                    "agent_name": "",
                    "title": thread_id,
                    "kind": THREAD_KIND_USER,
                    "created_at": None,
                    "updated_at": None,
                    **parse_thread_metadata(thread_id),
                }
                summaries[thread_id] = summary
            summary["checkpoint_count"] += 1
    except Exception as exc:
        logger.warning("Failed to list legacy checkpoint threads: %s", exc)
        return []

    rows = list(summaries.values())
    if offset:
        rows = rows[offset:]
    if limit is not None:
        rows = rows[:limit]
    return rows


async def _attach_checkpoint_stats(
    threads: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    from agent.modules.workflows import get_checkpoint_stats_batch

    if not threads:
        return []
    try:
        checkpointer = get_history_checkpointer()
    except ConversationHistoryUnavailableError:
        checkpointer = None
    if checkpointer is not None:
        try:
            stats = await get_checkpoint_stats_batch(checkpointer, [thread["thread_id"] for thread in threads])
        except Exception as exc:
            logger.warning("Failed to get batch checkpoint stats: %s", exc)
            return [{**thread, "latest_checkpoint_id": "", "checkpoint_count": 0} for thread in threads]
        if stats is not None:
            return [{**thread, **stats[thread["thread_id"]]} for thread in threads]

    semaphore = asyncio.Semaphore(CHECKPOINT_STATS_CONCURRENCY)

    async def load_one(thread: dict[str, Any]) -> dict[str, Any]:
        async with semaphore:
            stats = await get_checkpoint_stats(thread["thread_id"])
        return stats

    results = await asyncio.gather(
        *(load_one(thread) for thread in threads),
        return_exceptions=True,
    )
    attached: list[dict[str, Any]] = []
    for thread, result in zip(threads, results, strict=True):
        if isinstance(result, Exception):
            logger.warning(
                "Failed to attach checkpoint stats for %s: %s",
                thread.get("thread_id", ""),
                result,
            )
            stats = {"latest_checkpoint_id": "", "checkpoint_count": 0}
        else:
            stats = result
        attached.append({**thread, **stats})
    return attached


async def list_user_threads_with_stats(
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List user-facing conversation threads with checkpoint stats."""
    started = time.perf_counter()
    try:
        threads = await list_conversation_threads(
            limit=limit,
            offset=offset,
            kinds=[THREAD_KIND_USER, THREAD_KIND_BACKGROUND],
        )
    except Exception as exc:
        logger.warning("Failed to list conversation threads: %s", exc)
        return []
    threads_loaded = time.perf_counter()

    if not threads:
        return await list_legacy_threads_from_checkpoints(limit=limit, offset=offset)

    result = await _attach_checkpoint_stats(threads)
    logger.debug(
        "Listed %d user thread(s) with checkpoint stats in %.1fms "
        "(threads=%.1fms, checkpoint_stats=%.1fms)",
        len(result),
        (time.perf_counter() - started) * 1000,
        (threads_loaded - started) * 1000,
        (time.perf_counter() - threads_loaded) * 1000,
    )
    return result


async def list_background_threads_with_stats(
    limit: int | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List background task threads with checkpoint stats."""
    started = time.perf_counter()
    try:
        threads = await list_conversation_threads(
            limit=limit,
            offset=offset,
            kind=THREAD_KIND_BACKGROUND,
        )
    except Exception as exc:
        logger.warning("Failed to list background task threads: %s", exc)
        return []
    threads_loaded = time.perf_counter()

    if not threads:
        return []

    result = await _attach_checkpoint_stats(threads)
    logger.debug(
        "Listed %d background thread(s) with checkpoint stats in %.1fms "
        "(threads=%.1fms, checkpoint_stats=%.1fms)",
        len(result),
        (time.perf_counter() - started) * 1000,
        (threads_loaded - started) * 1000,
        (time.perf_counter() - threads_loaded) * 1000,
    )
    return result


def _extract_image_base64_from_content(content: Any) -> list[str]:
    """Collect base64 payloads from image blocks embedded in message content.

    ``_make_user_message`` stores each attached image as an ``image`` content
    block alongside the attachment metadata. The metadata kept in
    ``additional_kwargs`` intentionally omits the raw payload, so the dashboard
    serializer re-hydrates it from the content blocks when rendering history.
    """
    if not isinstance(content, list):
        return []
    values: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if str(part.get("type") or "").strip().lower() != "image":
            continue
        base64_value = part.get("base64")
        if isinstance(base64_value, str) and base64_value:
            values.append(base64_value)
    return values


def _serialize_message_attachments(msg: Any) -> list[dict[str, Any]]:
    additional_kwargs = getattr(msg, "additional_kwargs", {}) or {}
    raw_attachments = additional_kwargs.get("attachments")
    if not isinstance(raw_attachments, list):
        return []

    # Image attachments keep their raw payload inside the message content
    # (as ``image`` blocks) rather than in ``additional_kwargs``. Re-hydrate
    # the base64 data here so the dashboard can render the image preview when
    # a thread is reloaded. Blocks and image attachments share the same
    # ordering established by ``_make_user_message``.
    image_base64_values = _extract_image_base64_from_content(
        getattr(msg, "content", None)
    )
    image_index = 0
    attachments = []
    for attachment in raw_attachments:
        if not isinstance(attachment, dict):
            continue
        entry: dict[str, Any] = {
            "name": str(attachment.get("name") or ""),
            "mime_type": str(attachment.get("mime_type") or ""),
            "size": int(attachment.get("size") or 0),
            "kind": str(attachment.get("kind") or ""),
        }
        if attachment.get("content"):
            entry["content"] = str(attachment["content"])
        if str(entry["kind"]).strip().lower() == "image":
            base64_value = str(attachment.get("base64") or "")
            if not base64_value and image_index < len(image_base64_values):
                base64_value = image_base64_values[image_index]
            image_index += 1
            if base64_value:
                entry["base64"] = base64_value
        elif attachment.get("base64"):
            entry["base64"] = str(attachment["base64"])
        attachments.append(entry)
    return attachments


def _human_content_text(content: Any, *, has_attachments: bool) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content)

    text_parts: list[str] = []
    for index, part in enumerate(content):
        if isinstance(part, dict):
            part_type = str(part.get("type") or "").strip().lower()
            if part_type == "text":
                if has_attachments and index > 0:
                    continue
                text = part.get("text")
                if isinstance(text, str) and text:
                    text_parts.append(text)
                continue
            if part_type in {"image", "file", "audio", "video"} and not has_attachments:
                text_parts.append(f"[Attached {part_type}]")
            continue
        text_parts.append(str(part))

    return "\n\n".join(text_parts).strip()


def _checkpoint_configurable(config: Any) -> dict[str, Any]:
    if not isinstance(config, dict):
        return {}
    configurable = config.get("configurable", {})
    return configurable if isinstance(configurable, dict) else {}


def _checkpoint_id_from_config(config: Any) -> str:
    return str(_checkpoint_configurable(config).get("checkpoint_id", "") or "")


def _checkpoint_id_from_tuple(checkpoint_tuple: Any) -> str:
    checkpoint_id = _checkpoint_id_from_config(getattr(checkpoint_tuple, "config", None))
    if checkpoint_id:
        return checkpoint_id
    checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
    if isinstance(checkpoint, dict):
        return str(checkpoint.get("id", "") or "")
    return ""


def _parent_checkpoint_id(checkpoint_tuple: Any) -> str:
    return _checkpoint_id_from_config(getattr(checkpoint_tuple, "parent_config", None))


def _checkpoint_sort_key(checkpoint_tuple: Any) -> tuple[str, str]:
    checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
    timestamp = ""
    if isinstance(checkpoint, dict):
        timestamp = str(checkpoint.get("ts", "") or "")
    return (timestamp, _checkpoint_id_from_tuple(checkpoint_tuple))


def _checkpoint_messages(checkpoint_tuple: Any) -> list[Any]:
    checkpoint = getattr(checkpoint_tuple, "checkpoint", {}) or {}
    if not isinstance(checkpoint, dict):
        return []
    channel_values = checkpoint.get("channel_values", {})
    if not isinstance(channel_values, dict):
        return []
    messages = channel_values.get("messages", [])
    return list(messages) if isinstance(messages, list) else []


def checkpoint_messages(checkpoint_tuple: Any) -> list[Any]:
    """Public accessor for messages stored in a checkpoint tuple."""
    return _checkpoint_messages(checkpoint_tuple)


def _message_content_key(msg: Any) -> str:
    if isinstance(msg, HumanMessage):
        attachments = msg.additional_kwargs.get("attachments")
        has_attachments = isinstance(attachments, list) and any(isinstance(item, dict) for item in attachments)
        return _human_content_text(msg.content, has_attachments=has_attachments)
    if isinstance(msg, (AIMessage, ToolMessage)):
        return extract_final_text_content(getattr(msg, "content", None)) or ""
    return str(getattr(msg, "content", ""))


_MessageSignature = tuple[str, str, str, str]
_MessageSources = dict[int, tuple[str, str]]
_MessageBranches = dict[int, dict[str, Any]]
_CheckpointMessages = dict[str, tuple[str, list[Any]]]
_ActionMetadata = tuple[_MessageSources, _MessageBranches]
_action_builds: dict[tuple[str, tuple[tuple[str, str], ...]], asyncio.Task[_ActionMetadata]] = {}


class _BranchLeaf(NamedTuple):
    timestamp: str
    checkpoint_id: str
    shared_prefix: int
    alternative: _MessageSignature | None


def _message_signature(msg: Any) -> _MessageSignature:
    return (
        str(getattr(msg, "type", "") or msg.__class__.__name__),
        str(getattr(msg, "id", "") or ""),
        str(getattr(msg, "tool_call_id", "") or ""),
        _message_content_key(msg),
    )


async def _list_checkpoint_messages(checkpointer, thread_id: str) -> tuple[dict[str, str], _CheckpointMessages]:
    """Support checkpoint savers that do not expose the native queries."""
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    links: dict[str, str] = {}
    messages: _CheckpointMessages = {}
    async for checkpoint_tuple in checkpointer.alist(config):
        configurable = _checkpoint_configurable(getattr(checkpoint_tuple, "config", None))
        timestamp, checkpoint_id = _checkpoint_sort_key(checkpoint_tuple)
        if checkpoint_id and not configurable.get("checkpoint_ns"):
            links[checkpoint_id] = _parent_checkpoint_id(checkpoint_tuple)
            messages[checkpoint_id] = (timestamp, _checkpoint_messages(checkpoint_tuple))
    return links, messages


def _checkpoint_path_to_active(links: dict[str, str], active_checkpoint_id: str) -> list[str]:
    path: list[str] = []
    current_id = active_checkpoint_id
    visited: set[str] = set()
    while current_id in links and current_id not in visited:
        visited.add(current_id)
        path.append(current_id)
        current_id = links[current_id]
    path.reverse()
    return path


def _branch_options(signatures: list[_MessageSignature], leaves: list[_BranchLeaf]) -> _MessageBranches:
    branches: _MessageBranches = {}
    leaves.sort()
    # A leaf can offer a different prompt only at its first mismatch. Leaves
    # sharing that prompt farther into history still supply its branch target.
    for index in {leaf.shared_prefix for leaf in leaves if leaf.alternative is not None}:
        options: dict[_MessageSignature, dict[str, Any]] = {}
        active_signature = signatures[index]
        for leaf in leaves:
            if index < leaf.shared_prefix:
                signature = active_signature
            elif index == leaf.shared_prefix:
                signature = leaf.alternative
            else:
                continue
            if signature is not None:
                options[signature] = {"checkpoint_id": leaf.checkpoint_id, "message": signature[-1]}
        if len(options) > 1:
            branches[index] = {
                "current": list(options).index(active_signature) + 1 if active_signature in options else 1,
                "total": len(options),
                "options": list(options.values()),
            }
    return branches


async def _build_checkpoint_actions(
    checkpointer, thread_id: str, snapshot: _MessageSnapshot,
    links: dict[str, str], fallback: _CheckpointMessages | None,
) -> _ActionMetadata:
    from agent.modules.workflows import read_root_checkpoint_messages

    selected_id = snapshot.checkpoint_id
    messages = snapshot.messages
    path = _checkpoint_path_to_active(links, selected_id)
    path_ids = set(path)
    leaf_ids = links.keys() - set(links.values())
    if len(leaf_ids) < 2:
        leaf_ids.clear()
    required = [*path, *sorted(leaf_ids - path_ids)]
    signatures = await asyncio.to_thread(lambda: [_message_signature(message) for message in messages])
    sources: _MessageSources = {}
    leaves: list[_BranchLeaf] = []

    def collect(ids: list[str], states: _CheckpointMessages) -> None:
        for checkpoint_id in ids:
            saved_timestamp, saved = (snapshot.timestamp, messages) if checkpoint_id == selected_id else states[checkpoint_id]
            on_path = checkpoint_id in path_ids
            is_leaf = checkpoint_id in leaf_ids and bool(saved)
            if not is_leaf and (not on_path or len(saved) <= len(sources)):
                continue
            shared = 0
            for message, signature in zip(saved, signatures):
                if _message_signature(message) != signature:
                    break
                shared += 1
            if on_path:
                source = (checkpoint_id, links[checkpoint_id])
                for index in range(len(sources), shared):
                    sources[index] = source
            if is_leaf:
                alternative = None
                if (shared < min(len(messages), len(saved))
                        and isinstance(messages[shared], HumanMessage)
                        and isinstance(saved[shared], HumanMessage)):
                    alternative = _message_signature(saved[shared])
                leaves.append(_BranchLeaf(saved_timestamp, checkpoint_id, shared, alternative))

    for start in range(0, len(required), _ACTION_CHECKPOINT_BATCH_SIZE):
        ids = required[start:start + _ACTION_CHECKPOINT_BATCH_SIZE]
        other_ids = [checkpoint_id for checkpoint_id in ids if checkpoint_id != selected_id]
        states = (await read_root_checkpoint_messages(checkpointer, thread_id, other_ids)
                  if fallback is None else fallback)
        if any(checkpoint_id not in states for checkpoint_id in other_ids):
            raise ConversationHistoryUnavailableError("Conversation history changed. Try again.")
        await asyncio.to_thread(collect, ids, states)
    return sources, await asyncio.to_thread(_branch_options, signatures, leaves)


def _is_acp_history(messages: list[Any]) -> bool:
    return any(getattr(msg, "additional_kwargs", {}).get(ACP_LIVE_KWARG) for msg in messages)


async def _checkpoint_actions(checkpointer, thread_id: str, snapshot: _MessageSnapshot) -> _ActionMetadata:
    if not snapshot.messages or _is_acp_history(snapshot.messages):
        return {}, {}
    from agent.bootstrap.container import get_active_container
    from agent.modules.workflows import list_root_checkpoint_links

    try:
        links = await list_root_checkpoint_links(checkpointer, thread_id)
        fallback = None
        if links is None:
            links, fallback = await _list_checkpoint_messages(checkpointer, thread_id)
        selected_id = snapshot.checkpoint_id
        links.setdefault(selected_id, snapshot.parent_checkpoint_id)
        if fallback is not None:
            return await _build_checkpoint_actions(checkpointer, thread_id, snapshot, links, fallback)

        cache = getattr(get_active_container(), "cache", None)
        cache_key = f"conversation-actions:{id(checkpointer)}:{thread_id}:{selected_id}"
        revision = tuple(links.items())
        cached = cache.get(cache_key) if cache is not None else None
        if cached is not None and cached[0] == revision:
            return cached[1]

        build_key = (cache_key, revision)
        task = _action_builds.get(build_key)
        if task is None:
            async def build_and_cache() -> _ActionMetadata:
                result = await _build_checkpoint_actions(checkpointer, thread_id, snapshot, links, None)
                if cache is not None:
                    cache.set(cache_key, (revision, result))
                return result

            def forget(finished: asyncio.Task[_ActionMetadata]) -> None:
                _action_builds.pop(build_key, None)
                if not finished.cancelled():
                    finished.exception()

            task = asyncio.create_task(build_and_cache())
            _action_builds[build_key] = task
            task.add_done_callback(forget)
        return await asyncio.shield(task)
    except Exception as exc:
        logger.warning("Failed to read conversation actions for %s: %s", thread_id, exc)
        raise ConversationHistoryUnavailableError("Conversation actions are temporarily unavailable.") from exc


def forkable_message_indices(messages: list[Any]) -> set[int]:
    """Return completed answers, excluding tool commentary and partial turns."""
    answers: set[int] = set()
    last_index: int | None = None

    def finish_turn() -> None:
        if last_index is None:
            return
        message = messages[last_index]
        if (
            isinstance(message, AIMessage)
            and not message.tool_calls
            and extract_final_text_content(message.content).strip()
            and not message.additional_kwargs.get("is_compact_summary")
        ):
            answers.add(last_index)

    for index, message in enumerate(messages):
        if isinstance(message, HumanMessage):
            finish_turn()
        if isinstance(message, (HumanMessage, AIMessage, ToolMessage)):
            last_index = index
    finish_turn()
    return answers


def _message_action_fields(
    msg: Any, index: int, sources: _MessageSources, branches: _MessageBranches, forkable: set[int],
) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    source = sources.get(index)
    if isinstance(msg, HumanMessage):
        if source and source[0]:
            fields.update(message_index=index, source_checkpoint_id=source[0], parent_checkpoint_id=source[1])
        if index in branches:
            fields["branch"] = branches[index]
    elif index in forkable and source:
        fields.update(message_index=index, source_checkpoint_id=source[0])
    return fields


def _serialize_thread_messages(
    messages: list[Any],
    *,
    sources: dict[int, tuple[str, str]] | None = None,
    branches: dict[int, dict[str, Any]] | None = None,
    start: int = 0,
    end: int | None = None,
    wakeups: dict[int, dict[str, Any]] | None = None,
    preview_checkpoint_id: str = "",
) -> list[dict[str, Any]]:
    sources = sources or {}
    branches = branches or {}
    # ACP sessions cannot rewind, so their messages expose no edit or fork points.
    if (sources or branches) and _is_acp_history(messages):
        sources = {}
        branches = {}
    forkable = forkable_message_indices(messages) if sources else set()

    result = []
    from agent.shared.async_subagents import async_wakeup_references

    if wakeups is None:
        wakeups = async_wakeup_references(messages)
    for message_index in range(start, end if end is not None else len(messages)):
        msg = messages[message_index]
        entry: dict[str, Any] = {"id": getattr(msg, "id", None)}
        if isinstance(msg, HumanMessage):
            attachments = _serialize_message_attachments(msg)
            entry["role"] = "user"
            if msg.additional_kwargs.get("source") == "async_subagent":
                entry["role"] = "system"
                entry["source"] = "async_subagent"
                entry["async_wakeup"] = wakeups[message_index]
            entry["content"] = _human_content_text(
                msg.content,
                has_attachments=bool(attachments),
            )
            if msg.additional_kwargs.get("source") == "async_subagent":
                name = msg.additional_kwargs.get("async_agent_name", "subagent")
                status = msg.additional_kwargs.get("async_status", "updated")
                entry["content"] = f"Background task {status}: {name}"
            if attachments:
                entry["attachments"] = attachments
        elif isinstance(msg, AIMessage):
            content = extract_final_text_content(getattr(msg, "content", None))
            entry["role"] = "assistant"
            entry["content"] = content or ""
            if model_name := extract_message_model_name(msg):
                entry["model_name"] = model_name
            thinking = extract_message_thinking(msg).strip()
            if thinking:
                entry["thinking"] = thinking
            tool_calls = getattr(msg, "tool_calls", None)
            if tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": tc.get("id"),
                        "name": tc.get("name"),
                        "args": tc.get("args"),
                    }
                    for tc in tool_calls
                ]
        elif isinstance(msg, ToolMessage):
            entry["role"] = "tool"
            entry["name"] = getattr(msg, "name", None)
            entry["tool_call_id"] = getattr(msg, "tool_call_id", None)
            content = extract_tool_display_content(msg) or ""
            preview = tool_output_preview(msg.name, content) if preview_checkpoint_id else None
            if preview is not None:
                entry["tool_output"] = {"checkpoint_id": preview_checkpoint_id, "message_index": message_index}
            entry["content"] = content if preview is None else preview
            if msg.status == "error":
                entry["status"] = "error"
            if evidence := extract_tool_work_evidence(msg):
                entry["work_evidence"] = evidence
            if isinstance(msg.artifact, dict) and msg.artifact.get("browser"):
                entry["browser_artifact"] = msg.artifact["browser"]
            if isinstance(msg.artifact, dict) and msg.artifact.get("subagent"):
                entry["subagent"] = msg.artifact["subagent"]
        else:
            entry["role"] = "system"
            entry["content"] = str(getattr(msg, "content", ""))

        if sources or branches:
            entry.update(_message_action_fields(msg, message_index, sources, branches, forkable))
        result.append(entry)

    return result


async def _read_history_checkpoint(checkpointer, thread_id: str, checkpoint_id: str | None):
    config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    if checkpoint_id:
        config["configurable"]["checkpoint_id"] = checkpoint_id
    try:
        selected = await checkpointer.aget_tuple(config)
    except Exception as exc:
        logger.warning("Failed to get checkpoint for thread %s: %s", thread_id, exc)
        if checkpoint_id:
            raise CheckpointNotFoundError("Checkpoint not found.") from exc
        selected = None
    if selected is None and checkpoint_id:
        raise CheckpointNotFoundError("Checkpoint not found.")
    return selected


def _message_snapshot(checkpoint) -> _MessageSnapshot:
    from agent.shared.async_subagents import async_wakeup_references

    messages = _checkpoint_messages(checkpoint)
    timestamp, checkpoint_id = _checkpoint_sort_key(checkpoint)
    return _MessageSnapshot(
        checkpoint_id, _parent_checkpoint_id(checkpoint), timestamp, messages,
        sum(isinstance(message, HumanMessage) for message in messages), async_wakeup_references(messages),
    )


def _snapshot_fits_cache(snapshot: _MessageSnapshot) -> bool:
    # Reserve space for each message's model and field containers, then count
    # retained payloads such as logs, arguments, and attachments.
    remaining = _SNAPSHOT_MAX_BYTES - getsizeof(snapshot.messages) - 1024 * len(snapshot.messages)
    if remaining <= 0:
        return False
    pending: list[Any] = [snapshot.wakeups]
    for message in snapshot.messages:
        if isinstance(message, BaseModel):
            pending.extend(vars(message).values())
            if message.model_extra:
                pending.append(message.model_extra)
        else:
            pending.append(message)
    while pending and remaining > 0:
        value = pending.pop()
        if value is None:
            continue
        kind = type(value)
        remaining -= getsizeof(value)
        if kind is dict:
            pending.extend(value.keys())
            pending.extend(value.values())
        elif kind in (list, tuple, set, frozenset):
            pending.extend(value)
        elif kind not in (str, bytes, int, float, bool) and isinstance(value, BaseModel):
            pending.extend((vars(value), value.model_extra, value.model_fields_set))
    return remaining > 0


async def _read_message_snapshot(
    checkpointer, thread_id: str, checkpoint_id: str | None, *, cache_snapshot: bool = True,
) -> _MessageSnapshot:
    from agent.bootstrap.container import get_active_container
    from agent.modules.workflows import read_root_checkpoint_id

    cache = getattr(get_active_container(), "history_snapshot_cache", None) if cache_snapshot else None
    key = f"{id(checkpointer)}:{thread_id}"
    cached = cache.get(key) if cache is not None else None
    if cached is not None and (not checkpoint_id or cached.checkpoint_id == checkpoint_id):
        try:
            current_id = await read_root_checkpoint_id(checkpointer, thread_id, checkpoint_id)
        except Exception:
            logger.debug("Failed to verify the cached history checkpoint for %s", thread_id, exc_info=True)
        else:
            if current_id == cached.checkpoint_id:
                return cached

    checkpoint = await _read_history_checkpoint(checkpointer, thread_id, checkpoint_id)
    snapshot = _message_snapshot(checkpoint)
    if cache is not None and snapshot.checkpoint_id and _snapshot_fits_cache(snapshot):
        cache.set(key, snapshot, ttl_seconds=_SNAPSHOT_TTL_SECONDS)
    return snapshot


def _tool_message_by_id(messages: list[Any], message_id: str) -> ToolMessage | None:
    return next((message for message in reversed(messages)
                 if isinstance(message, ToolMessage) and message.id == message_id), None)


async def get_thread_tool_output(
    thread_id: str, *, checkpoint_id: str | None = None, message_index: int | None = None,
    message_id: str | None = None, run_id: str | None = None,
) -> str | None:
    checkpointer = get_history_checkpointer()
    thread_id = resolve_thread_id(thread_id)
    if run_id and message_id and checkpoint_id is None:
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        before = None
        while True:
            # The latest snapshot of this run usually contains the result. Bound
            # each read in case a later snapshot compacted it out of the history.
            try:
                async with aclosing(checkpointer.alist(
                    config, filter={"k41_stream_run_id": run_id}, before=before, limit=1,
                )) as checkpoints:
                    checkpoint = await anext(checkpoints, None)
            except Exception as exc:
                logger.warning("Failed to read tool output checkpoints for thread %s", thread_id, exc_info=True)
                raise ConversationHistoryUnavailableError("Could not read saved tool output.") from exc
            if checkpoint is None:
                if before is not None:
                    return None
                # Older runs saved their messages without stream metadata.
                break
            if message := _tool_message_by_id(_checkpoint_messages(checkpoint), message_id):
                return extract_tool_display_content(message)
            before = checkpoint.config

    snapshot = await _read_message_snapshot(checkpointer, thread_id, checkpoint_id)
    if message_index is not None:
        message = snapshot.messages[message_index] if 0 <= message_index < len(snapshot.messages) else None
    elif message_id:
        message = _tool_message_by_id(snapshot.messages, message_id)
    else:
        return None
    return extract_tool_display_content(message) if isinstance(message, ToolMessage) else None


def _history_bounds(size: int, limit: int | None, before: int | None) -> tuple[int, int]:
    if limit is not None and limit < 1:
        raise ValueError("Message limit must be positive.")
    if before is not None and before < 0:
        raise ValueError("Message boundary must not be negative.")
    end = min(before, size) if before is not None else size
    return (max(0, end - limit) if limit is not None else 0), end


async def get_thread_message_actions_page(
    thread_id: str, *, checkpoint_id: str, limit: int = 100, before: int | None = None,
) -> ThreadMessageActionsPage:
    """Read action metadata for the same absolute range as a message page."""
    thread_id = resolve_thread_id(thread_id)
    checkpointer = get_history_checkpointer()
    snapshot = await _read_message_snapshot(checkpointer, thread_id, checkpoint_id)
    messages = snapshot.messages
    start, end = _history_bounds(len(messages), limit, before)
    actions = []
    if start < end:
        sources, branches = await _checkpoint_actions(checkpointer, thread_id, snapshot)
        forkable = forkable_message_indices(messages) if sources else set()
        for index in range(start, end):
            fields = _message_action_fields(messages[index], index, sources, branches, forkable)
            if fields:
                actions.append({"message_index": index, **fields})
    return {"active_checkpoint_id": snapshot.checkpoint_id, "start": start, "end": end, "actions": actions}


async def get_thread_messages_page(
    thread_id: str,
    *,
    checkpoint_id: str | None = None,
    include_branch_metadata: bool = False,
    limit: int | None = 100,
    before: int | None = None,
    preview_tool_outputs: bool = False,
) -> ThreadMessagesPage:
    """Read a chronological page ending before an absolute message index.

    The latest page is returned when before is omitted. Pin checkpoint_id when
    reading earlier pages so concurrent writes cannot shift message boundaries.
    Only the selected page is serialized and enriched.
    Raises CheckpointNotFoundError when an explicit checkpoint_id cannot be loaded.
    """
    thread_id = resolve_thread_id(thread_id)
    checkpointer = get_history_checkpointer()
    snapshot = await _read_message_snapshot(checkpointer, thread_id, checkpoint_id, cache_snapshot=limit is not None)
    active_checkpoint_id, messages = snapshot.checkpoint_id, snapshot.messages
    start, end = _history_bounds(len(messages), limit, before)
    page: ThreadMessagesPage = {
        "messages": [], "active_checkpoint_id": active_checkpoint_id,
        "total_messages": len(messages), "has_more": start > 0,
        "total_user_messages": snapshot.total_user_messages,
        "next_before": start if start > 0 else None,
    }
    if start == end:
        return page
    from agent.modules.agent_runtime import enrich_delegated_calls

    sources, branches = {}, {}
    if include_branch_metadata:
        try:
            sources, branches = await _checkpoint_actions(checkpointer, thread_id, snapshot)
        except ConversationHistoryUnavailableError:
            # Full history remains readable if the action metadata cannot be resolved.
            pass
    page["messages"] = await enrich_delegated_calls(
        _serialize_thread_messages(
            messages, sources=sources, branches=branches, start=start, end=end, wakeups=snapshot.wakeups,
            preview_checkpoint_id=active_checkpoint_id if preview_tool_outputs else "",
        ), thread_id,
    )
    return page


async def get_thread_messages_payload(
    thread_id: str,
    *,
    checkpoint_id: str | None = None,
    include_branch_metadata: bool = False,
) -> tuple[list[dict[str, Any]], str]:
    """Read the complete message payload for internal conversation operations."""
    page = await get_thread_messages_page(
        thread_id, checkpoint_id=checkpoint_id,
        include_branch_metadata=include_branch_metadata, limit=None,
    )
    return page["messages"], page["active_checkpoint_id"]


async def get_thread_messages(thread_id: str) -> list[dict[str, Any]]:
    """Get messages from a thread via the checkpointer."""
    thread_id = resolve_thread_id(thread_id)
    messages, _ = await get_thread_messages_payload(thread_id)
    return messages


async def get_thread_resume_error(
    thread_id: str,
    *,
    agent_name: str = "default",
    checkpoint_id: str | None = None,
) -> dict[str, str] | None:
    """Restore the original error for an unfinished latest checkpoint."""
    from agent.modules.agent_runtime import get_active_session_registry
    from agent.modules.agents import get_catalog_service
    from agent.modules.workflows import checkpoint_workflow, get_workflow_graph, make_run_config

    thread_id = resolve_thread_id(thread_id)
    if any(session["thread_id"] == thread_id for session in get_active_session_registry().list_active()):
        return None
    try:
        workflow = await checkpoint_workflow(thread_id)
        if not workflow:
            agent = get_catalog_service().get_agent(agent_name)
            if agent is None:
                return None
            workflow = agent.graph_type
        graph = get_workflow_graph(workflow)
        state = await graph.aget_state(make_run_config(thread_id=thread_id))
        latest_checkpoint_id = str(_checkpoint_configurable(state.config).get("checkpoint_id") or "")
        # Continuation uses the latest checkpoint, so historical branches must
        # not offer an action that would resume a different branch.
        if checkpoint_id and checkpoint_id != latest_checkpoint_id:
            return None
        if not state.next or not state.values.get("messages"):
            return None
        if getattr(state, "interrupts", ()) or any(task.interrupts for task in state.tasks):
            return None
        task_errors = [str(task.error) for task in state.tasks if task.error]
    except Exception as exc:
        logger.debug("Failed to read continuation state for thread %s: %s", thread_id, exc)
        return None
    from agent.modules.conversations.repository import get_conversation_thread_repository

    try:
        saved_error = await get_conversation_thread_repository().get_run_error(thread_id, latest_checkpoint_id)
        if saved_error is not None:
            return {**saved_error, "message": friendly_agent_error_message(
                saved_error.get("message") or saved_error["content"], code=saved_error["code"],
            )}
    except Exception as exc:
        logger.debug("Failed to load saved error for thread %s: %s", thread_id, exc)
    code = "execution_failed" if task_errors else "execution_incomplete"
    content = "\n\n".join(task_errors) if task_errors else "The previous response stopped before finishing. Continue from the last saved step."
    return {
        "checkpoint_id": latest_checkpoint_id,
        "code": code,
        "content": content,
        "message": friendly_agent_error_message(content, code=code),
    }


async def record_thread_run_error(thread_id: str, event: dict[str, Any]) -> None:
    """Persist the displayed stream error against its failed checkpoint."""
    from agent.modules.conversations.repository import get_conversation_thread_repository

    thread_id = resolve_thread_id(thread_id)
    checkpoint = await get_history_checkpointer().aget_tuple({
        "configurable": {"thread_id": thread_id, "checkpoint_ns": ""},
    })
    if checkpoint is None:
        return
    checkpoint_id = _checkpoint_id_from_tuple(checkpoint)
    if not checkpoint_id:
        return
    await get_conversation_thread_repository().record_run_error(
        thread_id=thread_id,
        checkpoint_id=checkpoint_id,
        code=str(event.get("code") or "unknown"),
        content=str(event.get("content") or event.get("message") or "Chat failed"),
        message=friendly_agent_error_message(event.get("message") or event.get("content"), code=str(event.get("code") or "unknown")),
    )
