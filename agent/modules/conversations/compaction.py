"""Conversation compaction engine leveraging LangChain trim_messages and LLM summarization."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
    trim_messages,
)
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langchain_core.messages.utils import count_tokens_approximately

from agent.modules.agent_runtime import (
    ThreadMutationConflictError,
    get_active_session_registry,
)
from agent.modules.agents import get_catalog_service
from agent.modules.conversations.prompts import (
    COMPACTION_BUDGET_TEMPLATE, COMPACTION_INPUT_TEMPLATE,
    COMPACTED_CONTEXT_TEMPLATE, COMPACTED_CONTEXT_ACKNOWLEDGEMENT,
)
from agent.modules.providers import DEFAULT_CONTEXT_WINDOW, model_input_budget, model_response_reserve

from agent.modules.conversations.history import (
    _checkpoint_messages,
    get_history_checkpointer,
    get_thread_messages_payload,
)
from agent.modules.conversations.service import (
    _INJECTION_AS_NODE,
    _INJECTION_GRAPH_NAME,
    get_conversation_thread,
)
from agent.modules.providers import get_resolved_chat_model, execute_model_call
from agent.modules.usage import (
    attach_usage_context,
    estimate_compacted_context_breakdown,
    load_usage_context,
    with_usage_tracking,
)
from agent.modules.workflows import (
    DEFAULT_CONTEXT_COMPACT_THRESHOLD,
    get_workflow_graph,
    graph_name_for_thread,
    thread_is_acp,
    make_run_config,
    normalize_messages_for_chat_model,
)
from agent.modules.workflows import project_workspace_command
from agent.shared.config import get_config_service
from agent.shared.infrastructure.db.base import utcnow
from agent.shared.infrastructure.parsing import extract_final_text_content
from agent.shared.thread_ids import resolve_thread_id

logger = logging.getLogger(__name__)

DEFAULT_KEEP_RECENT_MESSAGES = 6
CONVERSATION_COMPACTOR_AGENT_NAME = "conversation-compactor"
COMPACTION_TIMEOUT_SECONDS = 30.0


class CompactionConflictError(RuntimeError):
    """Raised when new messages arrive during compaction."""


class CompactionSummaryError(RuntimeError):
    """Raised when the LLM summarizer fails and compaction must abort."""


class CompactionBudgetError(ValueError):
    """Compaction cannot preserve a valid history within its input budget."""


class SummaryTokenBudget(Protocol):
    """Optional per-turn accounting for automatic compaction."""

    def summary_output_limit(self, estimated_input: int) -> int: ...

    def record_usage(self, response: BaseMessage, estimated_input: int) -> None: ...


def get_default_keep_recent_messages() -> int:
    """Read configured retention count or default to 6."""
    config = get_config_service()
    return max(2, config.get_int("conversations.compact.keep_recent_messages", DEFAULT_KEEP_RECENT_MESSAGES))


def _summary_excerpt(text: str) -> str:
    """Keep normal output intact and retain diagnostics from oversized output."""
    if len(text) <= 12000:
        return text
    diagnostics = []
    remaining = 3000
    for line in text[4000:-4000].splitlines():
        if re.search(r"error|fail|exception|traceback|warning|fatal|exit.code|assert|retained.output", line, re.I):
            excerpt = line[:min(remaining, 1000)]
            diagnostics.append(excerpt)
            remaining -= len(excerpt) + 1
            if remaining <= 0:
                break
    return "\n".join([
        text[:4000], "[Middle output omitted; selected diagnostics follow]",
        *diagnostics, "[End of output]", text[-4000:],
    ])


def _summary_media_reference(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("data:"):
        return "[embedded media]"
    if isinstance(value, dict):
        return {key: _summary_media_reference(item) for key, item in value.items()
                if key in {"url", "file_id", "path", "media_type"}}
    return value


def _summary_content(content: Any) -> str:
    """Render text and recoverable media references without embedding binary data."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content or "")
    parts = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict):
            if part.get("type") in {"text", "input_text"}:
                parts.append(str(part.get("text", "")))
                continue
            if part.get("type") in {"thinking", "reasoning", "reasoning_content", "tool_use"}:
                continue
            references = {}
            for key in ("url", "image_url", "file_id", "file_path", "filename", "name", "mime_type", "mimeType", "source"):
                value = _summary_media_reference(part.get(key))
                if value:
                    references[key] = value
            parts.append(f"[{part.get('type', 'media')}: {json.dumps(references, ensure_ascii=False, default=str)}]")
    return "\n".join(parts)


