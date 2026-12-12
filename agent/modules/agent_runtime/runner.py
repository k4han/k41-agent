
from agent.modules.tools import PermissionMode, attachment_upload_path
import asyncio
import base64
import binascii
from contextlib import contextmanager
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncGenerator, Iterator, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.types import Command
from agent.shared.infrastructure.parsing import (
    extract_final_text_content,
    extract_message_model_name,
    extract_message_thinking,
    extract_tool_display_content,
    extract_tool_work_evidence,
)
from agent.shared.infrastructure.thinking_parser import (
    ContentWithThinking,
    ThinkingTagStreamParser,
    extract_thinking_from_text,
    parse_content_for_thinking,
    reasoning_summary_text,
    strip_thinking_tags,
)

from agent.modules.agent_runtime.input_messages import DEFAULT_ATTACHMENT_PROMPT
from agent.modules.agent_runtime.active_sessions import (
    ActiveSession,
    SESSION_STEP_RESPONDING,
    SESSION_STEP_THINKING,
    get_active_session_registry,
    current_session_id_var,
    current_thread_id_var,
)
from agent.shared.infrastructure.errors import ThreadGraphConflictError, WorkspaceCommandError
from agent.shared.thread_ids import SessionManager, resolve_thread_id
from agent.modules.browser import browser_run_lifecycle
from agent.modules.acp import (
    ACP_LIVE_EVENT,
    ACP_LIVE_KWARG,
    PERMISSION_INTERRUPT_TYPE as ACP_PERMISSION_INTERRUPT_TYPE,
    permission_request_event as acp_permission_request_event,
)
from agent.modules.workflows import (
    ACP_AGENT_GRAPH_TYPE,
    checkpoint_workflow,
    get_workflow_graph,
    graph_family_for,
    thread_graph_family,
    make_run_config,
    make_run_context,
)
from agent.modules.usage import attach_usage_context, build_usage_context
from agent.modules.usage import load_usage_context
from agent.modules.workflows import remember_workspace_command
from agent.modules.tools import (
    ASK_USER_INTERRUPT_TYPE,
    ASK_USER_TOOL_NAME,
    PLAN_MODE_TOOL_NAME,
    PLAN_REVIEW_INTERRUPT_TYPE,
    AskUserAnswerResumePayload,
    HumanResumePayload,
    PlanModeResumePayload,
)
from agent.modules.workspaces import WorkspaceRef
from agent.modules.agent_runtime.workspace_admission import guard_workspace_run
from agent.modules.agent_runtime.protocol import stream_graph

if TYPE_CHECKING:
    from agent.modules.agent_runtime.chat_message_queue import ChatQueueTurn

logger = logging.getLogger(__name__)

MAX_CHAT_ATTACHMENTS = 10
MAX_FILE_ATTACHMENT_BYTES = 30 * 1024 * 1024
MAX_TEXT_ATTACHMENT_BYTES = 30 * 1024 * 1024
MAX_IMAGE_ATTACHMENT_BYTES = 30 * 1024 * 1024
MAX_TOTAL_ATTACHMENT_BYTES = 60 * 1024 * 1024


def resolve_approval_supported(usage_context, thread_id: str, *, surfaces_interrupts: bool) -> bool:
    """Only a live dashboard stream can deliver and resume approvals."""
    if not surfaces_interrupts:
        return False
    from agent.shared.thread_ids import storage_thread_id
    platform = str((usage_context or {}).get("platform", ""))
    return platform == "api" or (not platform and storage_thread_id(thread_id).startswith("api_"))


def build_run_params(
    *,
    platform: str,
    user_id: str,
    user_input: str,
    thread_id: str | None = None,
    workflow: str | None = None,
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    working_dir: str | None = None,
    context_compact_threshold: int | None = None,
    channel_context_trim_threshold: int | None = None,
    channel_id: str = "",
    agent_name: str = "default",
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: PermissionMode | None = None,
    acp_config_options: dict[str, str] | None = None,
    browser_owner_id: str | None = None,
    allowed_skill_names: list[str] | None = None,
    attachments: list[Any] | None = None,
    resume: bool = False,
    resume_payload: dict[str, Any] | None = None,
    checkpoint_id: str | None = None,
) -> dict[str, Any]:
    """Build run parameters for agent execution.

    All config is loaded from agent_name, with optional overrides.

    Args:
        platform: Platform identifier (telegram, discord, api, etc.)
        user_id: User identifier
        user_input: User message
        thread_id: Existing session thread ID to resume
        workflow: Override agent's graph_type if needed
        workspace: Workspace reference for tools
        context_compact_threshold: Override agent's context_compact_threshold if needed
        channel_context_trim_threshold: Optional channel conversation token budget
        channel_id: Channel identifier (for multi-channel platforms)
        agent_name: Agent to use (loads config from catalog)
        provider: Override agent card provider for this run if needed
        model: Override agent card model for this run if needed
        acp_config_options: Override an ACP card's session options for this run
        attachments: Optional files attached to the user message
        resume: Request to resume execution from the last checkpoint
    """
    if resume_payload is not None:
        resume = True
    platform_name = str(getattr(platform, "value", platform) or "")
    if channel_context_trim_threshold is None and platform_name in {"telegram", "discord", "zalo"}:
        from agent.shared.config import get_config_service
        channel_context_trim_threshold = get_config_service().get_int(
            f"channels.{platform_name}.context_trim_threshold", 50_000,
        )
    params: dict[str, Any] = {
        "user_input": user_input,
        "thread_id": resolve_thread_id(thread_id) if thread_id else SessionManager.make_thread_id(platform, user_id, channel_id),
        "agent_name": agent_name,
        "workflow": workflow,
        "workspace": workspace if workspace is not None else working_dir,
        "context_compact_threshold": context_compact_threshold,
        "channel_context_trim_threshold": channel_context_trim_threshold,
        "provider": provider,
        "model": model,
        "allowed_skill_names": allowed_skill_names,
        "resume": resume,
        "usage_context": {
            "platform": str(getattr(platform, "value", platform) or ""),
            "user_id": str(user_id or ""),
            "channel_id": str(channel_id or ""),
        },
    }
    if browser_owner_id is not None:
        params["browser_owner_id"] = browser_owner_id
    if permission_mode is not None:
        params["permission_mode"] = PermissionMode(permission_mode)
    if reasoning_effort is not None:
        params["reasoning_effort"] = reasoning_effort
    if acp_config_options:
        params["acp_config_options"] = dict(acp_config_options)
    if checkpoint_id:
        params["checkpoint_id"] = checkpoint_id
    if resume_payload is not None:
        params["resume_payload"] = dict(resume_payload)
    normalized_attachments = _normalize_chat_attachments(attachments)
    if normalized_attachments:
        params["attachments"] = normalized_attachments
    return params


