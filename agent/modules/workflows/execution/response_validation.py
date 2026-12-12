"""Validate complete model batches before checkpointing or executing any call."""

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from agent.modules.tools import ToolError, execution


def tool_call_error(message: BaseMessage | None) -> str | None:
    metadata = getattr(message, "response_metadata", None) or {}
    reasons = {str(metadata.get(key, "")).lower()
               for key in ("normalized_finish_reason", "finish_reason", "stop_reason")}
    # Gemini may report the parsing failure without returning a call object.
    if getattr(message, "invalid_tool_calls", None) or "malformed_function_call" in reasons:
        return "The model returned a malformed tool call. Arguments must be valid JSON objects."
    calls = getattr(message, "tool_calls", None)
    if calls:
        # Stream parsers can close unfinished JSON and produce apparently valid calls.
        if reasons.intersection({
            "length", "max_tokens", "max_output_tokens", "incomplete", "content_filter",
            "context_exceeded", "model_context_window_exceeded",
        }):
            return "The model response was cut short. Tool arguments may be incomplete."
        try:
            execution.validate_tool_call_ids(calls)
        except ToolError as exc:
            return str(exc)
    return None


def complete_tool_history(messages: list[BaseMessage]) -> list[BaseMessage]:
    """Repair abandoned calls and invalid legacy batches before entering the model."""
    pending = {}
    result = []
    invalid_batch = False

    def close_pending():
        for call_id, name in pending.items():
            result.append(ToolMessage(
                name=name, tool_call_id=call_id, status="error",
                content="No result was saved for this interrupted call. Its outcome is unknown. "
                        "Check the current state before retrying any changes.",
            ))
        pending.clear()

    for message in messages:
        if isinstance(message, ToolMessage):
            if invalid_batch:
                continue
            pending.pop(message.tool_call_id, None)
        else:
            close_pending()
            invalid_batch = False
            if isinstance(message, AIMessage):
                if error := tool_call_error(message):
                    invalid_batch = True
                    message = AIMessage(
                        id=message.id,
                        content=f"Invalid tool batch in conversation history: {error} "
                                "Check the current state before retrying any changes.",
                    )
                else:
                    pending.update((call["id"], call["name"]) for call in message.tool_calls)
        result.append(message)
    close_pending()
    return messages if result == messages else result