def _summary_arguments(value: Any) -> Any:
    """Bound large file bodies while retaining argument names and file references."""
    if isinstance(value, str):
        return _summary_excerpt(value)
    if isinstance(value, dict):
        return {key: _summary_arguments(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_summary_arguments(item) for item in value]
    return value


def _format_messages_for_summary(messages: list[BaseMessage]) -> str:
    """Format raw BaseMessages into readable plain-text transcript for the summarizer."""
    lines: list[str] = []
    tool_names: dict[str, str] = {}
    for msg in messages:
        if isinstance(msg, HumanMessage):
            text_str = _summary_content(project_workspace_command(msg).content)
            lines.append(f"User: {text_str.strip()}")
            attachments = msg.additional_kwargs.get("attachments")
            if isinstance(attachments, list):
                references = [{key: _summary_media_reference(item[key]) for key in (
                    "name", "filename", "file_path", "path", "url", "mime_type", "file_id",
                ) if key in item} for item in attachments if isinstance(item, dict)]
                lines.append("User attachments: " + json.dumps(references, ensure_ascii=False, default=str))
        elif isinstance(msg, AIMessage):
            content = extract_final_text_content(getattr(msg, "content", None)) or ""
            tool_calls = getattr(msg, "tool_calls", None)
            tc_str = ""
            if tool_calls and isinstance(tool_calls, list):
                tc_names = [str(tc.get("name", "")) for tc in tool_calls if isinstance(tc, dict)]
                if tc_names:
                    tc_str = f" [Invoked tools: {', '.join(tc_names)}]"
            lines.append(f"Assistant: {content.strip()}{tc_str}")
            for call in tool_calls or []:
                if isinstance(call, dict):
                    tool_names[str(call.get("id", ""))] = str(call.get("name", "tool"))
                    lines.append("Tool call: " + json.dumps(_summary_arguments(call), ensure_ascii=False, default=str))
        elif isinstance(msg, ToolMessage):
            from agent.modules.tools import coding_message_for_model

            artifact = msg.artifact if isinstance(msg.artifact, dict) else {}
            metadata = {key: artifact[key] for key in (
                "status", "error", "warnings", "output_paths", "output_refs", "capture_truncated", "output_truncated",
            ) if key in artifact}
            retention = msg.additional_kwargs.get("output_retention")
            if isinstance(retention, dict):
                metadata["output_retention"] = retention
            rendered = coding_message_for_model(msg)
            name = msg.name or tool_names.get(msg.tool_call_id, "tool")
            content = _summary_excerpt(_summary_content(rendered.content))
            lines.append(f"Tool ({name}): {content.strip()}")
            lines.append(f"Tool result status: {msg.status}; call_id={msg.tool_call_id}")
            if metadata:
                lines.append("Tool result metadata: " + json.dumps(_summary_arguments(metadata), ensure_ascii=False, default=str))
        elif isinstance(msg, SystemMessage):
            lines.append(f"System: {str(getattr(msg, 'content', '')).strip()}")
    return "\n\n".join(lines)


async def _generate_context_summary(
    messages: list[BaseMessage],
    *,
    thread_id: str = "",
    timeout_seconds: float = COMPACTION_TIMEOUT_SECONDS,
    max_summary_tokens: int | None = None,
    token_budget: SummaryTokenBudget | None = None,
) -> str:
    """Generate a summary using the internal conversation compactor agent card."""
    agent_config = get_catalog_service().get_agent(CONVERSATION_COMPACTOR_AGENT_NAME)
    if agent_config is None:
        raise CompactionSummaryError(
            f"Conversation compactor agent '{CONVERSATION_COMPACTOR_AGENT_NAME}' is unavailable."
        )
    formatted_history = _format_messages_for_summary(messages)
    user_message = HumanMessage(content=COMPACTION_INPUT_TEMPLATE.format(history=formatted_history))

    while True:
        system_prompt = agent_config.system_prompt
        if max_summary_tokens is not None:
            system_prompt += COMPACTION_BUDGET_TEMPLATE.format(tokens=max_summary_tokens)
        prompt_messages = [SystemMessage(content=system_prompt), user_message]
        if token_budget is None:
            break
        estimated_input = await asyncio.to_thread(count_tokens_approximately, prompt_messages)
        remaining = token_budget.summary_output_limit(estimated_input)
        if max_summary_tokens is not None and max_summary_tokens <= remaining:
            break
        # Recount the prompt after adding or changing the budget instruction.
        max_summary_tokens = remaining

    resolved = get_resolved_chat_model(
        provider_name=agent_config.provider,
        model=agent_config.model or None,
    )
    config = attach_usage_context(
        {"configurable": {"thread_id": thread_id}, "tags": ["context_compaction"], "metadata": {"context_compaction": True}},
        await load_usage_context(thread_id),
    )

    async def attempt(candidate):
        summary_kwargs = {}
        if max_summary_tokens is not None:
            limit_key = "max_output_tokens" if getattr(candidate, "provider_type", None) == "google" else "max_tokens"
            summary_kwargs[limit_key] = max_summary_tokens
        return await candidate.model.ainvoke(
            prompt_messages,
            config=with_usage_tracking(
                config,
                agent_name=CONVERSATION_COMPACTOR_AGENT_NAME,
                provider_name=candidate.provider_name,
                model_name=candidate.model_name,
                call_kind="compaction",
                internal=True,
            ),
            **summary_kwargs,
        )

    try:
        response = await asyncio.wait_for(
            execute_model_call(resolved, attempt),
            timeout=timeout_seconds,
        )
    except Exception as exc:
        raise CompactionSummaryError(
            f"Failed to generate conversation summary for thread '{thread_id}': {exc}"
        ) from exc
    if token_budget is not None:
        # Charge even empty or oversized summaries before another attempt.
        token_budget.record_usage(response, estimated_input)
    summary_text = extract_final_text_content(getattr(response, "content", response)) or ""
    if not summary_text.strip():
        raise CompactionSummaryError(
            f"Conversation summarizer returned an empty summary for thread '{thread_id}'."
        )
    return summary_text.strip()


def _build_summary_message_pair(summary_text: str) -> tuple[HumanMessage, AIMessage]:
    """Create a Human/AI message pair representing the compacted context."""
    summary_id = f"compact-{uuid.uuid4().hex[:12]}"
    ack_id = f"compact-ack-{uuid.uuid4().hex[:12]}"
    human_msg = HumanMessage(
        content=COMPACTED_CONTEXT_TEMPLATE.format(summary=summary_text),
        id=summary_id,
        additional_kwargs={"is_compact_summary": True},
    )
    ai_msg = AIMessage(
        content=COMPACTED_CONTEXT_ACKNOWLEDGEMENT,
        id=ack_id,
        additional_kwargs={"is_compact_summary": True},
    )
    return human_msg, ai_msg


def is_valid_message_sequence(msgs: list[BaseMessage]) -> bool:
    """Verify that a message sequence is safe for LLM consumption.

    A sequence is valid if:
    1. It is non-empty.
    2. It does not start with an orphan ToolMessage.
    3. Every ToolMessage corresponds to a tool_call_id defined in an earlier AIMessage within this sequence.
    4. All calls receive exactly one result before the next non-tool message.
    """
    if not msgs:
        return False
    if isinstance(msgs[0], ToolMessage):
        return False

    active_tool_call_ids: set[str] = set()
    for m in msgs:
        if isinstance(m, AIMessage):
            if active_tool_call_ids:
                return False
            tool_calls = getattr(m, "tool_calls", None) or []
            for tc in tool_calls:
                call_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
                if not isinstance(call_id, str) or not call_id.strip() or call_id in active_tool_call_ids:
                    return False
                active_tool_call_ids.add(call_id)
        elif isinstance(m, ToolMessage):
            t_id = getattr(m, "tool_call_id", None)
            if not t_id or t_id not in active_tool_call_ids:
                return False
            active_tool_call_ids.remove(t_id)
        elif active_tool_call_ids:
            return False
    return not active_tool_call_ids


def resolve_compaction_cutoff(messages: list[BaseMessage], target_keep: int = DEFAULT_KEEP_RECENT_MESSAGES) -> int:
    """Find the best split index 0 < cutoff < len(messages) ensuring a valid retained sequence.

    Prefers cutting at a HumanMessage turn boundary to preserve full natural turns.
    If no HumanMessage boundary is viable, cuts at the safest AIMessage boundary closest
    to the retention target.
    """
    total = len(messages)
    if total < 3:
        raise ValueError(
            f"Conversation has {total} message(s), which is already concise."
        )

    # 1. Find all safe cutoff indices where the trailing sub-sequence is structurally valid
    safe_indices = [
        i for i in range(1, total)
        if is_valid_message_sequence(messages[i:])
    ]
    if not safe_indices:
        raise ValueError(
            "Unable to compact conversation further while preserving valid message structure."
        )

    # 2. Prefer HumanMessage boundaries
    human_safe = [i for i in safe_indices if isinstance(messages[i], HumanMessage)]
    if human_safe:
        within_target = [i for i in human_safe if total - i <= target_keep]
        if within_target:
            return min(within_target)
        return max(human_safe)

    # 3. If no HumanMessage boundary exists (e.g. 1 user prompt followed by many agent steps),
    # pick the safe boundary closest to the target retention count
    target_i = max(1, total - target_keep)
    return min(safe_indices, key=lambda i: abs(i - target_i))


async def has_pending_interrupt(thread_id: str) -> bool:
    """Check whether a thread is paused on a LangGraph interrupt.

    Uses ``graph.aget_state`` and inspects ``tasks[].interrupts`` plus the
    ``next`` tuple. Returns False on any lookup failure so compaction does
    not get blocked by observability errors; callers should treat True as
    authoritative and False as best-effort.
    """
    thread_id = resolve_thread_id(thread_id)
    try:
        graph = get_workflow_graph(await graph_name_for_thread(thread_id))
        config = make_run_config(thread_id=thread_id)
        state = await graph.aget_state(config)
    except Exception as exc:
        logger.debug("Failed to check pending interrupt for thread %s: %s", thread_id, exc)
        return False
    try:
        tasks = getattr(state, "tasks", None) or ()
        for task in tasks:
            interrupts = getattr(task, "interrupts", None) or ()
            if interrupts:
                return True
        next_nodes = getattr(state, "next", None) or ()
        if next_nodes:
            return True
    except Exception as exc:
        logger.debug("Failed to parse interrupt state for thread %s: %s", thread_id, exc)
        return False
    return False


@dataclass(frozen=True)
class CompactedHistory:
    messages: list[BaseMessage]
    summary: str
    compacted_count: int
    kept_count: int


async def compact_message_history(
    messages: list[BaseMessage],
    *,
    thread_id: str = "",
    keep_recent_messages: int | None = None,
    max_retained_tokens: int | None = None,
    active_skills: dict | None = None,
    retain_from_id: str | None = None,
    token_budget: SummaryTokenBudget | None = None,
) -> CompactedHistory:
    """Summarize a supplied history without reading or writing graph checkpoints."""
    from agent.modules.skills import bind_skill_context, model_skill_history, skill_events

    active_skills = bind_skill_context(skill_events(messages) if active_skills is None else active_skills, messages)
    messages = model_skill_history(messages, active_skills)
    if len(messages) <= 2:
        raise ValueError("Conversation has too few messages to compact.")
    target_keep = keep_recent_messages if keep_recent_messages is not None else get_default_keep_recent_messages()
    effective_keep = min(target_keep, max(1, len(messages) - 2))

    cutoff_index: int | None = None

    # Try LangChain trim_messages first if a human boundary exists within retention target
    try:
        trimmed = trim_messages(
            messages,
            strategy="last",
            max_tokens=effective_keep,
            token_counter=len,
            start_on="human",
            include_system=False,
            allow_partial=False,
        )
        if trimmed and 0 < len(trimmed) < len(messages) and is_valid_message_sequence(trimmed):
            first_id = getattr(trimmed[0], "id", None)
            if first_id:
                matched_idx = next(
                    (i for i, m in enumerate(messages) if getattr(m, "id", None) == first_id),
                    None,
                )
                if matched_idx is not None and 0 < matched_idx < len(messages):
                    cutoff_index = matched_idx
    except Exception:
        cutoff_index = None

    # Fall back to robust turn & tool-chain resolution
    if cutoff_index is None:
        cutoff_index = resolve_compaction_cutoff(messages, target_keep=effective_keep)

    latest_cutoff = len(messages) - 1
    if retain_from_id:
        latest_cutoff = next((index for index, message in enumerate(messages) if message.id == retain_from_id), latest_cutoff)
    if cutoff_index > latest_cutoff:
        cutoff_index = next((index for index in range(latest_cutoff, 0, -1) if is_valid_message_sequence(messages[index:])), None)
        if cutoff_index is None:
            raise CompactionBudgetError("The queued messages must fit together in the model context.")

    def count(items: list[BaseMessage]) -> int:
        return count_tokens_approximately(normalize_messages_for_chat_model(items))

    def inject(summary: str, index: int) -> list[BaseMessage]:
        human, ai = _build_summary_message_pair(summary)
        recent = messages[index:]
        prefix = [human] if isinstance(recent[0], AIMessage) else [human, ai]
        return model_skill_history([*prefix, *recent], active_skills, insertion_index=len(prefix))

    budget = min(max_retained_tokens, count(messages) - 1) if max_retained_tokens is not None else None
    safe_indices = [cutoff_index]
    if budget is not None:
        if budget <= 0:
            raise CompactionBudgetError("No input budget remains for conversation history.")
        safe_indices.extend(index for index in range(cutoff_index + 1, latest_cutoff + 1) if is_valid_message_sequence(messages[index:]))
        summary_reserve = min(1024, max(1, budget // 3))
        cutoff_index = next(
            (index for index in safe_indices if count(inject("", index)) + summary_reserve <= budget),
            min(safe_indices, key=lambda index: count(inject("", index))),
        )

    # Retry bounded regeneration rather than slicing a summary or a tool group.
    for attempt in range(3):
        summary_limit = None
        if budget is not None:
            summary_limit = min(2048, budget - count(inject("", cutoff_index))) // (2 ** attempt)
            if summary_limit <= 0:
                raise CompactionBudgetError("The latest message or complete tool group cannot fit alongside a conversation summary.")
        # Instructions are restored verbatim, never regenerated by the summarizer.
        from agent.modules.skills import is_skill_instruction
        summary_messages = [message.model_copy(update={"content": "[Active skill instructions retained separately]."})
                            if is_skill_instruction(message) else message for message in messages[:cutoff_index]]
        summary_text = await _generate_context_summary(
            summary_messages,
            thread_id=thread_id,
            **({"token_budget": token_budget} if token_budget is not None else {}),
            **({"max_summary_tokens": summary_limit} if summary_limit is not None else {}),
        )
        injected_messages = inject(summary_text, cutoff_index)
        if budget is None or count(injected_messages) <= budget:
            return CompactedHistory(injected_messages, summary_text, cutoff_index, len(messages) - cutoff_index)
        # Include any newly removed messages in the next summary, preserving
        # their information instead of dropping them from the retained window.
        cutoff_index = next(
            (index for index in safe_indices if index > cutoff_index and count(inject(summary_text, index)) <= budget),
            cutoff_index,
        )
    raise CompactionBudgetError("Conversation summary could not fit within the input budget after three attempts.")


async def compact_conversation_thread(
    thread_id: str,
    *,
    keep_recent_messages: int | None = None,
    provider_name: str | None = None,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Compact older messages of a thread into a summary, preserving the latest turns.

    Uses LangChain's trim_messages and robust turn-boundary resolution to safely resolve
    recent messages without cutting in the middle of tool-call/result chains, then replaces
    earlier messages in the LangGraph checkpoint state.
    """
    thread_id = resolve_thread_id(thread_id)
    if await thread_is_acp(thread_id):
        raise ValueError("ACP agents manage their own context, so this conversation cannot be compacted here.")
    if not thread_id:
        raise ValueError("thread_id is required.")

    try:
        with get_active_session_registry().reserve_thread_mutation(thread_id, require_idle=True):
            return await _compact_conversation_thread_locked(
                thread_id,
                keep_recent_messages=keep_recent_messages,
                provider_name=provider_name,
                model_name=model_name,
            )
    except ThreadMutationConflictError as exc:
        raise CompactionConflictError(str(exc)) from exc


async def _compact_conversation_thread_locked(
    thread_id: str,
    *,
    keep_recent_messages: int | None = None,
    provider_name: str | None = None,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Compact while the thread is reserved against runs and checkpoint mutations."""
    thread_id = resolve_thread_id(thread_id)
    target_keep = (
        keep_recent_messages
        if keep_recent_messages is not None and keep_recent_messages >= 2
        else get_default_keep_recent_messages()
    )

    checkpointer = get_history_checkpointer()
    config = make_run_config(thread_id=thread_id)
    checkpoint_tuple = await checkpointer.aget_tuple(config)
    if checkpoint_tuple is None:
        raise LookupError(f"No checkpoint found for thread '{thread_id}'.")

    original_checkpoint = copy.deepcopy(checkpoint_tuple.checkpoint)
    pending_writes = getattr(checkpoint_tuple, "pending_writes", None)
    original_pending_writes = copy.deepcopy(pending_writes) if isinstance(pending_writes, (list, tuple)) else None

    messages = _checkpoint_messages(checkpoint_tuple)
    if len(messages) <= 2:
        raise ValueError(
            f"Conversation has {len(messages)} message(s), which is already concise "
            f"(retention threshold is {target_keep})."
        )

    if await has_pending_interrupt(thread_id):
        raise CompactionConflictError(
            "Cannot compact while conversation is awaiting user input. "
            "Please answer or dismiss the pending request first."
        )

    threshold = DEFAULT_CONTEXT_COMPACT_THRESHOLD
    thread_meta = None
    try:
        thread_meta = await get_conversation_thread(thread_id)
        if thread_meta:
            provider_name = provider_name or thread_meta.get("provider")
            model_name = model_name or thread_meta.get("model")
            card = get_catalog_service().get_agent(thread_meta.get("agent_name") or "default")
            if card:
                threshold = card.context_compact_threshold
    except Exception:
        logger.debug("Could not read thread settings for %s; using default compaction threshold.", thread_id)

    previous_breakdown = estimate_compacted_context_breakdown(messages)
    context_prompt_breakdown = None
    try:
        from agent.modules.usage import get_usage_service

        previous_usage = await get_usage_service().get_thread_usage(thread_id)
        previous_breakdown = previous_usage.get("context_breakdown") or previous_breakdown
        context_prompt_breakdown = previous_usage.get("context_prompt_breakdown")
    except Exception as exc:
        logger.debug("Could not load prompt estimates for thread %s: %s", thread_id, exc)

    from agent.modules.skills import bind_skill_context, model_skill_history, skill_events
    checkpoint_state = original_checkpoint.get("channel_values", {})
    active_skills = bind_skill_context(checkpoint_state.get("active_skills", skill_events(messages)), messages)
    if context_prompt_breakdown is None:
        if active_skills:
            from agent.modules.workflows import estimate_thread_prompt_breakdown
            context_prompt_breakdown = await estimate_thread_prompt_breakdown(thread_id,
                agent_name=(thread_meta or {}).get("agent_name") or "default", state=checkpoint_state)
        else:
            context_prompt_breakdown = {key: previous_breakdown.get(key, 0) for key in (
                "system_prompt", "system_tools", "skills", "subagents",
            )}
    messages = model_skill_history(messages, active_skills)

    resolved = get_resolved_chat_model(provider_name=provider_name or None, model=model_name or None)
    provider_name, model_name = resolved.provider_name, resolved.model_name
    prompt_tokens = sum(max(0, context_prompt_breakdown.get(key, 0)) for key in (
        "system_prompt", "system_tools", "skills", "subagents",
    ))
    budget = model_input_budget(resolved, threshold)
    if prompt_tokens >= budget:
        raise CompactionBudgetError("System prompt and tool schemas leave no input budget for compaction.")

    compacted = await compact_message_history(
        messages,
        thread_id=thread_id,
        keep_recent_messages=target_keep,
        max_retained_tokens=budget - prompt_tokens,
        active_skills=active_skills,
    )
    injected_messages = compacted.messages

    retained_tokens = count_tokens_approximately(normalize_messages_for_chat_model(injected_messages))
    before_tokens = count_tokens_approximately(normalize_messages_for_chat_model(messages))
    if retained_tokens >= before_tokens or retained_tokens + prompt_tokens > budget:
        raise CompactionBudgetError("Compaction must reduce context and fit within the model input budget.")

    # Re-read checkpoint after the (slow) LLM summarize call. If new messages
    # arrived meanwhile, abort instead of wiping them with REMOVE_ALL.
    if await has_pending_interrupt(thread_id):
        raise CompactionConflictError(
            "Cannot compact while conversation is awaiting user input. "
            "Please answer or dismiss the pending request first."
        )

    fresh_tuple = await checkpointer.aget_tuple(config)
    pending_writes = getattr(fresh_tuple, "pending_writes", None)
    fresh_pending_writes = pending_writes if isinstance(pending_writes, (list, tuple)) else None
    if (
        fresh_tuple is None
        or fresh_tuple.checkpoint != original_checkpoint
        or fresh_pending_writes != original_pending_writes
    ):
        raise CompactionConflictError("Conversation changed during compaction. Please try again.")

    write_config = copy.deepcopy(config)
    saved_config = getattr(fresh_tuple, "config", None)
    if isinstance(saved_config, dict):
        for key in ("thread_id", "checkpoint_ns", "checkpoint_id"):
            if key in saved_config.get("configurable", {}):
                write_config["configurable"][key] = saved_config["configurable"][key]
    write_config["configurable"].setdefault("checkpoint_ns", "")
    checkpoint_id = original_checkpoint.get("id")
    if isinstance(checkpoint_id, str) and checkpoint_id:
        write_config["configurable"]["checkpoint_id"] = checkpoint_id

    graph = get_workflow_graph(_INJECTION_GRAPH_NAME)
    updated_config = await graph.aupdate_state(
        write_config,
        {
            "messages": [
                RemoveMessage(id=REMOVE_ALL_MESSAGES),
                *injected_messages,
            ],
            **({"active_skills": active_skills} if active_skills or checkpoint_state.get("active_skills") else {}),
        },
        as_node=_INJECTION_AS_NODE,
    )

    updated_messages, active_checkpoint_id = await get_thread_messages_payload(
        thread_id,
        checkpoint_id=(updated_config.get("configurable", {}).get("checkpoint_id") if isinstance(updated_config, dict) else None),
        include_branch_metadata=True,
    )

    context_breakdown = estimate_compacted_context_breakdown(injected_messages,
        context_prompt_breakdown=context_prompt_breakdown)
    context_tokens = sum(context_breakdown.values())
    context_updated_at = utcnow()
    context_window = getattr(resolved, "context_window", DEFAULT_CONTEXT_WINDOW)
    reserved_tokens = model_response_reserve(resolved)

    try:
        from agent.modules.usage import UsageEventInput, get_usage_service

        identity = await load_usage_context(thread_id)
        usage_event = UsageEventInput(
            thread_id=thread_id,
            root_thread_id=thread_id,
            platform=identity.platform,
            user_id=identity.user_id,
            channel_id=identity.channel_id,
            agent_name=CONVERSATION_COMPACTOR_AGENT_NAME,
            provider_name=provider_name or "",
            model_name=model_name or "",
            call_kind="compaction",
            internal=True,
            has_usage_metadata=False,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            usage_metadata={
                "retained_tokens": retained_tokens,
                "context_breakdown": context_breakdown,
                "context_prompt_breakdown": context_prompt_breakdown,
                "context_window": context_window,
                "reserved_tokens": reserved_tokens,
            },
            created_at=context_updated_at,
        )
        await get_usage_service().record_event(usage_event)
    except Exception as exc:
        logger.debug("Failed to record compaction usage event for thread %s: %s", thread_id, exc)

    return {
        "status": "compacted",
        "thread_id": thread_id,
        "active_checkpoint_id": active_checkpoint_id,
        "messages": updated_messages,
        "compacted_count": compacted.compacted_count,
        "kept_count": compacted.kept_count,
        "summary": compacted.summary,
        "retained_tokens": retained_tokens,
        "current_context_tokens": context_tokens,
        "context_breakdown": context_breakdown,
        "context_estimated": True,
        "context_updated_at": context_updated_at.isoformat(),
        "context_window": context_window,
        "reserved_tokens": reserved_tokens,
    }


__all__ = [
    "DEFAULT_KEEP_RECENT_MESSAGES",
    "CompactionConflictError",
    "CompactionBudgetError",
    "CompactionSummaryError",
    "compact_conversation_thread",
    "get_default_keep_recent_messages",
    "has_pending_interrupt",
    "is_valid_message_sequence",
    "resolve_compaction_cutoff",
]