def _model_dump(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        result = dump()
        if isinstance(result, dict):
            return result
    return {}


def _strip_data_url_base64(value: str) -> str:
    if value.startswith("data:") and "," in value:
        return value.split(",", 1)[1]
    return value


def _clean_base64(value: str) -> str:
    return "".join(_strip_data_url_base64(value).split())


def _base64_size(value: str) -> int:
    clean_value = _clean_base64(value)
    if not clean_value:
        return 0
    padding = len(clean_value) - len(clean_value.rstrip("="))
    return max(0, (len(clean_value) * 3 // 4) - padding)


def _decode_image_base64(value: str, *, name: str) -> tuple[str, int]:
    clean_value = _clean_base64(value)
    if not clean_value:
        raise ValueError(f"Image attachment '{name}' is missing data.")

    estimated_size = _base64_size(clean_value)
    if estimated_size > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError(f"Image attachment '{name}' is too large.")

    try:
        decoded = base64.b64decode(clean_value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Image attachment '{name}' has invalid data.") from exc
    size = len(decoded)
    if size > MAX_IMAGE_ATTACHMENT_BYTES:
        raise ValueError(f"Image attachment '{name}' is too large.")
    return clean_value, size


def _normalize_chat_attachments(attachments: list[Any] | None) -> list[dict[str, Any]]:
    if not attachments:
        return []
    if len(attachments) > MAX_CHAT_ATTACHMENTS:
        raise ValueError(f"At most {MAX_CHAT_ATTACHMENTS} files can be attached.")

    total_size = 0
    normalized: list[dict[str, Any]] = []
    for index, attachment in enumerate(attachments, start=1):
        data = _model_dump(attachment)
        kind = str(data.get("kind") or "").strip().lower()
        if kind not in {"text", "image", "file"}:
            raise ValueError("Only text, image, and file attachments are supported.")

        name = str(data.get("name") or "").strip() or f"attachment-{index}"
        mime_type = str(data.get("mime_type") or "").strip()

        if kind == "text":
            content = data.get("content")
            if not isinstance(content, str):
                raise ValueError(f"Text attachment '{name}' is missing content.")
            size = len(content.encode("utf-8"))
            if size > MAX_TEXT_ATTACHMENT_BYTES:
                raise ValueError(f"Text attachment '{name}' is too large.")
            normalized.append(
                {
                    "name": name,
                    "mime_type": mime_type or "text/plain",
                    "size": size,
                    "kind": "text",
                    "content": content,
                }
            )
        elif kind == "file":
            base64_value = data.get("base64")
            content = data.get("content")
            if base64_value and isinstance(base64_value, str) and base64_value.strip():
                try:
                    raw_bytes = base64.b64decode(base64_value)
                except Exception as exc:
                    raise ValueError(f"File attachment '{name}' has invalid base64 data.") from exc
                size = len(raw_bytes)
            elif content and isinstance(content, str):
                raw_bytes = content.encode("utf-8")
                base64_value = base64.b64encode(raw_bytes).decode("ascii")
                size = len(raw_bytes)
            else:
                raise ValueError(f"File attachment '{name}' is missing content or base64 data.")

            if size > MAX_FILE_ATTACHMENT_BYTES:
                raise ValueError(f"File attachment '{name}' is too large.")

            normalized.append(
                {
                    "name": name,
                    "mime_type": mime_type or "application/octet-stream",
                    "size": size,
                    "kind": "file",
                    "base64": base64_value,
                }
            )
        else:
            base64_value = data.get("base64")
            if not isinstance(base64_value, str) or not base64_value.strip():
                raise ValueError(f"Image attachment '{name}' is missing data.")
            base64_value, size = _decode_image_base64(base64_value, name=name)
            normalized.append(
                {
                    "name": name,
                    "mime_type": mime_type or "image/png",
                    "size": size,
                    "kind": "image",
                    "base64": base64_value,
                }
            )

        total_size += size
        if total_size > MAX_TOTAL_ATTACHMENT_BYTES:
            raise ValueError("Attached files exceed the total payload limit.")

    return normalized


def _attachment_metadata(attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for attachment in attachments:
        result.append(
            {
                "name": attachment["name"],
                "mime_type": attachment["mime_type"],
                "size": attachment["size"],
                "kind": attachment["kind"],
            }
        )
    return result


def _text_attachment_block(attachment: dict[str, Any]) -> dict[str, str]:
    text = (
        f"Attached text file: {attachment['name']}\n"
        f"MIME type: {attachment['mime_type']}\n"
        f"Size: {attachment['size']} bytes\n\n"
        f"{attachment['content']}"
    )
    return {"type": "text", "text": text}


def _file_attachment_block(attachment: dict[str, Any], *, message_id: str | None = None) -> dict[str, str]:
    path = f".k41-agent/uploads/{attachment['name']}"
    if message_id is not None:
        path = f".k41-agent/{attachment_upload_path(attachment['name'], message_id=message_id).as_posix()}"
    text = (
        f"Attached file: {attachment['name']}\n"
        f"Workspace path: {path}\n"
        f"MIME type: {attachment['mime_type']}\n"
        f"Size: {attachment['size']} bytes\n\n"
        f"Note: This file is stored in your workspace at '{path}'. You can inspect and process it using bash (e.g. Python scripts with pandas, openpyxl, etc.) or filesystem tools."
    )
    return {"type": "text", "text": text}


def _image_metadata_block(attachment: dict[str, Any]) -> dict[str, str]:
    text = (
        f"Attached image: {attachment['name']}\n"
        f"MIME type: {attachment['mime_type']}\n"
        f"Size: {attachment['size']} bytes"
    )
    return {"type": "text", "text": text}


def _ingest_attachments_to_workspace(
    attachments: list[dict[str, Any]] | None,
    workspace: Any,
    *,
    message_id: str | None = None,
) -> None:
    if not attachments or workspace is None:
        return
    try:
        from agent.modules.tools import ingest_attachment_file
        from agent.modules.workspaces import derive_workspace_scope, resolve_workspace_ref

        ref = resolve_workspace_ref(workspace)
        scope = derive_workspace_scope(ref)
        ws_root = ref.locator if ref.backend == "local" and not ref.metadata.get("project_scope") else None

        for attachment in attachments:
            name = str(attachment.get("name") or "").strip()
            if not name:
                continue
            content_bytes: bytes | None = None
            if attachment.get("base64"):
                content_bytes = base64.b64decode(attachment["base64"])
            elif attachment.get("content"):
                content_bytes = str(attachment["content"]).encode("utf-8")
            if content_bytes is not None:
                ingest_attachment_file(
                    filename=name,
                    content_bytes=content_bytes,
                    workspace_scope=scope,
                    workspace_root=ws_root,
                    message_id=message_id,
                )
    except Exception as exc:
        logger.debug("Failed to ingest attachments into workspace: %s", exc)


async def _ingest_attachments_to_sandbox(
    attachments: list[Any] | None,
    workspace: Any,
    *,
    thread_id: str | None = None,
    message_id: str | None = None,
) -> None:
    """Persist attachments into a sandbox's ``.k41-agent`` mount.

    For ``modal``/``daytona`` backends the physical workspace lives inside the
    remote sandbox and cannot be populated by the synchronous host-only
    :func:`_ingest_attachments_to_workspace`. This helper ensures the remote
    ``.k41-agent`` directory exists and copies each attachment file into
    ``.k41-agent/uploads`` via the workspace backend.
    """
    if not attachments or workspace is None:
        return
    try:
        from agent.modules.workspaces import resolve_workspace_ref

        ref = resolve_workspace_ref(workspace)
        if ref.backend == "local":
            from agent.modules.projects import get_project_workspace_service
            projects = get_project_workspace_service()
            binding = await projects.find_binding(ref, thread_id=thread_id)
            if binding:
                from agent.modules.workspaces import get_workspace_file_io
                file_io = await get_workspace_file_io(binding, thread_id=thread_id)
                for attachment in _normalize_chat_attachments(attachments):
                    name = Path(str(attachment.get("name", "")).replace("\\", "/")).name
                    if not name:
                        continue
                    content = base64.b64decode(attachment["base64"]) if attachment.get("base64") else str(attachment.get("content", "")).encode()
                    path = attachment_upload_path(name, message_id=message_id).as_posix()
                    await file_io.write_bytes(f".k41-agent/{path}", content)
            return
        from agent.modules.tools import (
            ensure_sandbox_workspace_storage,
            ingest_attachment_file_to_sandbox,
        )

        normalized = _normalize_chat_attachments(attachments)
        if not normalized:
            return
        await ensure_sandbox_workspace_storage(ref, thread_id=thread_id)
        for attachment in normalized:
            name = str(attachment.get("name") or "").strip()
            if not name:
                continue
            if message_id is not None:
                name = attachment_upload_path(name, message_id=message_id).as_posix()
            content_bytes: bytes | None = None
            if attachment.get("base64"):
                try:
                    content_bytes = base64.b64decode(attachment["base64"])
                except Exception:
                    continue
            elif attachment.get("content"):
                content_bytes = str(attachment["content"]).encode("utf-8")
            if content_bytes is not None:
                await ingest_attachment_file_to_sandbox(
                    name, content_bytes, ref, thread_id=thread_id
                )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to ingest sandbox attachments: %s", exc)


def _make_user_message(
    user_input: str,
    attachments: list[Any] | None = None,
    workspace: Any = None,
    *,
    message_id: str | None = None,
    rendered_command: str | None = None,
) -> HumanMessage:
    """Build a message and persist attachments; call off the event loop."""
    user_message_id = message_id or f"user-{uuid4()}"
    normalized_attachments = _normalize_chat_attachments(attachments)
    if not normalized_attachments:
        return remember_workspace_command(HumanMessage(content=user_input, id=user_message_id), rendered_command)

    if workspace is not None:
        _ingest_attachments_to_workspace(normalized_attachments, workspace, message_id=message_id)

    content_blocks: list[dict[str, str]] = [
        {
            "type": "text",
            "text": user_input.strip() or DEFAULT_ATTACHMENT_PROMPT,
        }
    ]
    for attachment in normalized_attachments:
        if attachment["kind"] == "text":
            content_blocks.append(_text_attachment_block(attachment))
            continue
        if attachment["kind"] == "file":
            content_blocks.append(_file_attachment_block(attachment, message_id=message_id))
            continue
        content_blocks.append(_image_metadata_block(attachment))
        content_blocks.append(
            {
                "type": "image",
                "base64": attachment["base64"],
                "mime_type": attachment["mime_type"],
            }
        )

    message = HumanMessage(
        content=content_blocks,
        id=user_message_id,
        additional_kwargs={"attachments": _attachment_metadata(normalized_attachments)},
    )
    return remember_workspace_command(message, rendered_command)


async def clear_agent_session(
    *,
    platform: str,
    user_id: str,
    channel_id: str = "",
) -> None:
    """Clear the session history (checkpoint thread) for a specific user and channel."""
    from agent.modules.conversations import release_conversation_thread_agent
    from agent.modules.tools import stop_thread_processes
    from agent.modules.workspaces import delete_thread_workspace
    from agent.modules.workflows import delete_workflow_thread_tree

    thread_id = SessionManager.make_thread_id(platform, user_id, channel_id)
    stop_thread_processes(thread_id)
    await delete_thread_workspace(thread_id)
    await delete_workflow_thread_tree(thread_id)
    # The history is gone, so nothing ties this fixed thread id to its old agent.
    await release_conversation_thread_agent(thread_id)


def _graph_accepts_context(graph: Any) -> bool:
    context_schema = getattr(graph, "context_schema", Ellipsis)
    if context_schema is Ellipsis:
        return True
    return context_schema is not None


async def _record_conversation_thread(
    *,
    thread_id: str,
    agent_name: str,
    graph_family: str = "",
    provider: str | None = None,
    model: str | None = None,
    title: str = "",
    attachments: list[Any] | None = None,
    usage_context: dict[str, Any] | None = None,
) -> asyncio.Task[dict[str, Any] | None] | None:
    """Persist thread metadata and schedule title generation.

    Returns the scheduled title-generation task (resolving to the updated
    thread metadata, or ``None``) so stream runners can surface the rename
    in real time while the model is still generating its response.
    """
    try:
        from agent.modules.conversations import (
            THREAD_KIND_USER,
            get_conversation_thread,
            infer_thread_kind,
            schedule_conversation_title_generation,
            upsert_conversation_thread,
        )

        existing = await get_conversation_thread(thread_id)
        kind = str((existing or {}).get("kind") or infer_thread_kind(thread_id))
        resolved_title = title
        should_generate_title = False
        if kind == THREAD_KIND_USER:
            existing_title = str((existing or {}).get("title") or "").strip()
            if existing_title and existing_title != thread_id:
                resolved_title = ""
            else:
                should_generate_title = True

        identity = {
            key: value for key, value in (usage_context or {}).items()
            if key in {"platform", "user_id", "channel_id"}
        }
        await upsert_conversation_thread(
            thread_id=thread_id,
            agent_name=agent_name,
            graph_family=graph_family,
            provider=provider,
            model=model,
            title=resolved_title,
            kind=kind,
            **identity,
        )
        if should_generate_title:
            return schedule_conversation_title_generation(
                thread_id=thread_id,
                title=title,
                attachments=attachments,
            )
    except Exception as exc:
        logger.debug(
            "Failed to record conversation thread '%s': %s",
            thread_id,
            exc,
        )
    return None


class _StreamingChunkExtractor:
    """Extract (visible, thinking) deltas from a stream of ``AIMessageChunk`` events.

    The extractor carries enough state to handle ``<thinking>...</thinking>``
    tags that span two adjacent chunks. Structured ``type: "thinking"`` parts
    are routed to the thinking bucket directly while inline tags inside string
    content are split by :class:`ThinkingTagStreamParser`. This abstraction
    lets the runner always strip thinking from the visible stream while still
    being able to optionally surface those deltas through a separate event
    when the UI opts in.
    """

    def __init__(self) -> None:
        self._tag_parser = ThinkingTagStreamParser()

    def extract(self, event: Any) -> ContentWithThinking:
        metadata = event[1] if isinstance(event, tuple) and len(event) > 1 else {}
        if isinstance(metadata, dict) and (
            metadata.get("context_compaction") or "context_compaction" in metadata.get("tags", [])
        ):
            return ContentWithThinking(text="", thinking="")
        chunk = event[0] if isinstance(event, tuple) and event else event
        if not isinstance(chunk, AIMessageChunk):
            return ContentWithThinking(text="", thinking="")

        content = getattr(chunk, "content", None)
        parts = (
            [_split_chunk_part(part) for part in content]
            if isinstance(content, list)
            else [_split_chunk_part(content)]
        )

        # Classify per-part first then route visible strings through the
        # stateful tag parser so that ``<thinking>...</thinking>`` can be
        # handled when the open/close tag is split across chunk boundaries.
        visible_strings = "".join(part.text for part in parts if part.text)
        visible_delta = self._tag_parser.feed(visible_strings)
        thinking_delta = "".join(part.thinking for part in parts if part.thinking)
        # Chat Completions gateways stream reasoning beside the content.
        reasoning = (getattr(chunk, "additional_kwargs", None) or {}).get("reasoning_content")
        if isinstance(reasoning, str) and reasoning != thinking_delta:
            thinking_delta += reasoning
        if thinking_delta:
            return ContentWithThinking(
                text=visible_delta.text,
                thinking=visible_delta.thinking + thinking_delta,
            )
        return visible_delta

    def flush(self) -> ContentWithThinking:
        return self._tag_parser.flush()


def _split_chunk_part(value: Any) -> ContentWithThinking:
    """Classify a single chunk ``content`` part into (visible, thinking)."""
    if value is None:
        return ContentWithThinking(text="", thinking="")
    if isinstance(value, str):
        # The streaming parser handles cross-chunk tag boundaries; for a
        # single self-contained string we classify inline tags here.
        return ContentWithThinking(
            text=strip_thinking_tags(value),
            thinking=extract_thinking_from_text(value),
        )
    if isinstance(value, dict):
        part_type = str(value.get("type", "") or "").strip().lower()
        if part_type in {"thinking", "reasoning", "reasoning_content"}:
            for key in ("thinking", "reasoning", "reasoning_content"):
                nested = value.get(key)
                if isinstance(nested, str) and nested:
                    return ContentWithThinking(text="", thinking=nested)
            summary = value.get("summary")
            if isinstance(summary, list):
                return ContentWithThinking(
                    text="",
                    thinking=reasoning_summary_text(summary, streaming=True),
                )
            nested = value.get("text") or value.get("content")
            return ContentWithThinking(text="", thinking=_coerce_thinking_value(nested))
        text_value = value.get("text")
        if isinstance(text_value, str):
            return ContentWithThinking(
                text=strip_thinking_tags(text_value),
                thinking=extract_thinking_from_text(text_value),
            )
        nested_content = value.get("content")
        if nested_content is not None:
            return parse_content_for_thinking(nested_content)
        return ContentWithThinking(text="", thinking="")
    thinking_attr = (
        getattr(value, "thinking", None)
        or getattr(value, "reasoning", None)
        or getattr(value, "reasoning_content", None)
    )
    if isinstance(thinking_attr, str) and thinking_attr:
        return ContentWithThinking(text="", thinking=thinking_attr)
    text_attr = getattr(value, "text", None)
    if isinstance(text_attr, str):
        return ContentWithThinking(
            text=strip_thinking_tags(text_attr),
            thinking=extract_thinking_from_text(text_attr),
        )
    content_attr = getattr(value, "content", None)
    if content_attr is not None:
        return parse_content_for_thinking(content_attr)
    return ContentWithThinking(text="", thinking="")


def _extract_stream_chunk(event: Any, extractors: dict) -> tuple[str, ContentWithThinking]:
    metadata = event[1] if isinstance(event, tuple) and len(event) > 1 else {}
    message_id = str(metadata.get("run_id") or "")
    extractor = extractors.setdefault(message_id, _StreamingChunkExtractor())
    if metadata.get("message_finished"):
        extractors.pop(message_id, None)
        return message_id, extractor.flush()
    return message_id, extractor.extract(event)


def _coerce_thinking_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return parse_content_for_thinking(value).thinking


def _extract_message_chunk_content(event: Any) -> str:
    """Extract visible text from a chunked ``AIMessageChunk`` event.

    Used by call sites that need the legacy single-string representation
    and do not care about thinking deltas. Internally still strips inline
    ``<thinking>...</thinking>`` tags from the resulting string.
    """
    chunk = event[0] if isinstance(event, tuple) and event else event
    if not isinstance(chunk, AIMessageChunk):
        return ""

    content = getattr(chunk, "content", None)
    parts = (
        [_split_chunk_part(part) for part in content]
        if isinstance(content, list)
        else [_split_chunk_part(content)]
    )
    return "".join(part.text for part in parts if part.text)


def _message_id(message: Any) -> str:
    return str(getattr(message, "id", "") or "")


def _final_message_event(
    message: AIMessage, content: str, *, protocol_events: bool,
) -> dict[str, Any]:
    event = {"type": "final", "content": content}
    if protocol_events:
        event["message_id"] = _message_id(message)
        if model_name := extract_message_model_name(message):
            event["model_name"] = model_name
    return event


def _configurable(config: dict[str, Any]) -> dict[str, Any]:
    configurable = config.setdefault("configurable", {})
    if not isinstance(configurable, dict):
        configurable = {}
        config["configurable"] = configurable
    return configurable


def _config_checkpoint_id(config: dict[str, Any] | None) -> str:
    if not isinstance(config, dict):
        return ""
    configurable = config.get("configurable", {})
    if not isinstance(configurable, dict):
        return ""
    return str(configurable.get("checkpoint_id", "") or "")


def _config_with_checkpoint(config: dict[str, Any], checkpoint_id: str | None) -> dict[str, Any]:
    if not checkpoint_id:
        return config
    next_config = {**config, "configurable": dict(config.get("configurable", {}))}
    _configurable(next_config)["checkpoint_id"] = checkpoint_id
    _configurable(next_config).setdefault("checkpoint_ns", "")
    return next_config


def _tool_result_event(message: ToolMessage, *, include_message_id: bool = False) -> dict[str, Any]:
    event = {"type": "tool_result", "tool_call_id": message.tool_call_id,
             "name": message.name, "content": extract_tool_display_content(message)}
    if message.status == "error":
        event["status"] = "error"
    if include_message_id and message.id:
        event["message_id"] = message.id
    if include_message_id and (evidence := extract_tool_work_evidence(message)):
        event["work_evidence"] = evidence
    if isinstance(message.artifact, dict) and message.artifact.get("browser"):
        event["browser_artifact"] = message.artifact["browser"]
    if isinstance(message.artifact, dict) and message.artifact.get("subagent"):
        event["subagent"] = message.artifact["subagent"]
    return event


def _normalize_plan_resume_payload(
    resume_payload: dict[str, Any] | None,
) -> PlanModeResumePayload | None:
    if resume_payload is None:
        return None
    return PlanModeResumePayload.model_validate(resume_payload)


def _normalize_human_resume_payload(
    resume_payload: dict[str, Any] | None,
) -> HumanResumePayload | None:
    if resume_payload is None:
        return None
    action = str(resume_payload.get("action") or "").strip()
    if action == "browser_handoff":
        from agent.modules.browser import BrowserHandoffResume
        return BrowserHandoffResume.model_validate(resume_payload)
    if action == "permission":
        from agent.modules.tools import PermissionResume
        return PermissionResume.model_validate(resume_payload)
    if action == "acp_permission":
        from agent.modules.tools import AcpPermissionResume
        return AcpPermissionResume.model_validate(resume_payload)
    if action == "answer":
        return AskUserAnswerResumePayload.model_validate(resume_payload)
    return _normalize_plan_resume_payload(resume_payload)


def _resolve_agent_name_for_resume(
    catalog: Any,
    agent_name: str,
    resume_payload: HumanResumePayload | None,
    *,
    source_agent_name: str = "",
) -> str:
    if resume_payload is None or resume_payload.action != "approve":
        return agent_name

    target_agent = str(resume_payload.target_agent or "").strip()
    if not target_agent:
        raise ValueError("Target agent is required to approve a plan.")

    target_config = catalog.get_agent(target_agent)
    target_card = catalog.get_agent_card(target_agent)
    if target_config is None or target_card is None:
        raise ValueError(f"Agent '{target_agent}' not found in catalog.")
    if target_config.graph_type == ACP_AGENT_GRAPH_TYPE:
        raise ValueError("A plan cannot be handed to an ACP agent.")
    if target_card.internal or not target_card.valid:
        raise ValueError(f"Agent '{target_agent}' cannot be selected for plan approval.")
    source_agent = str(source_agent_name or "").strip()
    if source_agent:
        if target_agent == source_agent:
            raise ValueError("Plan approval target cannot be the planner agent.")
        source_card = catalog.get_agent_card(source_agent)
        if source_card is None:
            raise ValueError(
                f"Agent '{source_agent}' cannot be validated for plan approval."
            )
        allowed_targets = list(getattr(source_card, "plan_approval_targets", []) or [])
        if allowed_targets and target_agent not in allowed_targets:
            raise ValueError(
                f"Agent '{target_agent}' is not allowed as a plan approval target for "
                f"agent '{source_agent}'."
            )
    return target_agent


def _validate_plan_resume_payload(
    resume_payload: PlanModeResumePayload | None,
) -> None:
    if resume_payload is None:
        return
    if resume_payload.action == "approve":
        if not str(resume_payload.target_agent or "").strip():
            raise ValueError("Target agent is required to approve a plan.")
        return
    if not str(resume_payload.feedback or "").strip():
        raise ValueError("Feedback is required to revise a plan.")


def _validate_human_resume_payload(
    resume_payload: HumanResumePayload | None,
) -> None:
    if resume_payload is None:
        return
    if resume_payload.action in {"answer", "permission", "acp_permission", "browser_handoff"}:
        return
    _validate_plan_resume_payload(resume_payload)


async def _assert_thread_graph_family(thread_id: str, resolved_workflow: str, agent_config: Any) -> None:
    """Keep a thread on one side of the ACP boundary.

    An ACP session does not hold what a model agent said earlier in the thread,
    and model agents would inherit ACP tool messages they never made.
    """
    family = graph_family_for(resolved_workflow)
    if family != graph_family_for(agent_config.graph_type):
        raise ValueError(f"Workflow '{resolved_workflow}' cannot run agent '{agent_config.name}'.")
    bound_family = await thread_graph_family(thread_id)
    if bound_family and bound_family != family:
        raise ThreadGraphConflictError(
            "This conversation cannot switch between an ACP agent and other agents. "
            "Start a new conversation, or send /clear in a chat channel."
        )


async def _update_thread_agent(thread_id: str, agent_name: str, graph_family: str = "") -> None:
    try:
        from agent.modules.conversations import upsert_conversation_thread

        await upsert_conversation_thread(
            thread_id=thread_id,
            agent_name=agent_name,
            graph_family=graph_family,
        )
    except Exception as exc:
        logger.debug(
            "Failed to update conversation thread '%s' agent to '%s': %s",
            thread_id,
            agent_name,
            exc,
        )


async def _get_plan_resume_source_agent_name(
    thread_id: str,
    agent_name: str,
    resume_payload: HumanResumePayload | None,
) -> str:
    if resume_payload is None or resume_payload.action != "approve":
        return ""

    try:
        from agent.modules.conversations import get_conversation_thread

        thread = await get_conversation_thread(thread_id)
    except Exception as exc:
        logger.debug(
            "Failed to load conversation thread '%s' for plan approval validation: %s",
            thread_id,
            exc,
        )
        thread = None

    thread_agent = ""
    if isinstance(thread, dict):
        thread_agent = str(thread.get("agent_name") or "").strip()
    if thread_agent:
        return thread_agent

    target_agent = str(resume_payload.target_agent or "").strip()
    current_agent = str(agent_name or "").strip()
    return current_agent if current_agent and current_agent != target_agent else ""


def _interrupt_value(interrupt_obj: Any) -> Any:
    return getattr(interrupt_obj, "value", None)


def _interrupt_id(interrupt_obj: Any) -> str:
    return str(getattr(interrupt_obj, "id", "") or "")


def _find_tool_call_id(
    messages: list[Any],
    tool_name: str,
    fallback: str = "",
) -> str:
    for message in reversed(messages):
        tool_calls = getattr(message, "tool_calls", None) or []
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            name = tool_call.get("name")
            if name == "execute_tool":
                name = (tool_call.get("args") or {}).get("tool_name")
            if name == tool_name:
                call_id = str(tool_call.get("id") or "")
                if not fallback or call_id == fallback:
                    return call_id or fallback
    return fallback


def _find_plan_tool_call_id(messages: list[Any], fallback: str = "") -> str:
    return _find_tool_call_id(messages, PLAN_MODE_TOOL_NAME, fallback)


def _allow_pending_control_resume(config, snapshot) -> None:
    call_ids = []
    planners = {}
    for pending in getattr(snapshot, "interrupts", ()):
        value = _interrupt_value(pending)
        if isinstance(value, dict) and value.get("type") in {PLAN_REVIEW_INTERRUPT_TYPE, ASK_USER_INTERRUPT_TYPE}:
            if call_id := value.get("tool_call_id"):
                call_ids.append(call_id)
                if value.get("type") == PLAN_REVIEW_INTERRUPT_TYPE:
                    planners[call_id] = value.get("planner_agent") or (
                        getattr(snapshot, "metadata", None) or {}
                    ).get("k41_run_agent_name")
    if call_ids:
        config["configurable"]["pending_control_tool_call_ids"] = call_ids
    if planners:
        config["configurable"]["pending_plan_agents"] = planners


def _tool_permission_resume(thread_id, snapshot, approval):
    """Address the current interrupt and preserve its reply across node replays."""
    from agent.modules.tools import get_permissions

    pending_requests = []
    for pending in getattr(snapshot, "interrupts", ()):
        value = _interrupt_value(pending)
        if isinstance(value, dict) and value.get("type") == "permission_request":
            pending_requests.append(pending)
    if getattr(approval, "action", None) != "permission":
        if pending_requests:
            raise ValueError("Answer the pending permission request before continuing.")
        return None
    matches = [pending for pending in pending_requests if pending.value.get("request_id") == approval.request_id]
    if len(matches) != 1:
        raise ValueError("The response does not match the pending permission request.")
    pending = matches[0]
    request = pending.value
    # Older checkpoints carry the original request ID but omit the message ID.
    message_id = next((_message_id(message) for message in reversed((snapshot.values or {}).get("messages", []))
                       if any(call.get("id") == request.get("tool_call_id")
                              for call in getattr(message, "tool_calls", ()))), None)
    get_permissions().record_reply(thread_id, request, approval, message_id=message_id)
    return Command(resume={_interrupt_id(pending): approval.model_dump(exclude_none=True)})


def _plan_review_events_from_value_event(event: dict[str, Any]) -> list[dict[str, Any]]:
    raw_interrupts = event.get("__interrupt__")
    if not raw_interrupts:
        return []
    if not isinstance(raw_interrupts, (list, tuple)):
        raw_interrupts = [raw_interrupts]

    messages = event.get("messages", [])
    messages = messages if isinstance(messages, list) else []
    out: list[dict[str, Any]] = []
    for interrupt_obj in raw_interrupts:
        value = _interrupt_value(interrupt_obj)
        if not isinstance(value, dict):
            continue
        if value.get("type") != PLAN_REVIEW_INTERRUPT_TYPE:
            continue
        tool_call_id = str(value.get("tool_call_id") or "")
        tool_call_id = _find_plan_tool_call_id(messages, tool_call_id)
        out.append(
            {
                "type": PLAN_REVIEW_INTERRUPT_TYPE,
                "tool_call_id": tool_call_id,
                "interrupt_id": _interrupt_id(interrupt_obj),
                "plan": str(value.get("plan") or ""),
            }
        )
    return out


def _user_input_request_events_from_value_event(
    event: dict[str, Any],
) -> list[dict[str, Any]]:
    raw_interrupts = event.get("__interrupt__")
    if not raw_interrupts:
        return []
    if not isinstance(raw_interrupts, (list, tuple)):
        raw_interrupts = [raw_interrupts]

    messages = event.get("messages", [])
    messages = messages if isinstance(messages, list) else []
    out: list[dict[str, Any]] = []
    for interrupt_obj in raw_interrupts:
        value = _interrupt_value(interrupt_obj)
        if not isinstance(value, dict):
            continue
        if value.get("type") == "browser_handoff_request":
            out.append({**value, "interrupt_id": _interrupt_id(interrupt_obj)})
            continue
        if value.get("type") == "permission_request":
            from agent.modules.tools import permission_request_event
            out.append(permission_request_event(value, _interrupt_id(interrupt_obj)))
            continue
        if value.get("type") == ACP_PERMISSION_INTERRUPT_TYPE:
            out.append(acp_permission_request_event(value, _interrupt_id(interrupt_obj)))
            continue
        if value.get("type") != ASK_USER_INTERRUPT_TYPE:
            continue
        tool_call_id = str(value.get("tool_call_id") or "")
        tool_call_id = _find_tool_call_id(
            messages,
            ASK_USER_TOOL_NAME,
            tool_call_id,
        )
        out.append(
            {
                "type": ASK_USER_INTERRUPT_TYPE,
                "tool_call_id": tool_call_id,
                "interrupt_id": _interrupt_id(interrupt_obj),
                "title": str(value.get("title") or ""),
                "questions": value.get("questions") or [],
                "submit_label": str(value.get("submit_label") or ""),
            }
        )
    return out


async def get_pending_chat_requests(thread_id: str, *, checkpoint_id: str, agent_name: str) -> list[dict[str, Any]]:
    """Project live requests from the same checkpoint as the loaded transcript."""
    from agent.modules.agents import get_catalog_service
    from agent.modules.workflows import graph_name_for_thread

    if not checkpoint_id:
        return []
    try:
        workflow = await checkpoint_workflow(thread_id)
        if not workflow:
            agent = get_catalog_service().get_agent(agent_name)
            workflow = agent.graph_type if agent else await graph_name_for_thread(thread_id)
        graph = get_workflow_graph(workflow)
        state = await graph.aget_state(make_run_config(thread_id=thread_id))
        if _config_checkpoint_id(state.config) != checkpoint_id:
            return []
        event = {
            "__interrupt__": [item for task in state.tasks for item in task.interrupts],
            "messages": (state.values or {}).get("messages", []),
        }
        return [
            *_plan_review_events_from_value_event(event),
            *(item for item in _user_input_request_events_from_value_event(event)
              if item["type"] != "browser_handoff_request"),
        ]
    except Exception:
        logger.debug("Failed to load pending requests for %s", thread_id, exc_info=True)
        return []


def _run_config_from_checkpoint(
    *,
    base_config: dict[str, Any],
    checkpoint_config: dict[str, Any],
) -> dict[str, Any]:
    next_config = {**base_config, "configurable": dict(base_config.get("configurable", {}))}
    checkpoint_configurable = checkpoint_config.get("configurable", {})
    if isinstance(checkpoint_configurable, dict):
        _configurable(next_config).update(checkpoint_configurable)
    return next_config


def _replace_human_message_text(message: HumanMessage, text: str) -> HumanMessage:
    content = message.content
    if isinstance(content, list):
        attachment_parts: list[Any] = []
        for part in content:
            if isinstance(part, dict):
                part_type = str(part.get("type") or "").strip().lower()
                if part_type == "image_url":
                    attachment_parts.append(part)
                    continue
                if part_type == "text":
                    text_value = part.get("text")
                    if isinstance(text_value, str) and text_value.startswith("Attached "):
                        attachment_parts.append(part)
                        continue
                    # Skip original user text blocks; they will be replaced.
                    continue
                attachment_parts.append(part)
            else:
                attachment_parts.append(part)
        next_content: list[Any] = []
        next_content.extend(attachment_parts)
        next_content.append({"type": "text", "text": text})
        return message.model_copy(update={"content": next_content})
    return message.model_copy(update={"content": text})


async def _find_message_source_state(
    graph: Any,
    *,
    config: dict[str, Any],
    source_checkpoint_id: str,
    message_index: int,
):
    async for state in graph.aget_state_history(config):
        if _config_checkpoint_id(getattr(state, "config", None)) != source_checkpoint_id:
            continue
        messages = (getattr(state, "values", {}) or {}).get("messages", [])
        if message_index >= len(messages):
            raise ValueError("Message index is outside the checkpoint state.")
        message = messages[message_index]
        if not isinstance(message, HumanMessage):
            raise ValueError("Only user messages can be edited.")
        parent_config = getattr(state, "parent_config", None)
        if not parent_config:
            raise ValueError("Cannot edit the first checkpoint in a thread.")
        return state, message

    raise ValueError("Source checkpoint was not found.")


@contextmanager
def track_active_session(
    thread_id: str, agent_name: str, *, usage_context: dict[str, Any] | None = None,
) -> Iterator[str]:
    """Track an active agent session for a thread.

    Sessions are reference-counted per thread: nested or overlapping runs on
    the same thread reuse the existing session, and the session is
    unregistered only when the last reference is released. This keeps the
    dashboard running state stable for a run's full lifecycle (including
    background task completion hooks and retries).
    """
    import asyncio
    registry = get_active_session_registry()
    identity = build_usage_context(thread_id, usage_context)
    session = ActiveSession(
        thread_id=thread_id,
        platform=identity.platform,
        user_id=identity.user_id,
        channel_id=identity.channel_id,
        agent_name=agent_name,
    )

    current_task = None
    try:
        current_task = asyncio.current_task()
    except RuntimeError:
        pass

    session_id = registry.acquire(session, task=current_task)
    session_token = current_session_id_var.set(session_id)
    thread_token = current_thread_id_var.set(thread_id)
    try:
        registry.update_step(session_id, SESSION_STEP_THINKING)
        yield session_id
    finally:
        current_thread_id_var.reset(thread_token)
        current_session_id_var.reset(session_token)
        registry.release(session_id)


async def _notification_context(context, workflow, usage_context, config):
    from agent.modules.notifications import active_manager

    manager = active_manager()
    if manager is None:
        return None, None
    values = await manager.run_context(context, workflow, usage_context)
    config.setdefault("metadata", {}).update(k41_notification_context=values)
    return manager, values


@browser_run_lifecycle
@guard_workspace_run
async def run_agent(
    user_input: str,
    thread_id: str,
    agent_name: str = "default",
    *,
    workflow: str | None = None,
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    working_dir: str | None = None,
    context_compact_threshold: int | None = None,
    channel_context_trim_threshold: int | None = None,
    allowed_tool_names: list[str] | None = None,
    allowed_skill_names: list[str] | None = None,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: PermissionMode | None = None,
    acp_config_options: dict[str, str] | None = None,
    browser_owner_id: str | None = None,
    attachments: list[Any] | None = None,
    usage_context: dict[str, Any] | None = None,
    resume: bool = False,
    resume_payload: dict[str, Any] | None = None,
    checkpoint_id: str | None = None,
) -> AsyncGenerator[str, None]:
    """Run a workflow graph and stream assistant chunks.

    Loads full config from agent_name, allows selective overrides.

    Args:
        user_input: User message
        thread_id: Session thread ID
        agent_name: Agent to use (loads config from catalog)
        workflow: Override agent's graph_type if needed
        workspace: Workspace reference for tools
        context_compact_threshold: Override agent's context_compact_threshold if needed
        channel_context_trim_threshold: Optional channel conversation token budget
        allowed_tool_names: Override agent's tools if needed
        provider: Override agent card provider for this run if needed
        model: Override agent card model for this run if needed
        attachments: Optional files attached to the user message
    """
    from agent.modules.agents import get_catalog_service

    catalog = get_catalog_service()
    normalized_resume_payload = _normalize_human_resume_payload(resume_payload)
    _validate_human_resume_payload(normalized_resume_payload)
    source_agent_name = await _get_plan_resume_source_agent_name(
        thread_id,
        agent_name,
        normalized_resume_payload,
    )
    agent_name = _resolve_agent_name_for_resume(
        catalog,
        agent_name,
        normalized_resume_payload,
        source_agent_name=source_agent_name,
    )
    if normalized_resume_payload is not None:
        resume = True
        # When resuming an interrupt (plan review / ask_user), ignore any
        # stale checkpoint_id from the client. LangGraph tracks the pending
        # interrupt on the latest checkpoint, so a stale id would resume from
        # the wrong state and appear as "stopped" after approval.
        checkpoint_id = None
    agent_config = catalog.get_agent(agent_name)
    if agent_config is None:
        raise ValueError(f"Agent '{agent_name}' not found in catalog")

    # Resolve: explicit params > agent config
    resolved_workflow = workflow or agent_config.graph_type
    if resolved_workflow == ACP_AGENT_GRAPH_TYPE:
        # ACP history is linear: the agent's session cannot rewind to a checkpoint.
        checkpoint_id = None

    thread_id = resolve_thread_id(thread_id)
    await _assert_thread_graph_family(thread_id, resolved_workflow, agent_config)
    approval_supported = resolve_approval_supported(usage_context, thread_id, surfaces_interrupts=False)
    usage_context = (await load_usage_context(thread_id, usage_context)).to_dict()
    graph = get_workflow_graph(resolved_workflow)
    config = attach_usage_context(
        make_run_config(thread_id=thread_id),
        build_usage_context(thread_id, usage_context),
    )
    config = _config_with_checkpoint(config, checkpoint_id)
    config["configurable"]["approval_supported"] = approval_supported

    context = make_run_context(
        workspace=workspace,
        working_dir=working_dir,
        context_compact_threshold=context_compact_threshold,
        channel_context_trim_threshold=channel_context_trim_threshold,
        agent_name=agent_name,
        allowed_tool_names=allowed_tool_names,
        allowed_skill_names=allowed_skill_names,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        permission_mode=permission_mode,
        browser_owner_id=browser_owner_id,
        acp_config_options=acp_config_options,
    )
    notifications, notification_context = await _notification_context(context, resolved_workflow, usage_context, config)
    if notifications and not resume:
        await notifications.prepare_new_run(thread_id)
    if isinstance(normalized_resume_payload, (PlanModeResumePayload, AskUserAnswerResumePayload)):
        try:
            _allow_pending_control_resume(config, await graph.aget_state(config))
        except Exception as exc:
            logger.debug("Could not read pending control tools for thread '%s': %s", thread_id, exc)
    if normalized_resume_payload is not None and normalized_resume_payload.action == "approve":
        await _update_thread_agent(thread_id, agent_name, graph_family_for(resolved_workflow))
    elif not resume and not checkpoint_id:
        await _record_conversation_thread(
            thread_id=thread_id,
            agent_name=agent_name,
            graph_family=graph_family_for(resolved_workflow),
            provider=provider,
            model=model,
            title=user_input,
            attachments=attachments,
            usage_context=usage_context,
        )

    stream_kwargs: dict[str, Any] = {
        "config": config,
        "stream_mode": "values",
    }
    if _graph_accepts_context(graph):
        stream_kwargs["context"] = context

    registry = get_active_session_registry()
    # Ensure sandbox ``.k41-agent`` is populated before the graph sees the message.
    if not resume and normalized_resume_payload is None and attachments and workspace is not None:
        await _ingest_attachments_to_sandbox(attachments, workspace, thread_id=thread_id)
    permission_command = None
    if resume and resolved_workflow != ACP_AGENT_GRAPH_TYPE and hasattr(graph, "aget_state"):
        permission_command = _tool_permission_resume(thread_id, await graph.aget_state(config), normalized_resume_payload)
    if permission_command is not None:
        input_data = permission_command
    elif normalized_resume_payload is not None:
        input_data = Command(resume=normalized_resume_payload.model_dump(exclude_none=True))
    elif resume:
        input_data = None
    else:
        user_message = await asyncio.to_thread(
            _make_user_message, user_input, attachments, workspace=workspace,
        )
        input_data = {"messages": [user_message]}

    with track_active_session(thread_id, agent_name, usage_context=usage_context) as session_id:
        async for event in stream_graph(
            graph, input_data,
            **stream_kwargs,
        ):
            for last in reversed(event.get("messages", [])):
                if isinstance(last, AIMessage) and not last.additional_kwargs.get("is_compact_summary"):
                    content = extract_final_text_content(getattr(last, "content", None))
                    if content:
                        registry.update_step(session_id, SESSION_STEP_RESPONDING)
                        yield content
                    elif (
                        last.additional_kwargs.get(ACP_LIVE_KWARG)
                        and last.additional_kwargs.get("reasoning_content")
                        and not last.tool_calls
                    ):
                        # Persisted ACP thoughts can follow the final visible answer.
                        continue
                break
        if notifications:
            await notifications.observe(graph, thread_id, notification_context)


@browser_run_lifecycle
@guard_workspace_run
async def run_agent_stream(
    user_input: str,
    thread_id: str,
    agent_name: str = "default",
    *,
    workflow: str | None = None,
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    working_dir: str | None = None,
    context_compact_threshold: int | None = None,
    channel_context_trim_threshold: int | None = None,
    allowed_tool_names: list[str] | None = None,
    allowed_skill_names: list[str] | None = None,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: PermissionMode | None = None,
    acp_config_options: dict[str, str] | None = None,
    browser_owner_id: str | None = None,
    attachments: list[Any] | None = None,
    usage_context: dict[str, Any] | None = None,
    resume: bool = False,
    resume_payload: dict[str, Any] | None = None,
    interrupt_id: str | None = None,
    checkpoint_id: str | None = None,
    emit_thinking: bool = False,
    workspace_command_mode: Literal["dashboard", "cli"] | None = None,
    _protocol_events: bool = False,
    _checkpoint_metadata: dict[str, Any] | None = None,
    _execution: Any = None,
    _async_notification_agent: str | None = None,
    _queue_turn: "ChatQueueTurn | None" = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Run a workflow graph and stream UI events (tool calls and text chunks).

    Loads full config from agent_name, allows selective overrides.

    Args:
        user_input: User message
        thread_id: Session thread ID
        agent_name: Agent to use (loads config from catalog)
        workflow: Override agent's graph_type if needed
        workspace: Workspace reference for tools
        context_compact_threshold: Override agent's context_compact_threshold if needed
        channel_context_trim_threshold: Optional channel conversation token budget
        allowed_tool_names: Override agent's tools if needed
        provider: Override agent card provider for this run if needed
        model: Override agent card model for this run if needed
        attachments: Optional files attached to the user message
        resume: Request to resume execution from the last checkpoint
        emit_thinking: When ``True``, also yield ``{"type": "thinking", ...}``
            events for reasoning deltas so the UI can render them in real
            time. ``thinking`` is always stripped from the visible text
            events regardless of this flag, so the default ``False`` simply
            suppresses the extra events.
    """
    from agent.modules.agents import get_catalog_service

    catalog = get_catalog_service()
    internal_timeout = _execution is not None and (resume_payload or {}).get("action") == "ask_user_timeout"
    normalized_resume_payload = _normalize_human_resume_payload(None if internal_timeout else resume_payload)
    _validate_human_resume_payload(normalized_resume_payload)
    source_agent_name = await _get_plan_resume_source_agent_name(
        thread_id,
        agent_name,
        normalized_resume_payload,
    )
    agent_name = _resolve_agent_name_for_resume(
        catalog,
        agent_name,
        normalized_resume_payload,
        source_agent_name=source_agent_name,
    )
    if normalized_resume_payload is not None:
        resume = True
        # When resuming an interrupt (plan review / ask_user), ignore any
        # stale checkpoint_id from the client. LangGraph tracks the pending
        # interrupt on the latest checkpoint, so a stale id would resume from
        # the wrong state and appear as "stopped" after approval.
        checkpoint_id = None
    agent_config = catalog.get_agent(agent_name)
    if agent_config is None:
        raise ValueError(f"Agent '{agent_name}' not found in catalog")

    thread_id = resolve_thread_id(thread_id)
    # Plan approval uses the target agent's workflow to hand off the run.
    if resume and workflow is None and _execution is None and getattr(normalized_resume_payload, "action", None) != "approve":
        workflow = await checkpoint_workflow(thread_id, checkpoint_id)
    resolved_workflow = workflow or agent_config.graph_type
    if resolved_workflow == ACP_AGENT_GRAPH_TYPE:
        # ACP history is linear: the agent's session cannot rewind to a checkpoint.
        checkpoint_id = None

    await _assert_thread_graph_family(thread_id, resolved_workflow, agent_config)
    approval_supported = resolve_approval_supported(usage_context, thread_id, surfaces_interrupts=True)
    if _execution is not None and _execution.source == "scheduled" and browser_owner_id:
        approval_supported = True
    if (_checkpoint_metadata and _checkpoint_metadata.get("k41_parent_thread_id")
            and not _checkpoint_metadata.get("k41_async_task_id")):
        approval_supported = False
    usage_context = (await load_usage_context(thread_id, usage_context)).to_dict()
    graph = get_workflow_graph(resolved_workflow)
    config = attach_usage_context(
        make_run_config(thread_id=thread_id),
        build_usage_context(thread_id, usage_context),
    )
    config = _config_with_checkpoint(config, checkpoint_id)
    config["configurable"]["approval_supported"] = approval_supported

    context = make_run_context(
        workspace=workspace,
        working_dir=working_dir,
        context_compact_threshold=context_compact_threshold,
        channel_context_trim_threshold=channel_context_trim_threshold,
        agent_name=agent_name,
        allowed_tool_names=allowed_tool_names,
        allowed_skill_names=allowed_skill_names,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        permission_mode=permission_mode,
        browser_owner_id=browser_owner_id,
        acp_config_options=acp_config_options,
    )
    if _queue_turn is not None:
        workspace_commands = workspace_command_mode == "dashboard" or (resume and _queue_turn.workspace_commands_enabled)
        _queue_turn.bind(
            graph, context, resolved_workflow, workspace, usage_context,
            workspace_commands=workspace_commands and resolved_workflow != ACP_AGENT_GRAPH_TYPE,
        )
    rendered_command = None
    if workspace_command_mode and not resume and _execution is None:
        if resolved_workflow != ACP_AGENT_GRAPH_TYPE:
            from agent.modules.workspaces import expand_workspace_command

            try:
                rendered_command = await expand_workspace_command(
                    user_input, workspace if workspace is not None else working_dir,
                    thread_id=thread_id, required=workspace_command_mode == "cli",
                )
            except WorkspaceCommandError as exc:
                if _queue_turn is None or _queue_turn.message is None:
                    raise
                _queue_turn.reject_command(_queue_turn.message, exc)
                return
        elif workspace_command_mode == "cli":
            raise WorkspaceCommandError("Workspace Markdown commands require a K41 model agent.")
    config["configurable"]["async_subagents_supported"] = (approval_supported and resolved_workflow != ACP_AGENT_GRAPH_TYPE
        and (_execution is None or _execution.source != "scheduled"))
    if _async_notification_agent:
        config["configurable"]["async_notification_agent"] = _async_notification_agent
    config["metadata"] = {**config.get("metadata", {}), "k41_run_workflow": resolved_workflow,
                          "k41_run_agent_name": agent_name}
    if config["configurable"]["async_subagents_supported"]:
        from agent.modules.agent_runtime.async_subagents.service import _run_context
        config["metadata"]["k41_run_context"] = {**_run_context(context), "usage_context": usage_context}
    if _execution is not None:
        _execution.agent_name, _execution.workflow = agent_name, resolved_workflow
    if _checkpoint_metadata:
        config["metadata"] = {**config.get("metadata", {}), **_checkpoint_metadata}
    notifications, notification_context = (None, None)
    if _execution is None:
        notifications, notification_context = await _notification_context(context, resolved_workflow, usage_context, config)
        if notifications and not resume:
            await notifications.prepare_new_run(thread_id)
    conversation_title_task: asyncio.Task[dict[str, Any] | None] | None = None
    if not resume and not checkpoint_id and (_execution is None or _execution.source == "start"):
        conversation_title_task = await _record_conversation_thread(
            thread_id=thread_id,
            agent_name=agent_name,
            graph_family=graph_family_for(resolved_workflow),
            provider=provider,
            model=model,
            title=user_input,
            attachments=attachments,
            usage_context=usage_context,
        )

    seen_ids: set[str] = set()
    state = None
    if resume or _execution is not None:
        try:
            state = await graph.aget_state(config)
            if resume:
                _allow_pending_control_resume(config, state)
            if state and state.values and "messages" in state.values:
                for msg in state.values["messages"]:
                    msg_id = _message_id(msg)
                    if msg_id:
                        seen_ids.add(msg_id)
        except Exception as exc:
            logger.warning("Failed to fetch historical messages for resume: %s", exc)

    stream_kwargs: dict[str, Any] = {
        "config": config,
        "stream_mode": ["messages", "values", "custom"],
    }
    if _graph_accepts_context(graph):
        stream_kwargs["context"] = context

    if approval_supported or _execution is not None:
        stream_kwargs["durability"] = "sync"
    if _execution is not None:
        stream_kwargs["control"] = _execution.control

    registry = get_active_session_registry()
    queued_message = _queue_turn.message if _queue_turn is not None else None
    if not resume and normalized_resume_payload is None and attachments and workspace is not None:
        await _ingest_attachments_to_sandbox(
            attachments, workspace, thread_id=thread_id,
            message_id=queued_message.message_id if queued_message is not None else None,
        )
    if _execution is not None:
        input_data = _execution.input
        user_message_id = None
        current_user_seen = True
    elif resume:
        input_data = None
        user_message_id = None
        current_user_seen = True
        if normalized_resume_payload is not None:
            reply = normalized_resume_payload.model_dump(exclude_none=True)
            if interrupt_id:
                waiting = next((item for item in getattr(state, "interrupts", ()) if item.id == interrupt_id), None)
                request_type = {
                    "answer": ASK_USER_INTERRUPT_TYPE, "approve": PLAN_REVIEW_INTERRUPT_TYPE,
                    "revise": PLAN_REVIEW_INTERRUPT_TYPE, "permission": "permission_request",
                    "acp_permission": ACP_PERMISSION_INTERRUPT_TYPE, "browser_handoff": "browser_handoff_request",
                }[normalized_resume_payload.action]
                value = _interrupt_value(waiting)
                if (not isinstance(value, dict) or value.get("type") != request_type
                        or ("request_id" in reply and value.get("request_id") != reply["request_id"])
                        or ("handoff_id" in reply and value.get("handoff_id") != reply["handoff_id"])):
                    raise ValueError("The response does not match the pending request.")
                if resolved_workflow != ACP_AGENT_GRAPH_TYPE:
                    reply = {interrupt_id: reply}
            input_data = Command(resume=reply)
    else:
        user_message = await asyncio.to_thread(
            _make_user_message, user_input, attachments, workspace=workspace, rendered_command=rendered_command,
            **({"message_id": queued_message.message_id} if queued_message is not None else {}),
        )
        input_data = {"messages": [user_message]}
        user_message_id = _message_id(user_message)
        current_user_seen = False
        if queued_message is not None:
            yield _queue_turn.announce_turn_input()

    if resume and resolved_workflow != ACP_AGENT_GRAPH_TYPE:
        permission_command = _tool_permission_resume(thread_id, state, normalized_resume_payload)
        if permission_command is not None:
            input_data = permission_command

    if normalized_resume_payload is not None and normalized_resume_payload.action == "approve":
        await _update_thread_agent(thread_id, agent_name, graph_family_for(resolved_workflow))

    title_event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def _publish_generated_title() -> None:
        if conversation_title_task is None:
            return
        try:
            # Stream cleanup must not cancel background title persistence.
            updated_metadata = await asyncio.shield(conversation_title_task)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug(
                "Conversation title generation failed for '%s': %s",
                thread_id,
                exc,
            )
            return
        generated_title = str((updated_metadata or {}).get("title") or "").strip()
        if generated_title:
            title_event_queue.put_nowait(
                {
                    "type": "thread_title",
                    "thread_id": thread_id,
                    "title": generated_title,
                }
            )

    title_watcher = asyncio.create_task(_publish_generated_title())
    try:
        with track_active_session(thread_id, agent_name, usage_context=usage_context) as session_id:
            chunk_extractors: dict[str, _StreamingChunkExtractor] = {}
            thinking_message_ids: set[str] = set()
            # The values event repeats reasoning that was already streamed as deltas.
            thinking_streamed = False
            async for event in stream_graph(
                graph, input_data, protocol_events=_protocol_events,
                **stream_kwargs,
            ):
                stream_mode, event_data = event
                if stream_mode == "protocol":
                    yield {"type": "protocol_event", "event": event_data}
                    continue
                while not title_event_queue.empty():
                    yield title_event_queue.get_nowait()
                if stream_mode == "custom":
                    if isinstance(event_data, dict) and event_data.get("type") == ACP_LIVE_EVENT:
                        live_event = event_data.get("event") or {}
                        if live_event.get("type") == "thinking" and not emit_thinking:
                            continue
                        if live_event.get("type") == "message":
                            registry.update_step(session_id, SESSION_STEP_RESPONDING)
                        elif live_event.get("type") == "tool_call":
                            registry.add_tool_call(session_id, str(live_event.get("name") or "unknown"))
                        yield live_event
                    elif isinstance(event_data, dict) and event_data.get("type") == "context_usage":
                        event_thread_id = str(event_data.get("thread_id") or "")
                        if not event_thread_id or event_thread_id == thread_id:
                            yield event_data
                        else:
                            logger.debug(
                                "Ignoring context_usage for sub-thread '%s' (main '%s')",
                                event_thread_id,
                                thread_id,
                            )
                    else:
                        logger.debug("Ignoring unsupported custom stream event: %r", event_data)
                    continue
                if stream_mode == "messages":
                    source_id, delta = _extract_stream_chunk(event_data, chunk_extractors)
                    identity = {"message_id": source_id} if _protocol_events and source_id else {}
                    # Reasoning precedes the text it led to, even within one chunk.
                    if emit_thinking and delta.thinking:
                        thinking_streamed = True
                        if source_id:
                            thinking_message_ids.update({source_id, "lc_run--" + source_id})
                        yield {
                            "type": "thinking",
                            "content": delta.thinking,
                            **identity,
                        }
                    if delta.text:
                        registry.update_step(session_id, SESSION_STEP_RESPONDING)
                        yield {
                            "type": "message",
                            "content": delta.text,
                            **identity,
                        }
                    continue

                if stream_mode != "values":
                    continue

                event = event_data
                for plan_review_event in _plan_review_events_from_value_event(event):
                    yield plan_review_event
                for user_input_event in _user_input_request_events_from_value_event(event):
                    yield user_input_event

                messages = event.get("messages", [])
                if _queue_turn is not None:
                    _queue_turn.observe(messages)
                if not messages:
                    continue

                if user_message_id:
                    current_user_index = next(
                        (
                            index
                            for index, message in enumerate(messages)
                            if _message_id(message) == user_message_id
                        ),
                        None,
                    )
                    if current_user_index is not None:
                        current_user_seen = True
                        for message in messages[: current_user_index + 1]:
                            message_id = _message_id(message)
                            if message_id:
                                seen_ids.add(message_id)
                        messages = messages[current_user_index + 1 :]
                    elif not current_user_seen and len(messages) > 1:
                        for message in messages:
                            message_id = _message_id(message)
                            if message_id:
                                seen_ids.add(message_id)
                        continue

                for message in messages:
                    message_id = _message_id(message)
                    if message_id:
                        if message_id in seen_ids:
                            continue
                        seen_ids.add(message_id)

                    if getattr(message, "additional_kwargs", {}).get("is_compact_summary"):
                        continue
                    # Already delivered live as custom events, including its `final`.
                    if getattr(message, "additional_kwargs", {}).get(ACP_LIVE_KWARG):
                        continue
                    if isinstance(message, AIMessage):
                        tool_calls = getattr(message, "tool_calls", None)
                        content = extract_final_text_content(getattr(message, "content", None))
                        thinking = (
                            extract_message_thinking(message)
                            if emit_thinking and not thinking_streamed and message_id not in thinking_message_ids
                            else ""
                        )
                        thinking_streamed = False
                        if thinking:
                            yield {
                                "type": "thinking",
                                "content": thinking,
                                **({"message_id": message_id} if _protocol_events else {}),
                            }
                        if content:
                            registry.update_step(session_id, SESSION_STEP_RESPONDING)
                            yield _final_message_event(message, content, protocol_events=_protocol_events)
                        if tool_calls:
                            for tc in tool_calls:
                                tool_name = tc.get("name") or "unknown"
                                if tool_name in {PLAN_MODE_TOOL_NAME, ASK_USER_TOOL_NAME}:
                                    continue
                                registry.add_tool_call(session_id, tool_name)
                                yield {
                                    "type": "tool_call",
                                    "id": tc.get("id"),
                                    "name": tool_name,
                                    "args": tc.get("args"),
                                }
                    elif isinstance(message, ToolMessage):
                        yield _tool_result_event(message, include_message_id=_protocol_events)

            # Deliver titles already available without delaying stream completion.
            while not title_event_queue.empty():
                yield title_event_queue.get_nowait()
            if notifications:
                await notifications.observe(graph, thread_id, notification_context)
    finally:
        if not title_watcher.done():
            title_watcher.cancel()
        from agent.modules.agent_runtime.async_subagents import active_async_subagent_service
        subagents = active_async_subagent_service()
        if subagents is not None and _execution is None:
            try:
                await subagents.reconcile(thread_id, graph)
            except Exception:
                logger.warning("Async notifications remain pending for thread %s.", thread_id, exc_info=True)


@browser_run_lifecycle
@guard_workspace_run
async def run_agent_edit_stream(
    user_input: str,
    thread_id: str,
    agent_name: str = "default",
    *,
    message_index: int,
    source_checkpoint_id: str,
    workflow: str | None = None,
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    working_dir: str | None = None,
    context_compact_threshold: int | None = None,
    channel_context_trim_threshold: int | None = None,
    allowed_tool_names: list[str] | None = None,
    allowed_skill_names: list[str] | None = None,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: PermissionMode | None = None,
    browser_owner_id: str | None = None,
    usage_context: dict[str, Any] | None = None,
    resume: bool = False,
    emit_thinking: bool = False,
    workspace_command_mode: Literal["dashboard"] | None = None,
    _protocol_events: bool = False,
    _checkpoint_metadata: dict[str, Any] | None = None,
    _queue_turn: "ChatQueueTurn | None" = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Fork a thread from the checkpoint before a user message and stream the result."""
    from agent.modules.agents import get_catalog_service

    edited_text = user_input.strip()
    if not edited_text:
        raise ValueError("Edited message cannot be empty.")

    catalog = get_catalog_service()
    agent_config = catalog.get_agent(agent_name)
    if agent_config is None:
        raise ValueError(f"Agent '{agent_name}' not found in catalog")

    resolved_workflow = workflow or agent_config.graph_type
    if resolved_workflow == ACP_AGENT_GRAPH_TYPE:
        raise ValueError("Messages in ACP agent conversations cannot be edited: the agent's session cannot rewind.")

    thread_id = resolve_thread_id(thread_id)
    await _assert_thread_graph_family(thread_id, resolved_workflow, agent_config)
    approval_supported = resolve_approval_supported(usage_context, thread_id, surfaces_interrupts=True)
    usage_context = (await load_usage_context(thread_id, usage_context)).to_dict()
    graph = get_workflow_graph(resolved_workflow)
    base_config = attach_usage_context(
        make_run_config(thread_id=thread_id),
        build_usage_context(thread_id, usage_context),
    )

    base_config["configurable"]["approval_supported"] = approval_supported
    base_config.setdefault("metadata", {})["k41_run_workflow"] = resolved_workflow

    source_state, original_message = await _find_message_source_state(
        graph,
        config=base_config,
        source_checkpoint_id=source_checkpoint_id,
        message_index=message_index,
    )
    edited_message = _replace_human_message_text(original_message, edited_text)
    config = _run_config_from_checkpoint(
        base_config=base_config,
        checkpoint_config=source_state.parent_config,
    )
    if _checkpoint_metadata:
        config["metadata"] = {**config.get("metadata", {}), **_checkpoint_metadata}

    context = make_run_context(
        workspace=workspace,
        working_dir=working_dir,
        context_compact_threshold=context_compact_threshold,
        channel_context_trim_threshold=channel_context_trim_threshold,
        agent_name=agent_name,
        allowed_tool_names=allowed_tool_names,
        allowed_skill_names=allowed_skill_names,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        permission_mode=permission_mode,
        browser_owner_id=browser_owner_id,
    )
    rendered_command = None
    if workspace_command_mode == "dashboard":
        from agent.modules.workspaces import expand_workspace_command

        rendered_command = await expand_workspace_command(
            edited_text, workspace if workspace is not None else working_dir, thread_id=thread_id,
        )
    text_block = len(edited_message.content) - 1 if isinstance(edited_message.content, list) else 0
    edited_message = remember_workspace_command(edited_message, rendered_command, text_block=text_block)
    if _queue_turn is not None:
        _queue_turn.bind(graph, context, resolved_workflow, workspace, usage_context,
                         workspace_commands=workspace_command_mode == "dashboard")
    notifications, notification_context = await _notification_context(context, resolved_workflow, usage_context, config)
    if notifications:
        await notifications.prepare_new_run(thread_id)

    seen_ids: set[str] = set()
    parent_values = getattr(source_state, "parent_config", None)
    if parent_values:
        try:
            parent_state = await graph.aget_state(config)
            if parent_state and parent_state.values and "messages" in parent_state.values:
                for msg in parent_state.values["messages"]:
                    msg_id = _message_id(msg)
                    if msg_id:
                        seen_ids.add(msg_id)
        except Exception as exc:
            logger.warning("Failed to fetch parent messages for edit: %s", exc)

    stream_kwargs: dict[str, Any] = {
        "config": config,
        "stream_mode": ["messages", "values", "custom"],
    }
    if _graph_accepts_context(graph):
        stream_kwargs["context"] = context

    if approval_supported:
        stream_kwargs["durability"] = "sync"

    registry = get_active_session_registry()
    user_message_id = _message_id(edited_message)
    current_user_seen = False

    with track_active_session(thread_id, agent_name, usage_context=usage_context) as session_id:
        chunk_extractors: dict[str, _StreamingChunkExtractor] = {}
        thinking_message_ids: set[str] = set()
        # The values event repeats reasoning that was already streamed as deltas.
        thinking_streamed = False
        async for event in stream_graph(
            graph, {"messages": [edited_message]}, protocol_events=_protocol_events,
            **stream_kwargs,
        ):
            stream_mode, event_data = event
            if stream_mode == "protocol":
                yield {"type": "protocol_event", "event": event_data}
                continue
            if stream_mode == "custom":
                # Only context_usage custom events are forwarded to the client today.
                if isinstance(event_data, dict) and event_data.get("type") == "context_usage":
                    event_thread_id = str(event_data.get("thread_id") or "")
                    if not event_thread_id or event_thread_id == thread_id:
                        yield event_data
                    else:
                        logger.debug(
                            "Ignoring context_usage for sub-thread '%s' (main '%s')",
                            event_thread_id,
                            thread_id,
                        )
                else:
                    logger.debug("Ignoring unsupported custom stream event: %r", event_data)
                continue
            if stream_mode == "messages":
                source_id, delta = _extract_stream_chunk(event_data, chunk_extractors)
                identity = {"message_id": source_id} if _protocol_events and source_id else {}
                # Reasoning precedes the text it led to, even within one chunk.
                if emit_thinking and delta.thinking:
                    thinking_streamed = True
                    if source_id:
                        thinking_message_ids.update({source_id, "lc_run--" + source_id})
                    yield {
                        "type": "thinking",
                        "content": delta.thinking,
                        **identity,
                    }
                if delta.text:
                    registry.update_step(session_id, SESSION_STEP_RESPONDING)
                    yield {
                        "type": "message",
                        "content": delta.text,
                        **identity,
                    }
                continue

            if stream_mode != "values":
                continue

            event = event_data
            for plan_review_event in _plan_review_events_from_value_event(event):
                yield plan_review_event
            for user_input_event in _user_input_request_events_from_value_event(event):
                yield user_input_event

            messages = event.get("messages", [])
            if _queue_turn is not None:
                _queue_turn.observe(messages)
            if not messages:
                continue

            current_user_index = next(
                (
                    index
                    for index, message in enumerate(messages)
                    if _message_id(message) == user_message_id
                ),
                None,
            )
            if current_user_index is not None:
                current_user_seen = True
                for message in messages[: current_user_index + 1]:
                    message_id = _message_id(message)
                    if message_id:
                        seen_ids.add(message_id)
                messages = messages[current_user_index + 1 :]
            elif not current_user_seen and len(messages) > 1:
                for message in messages:
                    message_id = _message_id(message)
                    if message_id:
                        seen_ids.add(message_id)
                continue

            for message in messages:
                message_id = _message_id(message)
                if message_id:
                    if message_id in seen_ids:
                        continue
                    seen_ids.add(message_id)

                if getattr(message, "additional_kwargs", {}).get("is_compact_summary"):
                    continue
                if isinstance(message, AIMessage):
                    tool_calls = getattr(message, "tool_calls", None)
                    content = extract_final_text_content(getattr(message, "content", None))
                    thinking = (
                        extract_message_thinking(message)
                        if emit_thinking and not thinking_streamed and message_id not in thinking_message_ids
                        else ""
                    )
                    thinking_streamed = False
                    if thinking:
                        yield {
                            "type": "thinking",
                            "content": thinking,
                            **({"message_id": message_id} if _protocol_events else {}),
                        }
                    if content:
                        registry.update_step(session_id, SESSION_STEP_RESPONDING)
                        yield _final_message_event(message, content, protocol_events=_protocol_events)
                    if tool_calls:
                        for tc in tool_calls:
                            tool_name = tc.get("name") or "unknown"
                            if tool_name in {PLAN_MODE_TOOL_NAME, ASK_USER_TOOL_NAME}:
                                continue
                            registry.add_tool_call(session_id, tool_name)
                            yield {
                                "type": "tool_call",
                                "id": tc.get("id"),
                                "name": tool_name,
                                "args": tc.get("args"),
                            }
                elif isinstance(message, ToolMessage):
                    yield _tool_result_event(message, include_message_id=_protocol_events)

        if notifications:
            await notifications.observe(graph, thread_id, notification_context)


async def run_agent_full(
    user_input: str,
    thread_id: str,
    agent_name: str = "default",
    *,
    workflow: str | None = None,
    workspace: WorkspaceRef | dict[str, Any] | str | None = None,
    working_dir: str | None = None,
    context_compact_threshold: int | None = None,
    channel_context_trim_threshold: int | None = None,
    allowed_tool_names: list[str] | None = None,
    allowed_skill_names: list[str] | None = None,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    permission_mode: PermissionMode | None = None,
    acp_config_options: dict[str, str] | None = None,
    browser_owner_id: str | None = None,
    attachments: list[Any] | None = None,
    usage_context: dict[str, Any] | None = None,
    resume: bool = False,
    resume_payload: dict[str, Any] | None = None,
    checkpoint_id: str | None = None,
    _checkpoint_metadata: dict[str, Any] | None = None,
    _event_writer: Any = None,
) -> str:
    """Run a workflow graph and return the final assistant response.

    Loads full config from agent_name, allows selective overrides.

    Note: Session tracking is handled by run_agent() internally,
    so this function does not need its own register/unregister.

    Args:
        user_input: User message
        thread_id: Session thread ID
        agent_name: Agent to use (loads config from catalog)
        workflow: Override agent's graph_type if needed
        workspace: Workspace reference for tools
        context_compact_threshold: Override agent's context_compact_threshold if needed
        channel_context_trim_threshold: Optional channel conversation token budget
        allowed_tool_names: Override agent's tools if needed
        provider: Override agent card provider for this run if needed
        model: Override agent card model for this run if needed
        attachments: Optional files attached to the user message
    """
    if _event_writer is not None:
        from agent.modules.agent_runtime.protocol import run_agent_protocol_stream, application_event
        final = ""
        async for event in run_agent_protocol_stream(
            user_input=user_input,
            thread_id=thread_id,
            agent_name=agent_name,
            workflow=workflow,
            workspace=workspace,
            working_dir=working_dir,
            context_compact_threshold=context_compact_threshold,
            channel_context_trim_threshold=channel_context_trim_threshold,
            allowed_tool_names=allowed_tool_names,
            allowed_skill_names=allowed_skill_names,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            permission_mode=permission_mode,
            acp_config_options=acp_config_options,
            browser_owner_id=browser_owner_id,
            attachments=attachments,
            usage_context=usage_context,
            resume=resume,
            resume_payload=resume_payload,
            checkpoint_id=checkpoint_id,
            _checkpoint_metadata=_checkpoint_metadata,
        ):
            _event_writer(event)
            projected = application_event(event)
            if projected and projected.get("type") == "final":
                final = str(projected.get("content") or "")
        return final
    chunks = []
    async for chunk in run_agent(
        user_input=user_input,
        thread_id=thread_id,
        agent_name=agent_name,
        workflow=workflow,
        workspace=workspace,
        working_dir=working_dir,
        context_compact_threshold=context_compact_threshold,
        channel_context_trim_threshold=channel_context_trim_threshold,
        allowed_tool_names=allowed_tool_names,
        allowed_skill_names=allowed_skill_names,
        provider=provider,
        model=model,
        reasoning_effort=reasoning_effort,
        permission_mode=permission_mode,
        acp_config_options=acp_config_options,
        browser_owner_id=browser_owner_id,
        attachments=attachments,
        usage_context=usage_context,
        resume=resume,
        resume_payload=resume_payload,
        checkpoint_id=checkpoint_id,
    ):
        chunks.append(chunk)
    return chunks[-1] if chunks else ""
