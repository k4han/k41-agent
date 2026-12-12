"""Prepare a tool batch before any checkpointed execution starts."""

from types import SimpleNamespace

from langchain_core.messages import ToolMessage

from agent.modules.tools import (
    ASK_USER_TOOL_NAME,
    ToolError,
    ToolErrorCode,
    browser_batch_error,
    execution,
    retain_tool_messages,
)
from agent.modules.workflows.execution.tool_resume import ToolResume


def execution_batches(planned, limit):
    """Group explicitly independent reads; other calls form ordering barriers."""
    batch = []
    for call, tool in planned:
        if (getattr(tool, "metadata", None) or {}).get("parallel_safe") is not True:
            if batch:
                yield batch
                batch = []
            yield [call]
        else:
            batch.append(call)
            if len(batch) == limit:
                yield batch
                batch = []
    if batch:
        yield batch


def _parallel_named_tool_error(tool_calls, tool_name: str, message: str) -> dict | None:
    matching_calls = [
        call
        for call in tool_calls
        if isinstance(call, dict) and call.get("name") == tool_name
    ]
    if len(matching_calls) <= 1:
        return None

    return {
        "messages": [
            ToolMessage(
                content=message,
                name=call.get("name"),
                tool_call_id=str(call.get("id", "")),
                status="error",
            )
            for call in tool_calls
        ]
    }


def _parallel_control_tool_error(calls) -> dict | None:
    return _parallel_named_tool_error(
        calls,
        "write_todos",
        (
            "Error: The write_todos tool should not be called multiple "
            "times in parallel. Call it once per model turn with the "
            "complete updated todo list."
        ),
    ) or _parallel_named_tool_error(
        calls,
        ASK_USER_TOOL_NAME,
        (
            "Error: The ask_user tool should not be called multiple times "
            "in parallel. Ask all pending user questions in one ask_user call."
        ),
    )


async def prepare_batch(batch: ToolResume, run_tools, state, config, context):
    """Return a preflight failure or the ordered calls cleared for execution."""
    runtime = SimpleNamespace(context=context, state=state, config=config)
    try:
        batch.calls, dispatched = execution.resolve_dispatched_calls(
            batch.calls, run_tools, restored_ids=batch.targets.keys(),
        )
        batch.targets.update(dispatched)
        if error := _parallel_control_tool_error(batch.calls):
            return [], error
        if error := browser_batch_error(batch.calls):
            return [], {"messages": [ToolMessage(
                content=error, tool_call_id=call["id"], name=call["name"], status="error",
            ) for call in batch.calls]}
        planned = execution.select_tool_calls(run_tools.direct, batch.calls, batch.targets)
        failure = await execution.prepare_tool_calls(planned, runtime, describe=run_tools.descriptor)
    except (ToolError, ValueError, OSError, KeyError, TypeError) as exc:
        if batch.pending_controls and isinstance(exc, ToolError) and exc.code is ToolErrorCode.PERMISSION_DENIED:
            batch.cancel_reason = f"This tool call was cancelled after tool access changed: {exc}"
            batch.targets = batch.pending_controls
            return [], None
        code = exc.code.value if isinstance(exc, ToolError) else "invalid_input"
        return [], {"messages": [ToolMessage(
            content=f"[error] {code}: Batch stopped before execution: {exc}",
            artifact={"error": {"code": code, "message": str(exc)}, "batch_stopped_before_execution": True},
            name=call["name"], tool_call_id=call["id"], status="error",
        ) for call in batch.calls]}
    if failure is not None:
        return [], await retain_tool_messages({"messages": [ToolMessage(
            content=failure.content, artifact=failure.model_dump(exclude={"content"}),
            name=call["name"], tool_call_id=call["id"], status="error",
        ) for call in batch.calls]}, runtime)
    return planned, None
