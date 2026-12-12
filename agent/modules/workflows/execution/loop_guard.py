"""Per-turn limits shared by the model and tool nodes, including checkpoint resumes."""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from time import monotonic

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately

from agent.shared.config.service import get_config_service

TIME_LIMIT = "The agent reached its time limit."
TOKEN_LIMIT = "The agent reached its model token budget."
TOOL_LIMIT = "The agent reached its tool call limit."
REPEATED_FAILURE = "The same tool calls failed repeatedly."


class TokenLimitExceeded(RuntimeError):
    """A model request cannot fit in the remaining turn budget."""


class ToolDeadline:
    """Carry active time across task replays without counting the wait for a reply."""

    def __init__(self, progress: dict):
        self.clock = asyncio.get_running_loop().time
        self.started = self.clock()
        self.previous = progress.get("elapsed", 0)
        self.limit = progress["timeout"]
        self.executed: set[str] = set()

    @property
    def deadline(self) -> float:
        return self.started + self.limit - self.previous

    @property
    def elapsed(self) -> float:
        return self.previous + (self.clock() - self.started)

    def checkpoint(self, call_id: str, result) -> dict:
        self.executed.add(call_id)
        return {"tool_elapsed": self.elapsed, "result": result}

    def restore(self, call_id: str, value):
        # Older checkpoints contain the tool result directly.
        if not isinstance(value, dict) or "tool_elapsed" not in value:
            return value
        # Each task stores cumulative time. Parallel siblings overlap, and a
        # replay may regroup them after a handoff, so never add their durations.
        if call_id not in self.executed:
            self.previous = max(self.previous, value["tool_elapsed"])
        return value["result"]


def _failed_batch(messages) -> str:
    """Fingerprint a fully failed batch independently of provider-generated IDs."""
    results = {}
    for message in reversed(messages):
        if isinstance(message, ToolMessage):
            if message.status != "error" and not (
                isinstance(message.content, str) and message.content.startswith("[error]")
            ):
                return ""
            results[message.tool_call_id] = message.content
        elif isinstance(message, AIMessage) and message.tool_calls:
            if any(call.get("id") not in results for call in message.tool_calls):
                return ""
            batch = [(call["name"], call["args"], results[call["id"]]) for call in message.tool_calls]
            return hashlib.sha256(json.dumps(batch, sort_keys=True, default=str).encode()).hexdigest()
        else:
            break
    return ""


@dataclass
class LoopGuard:
    progress: dict
    max_calls: int
    max_tokens: int
    max_failures: int
    started: float

    @classmethod
    def start(cls, state):
        config = get_config_service()
        messages = state["messages"]
        # A new user turn supersedes any unfinished checkpoint. The tool result
        # at the end of a resumed batch continues the previous turn instead.
        continuing = messages and isinstance(messages[-1], ToolMessage)
        progress = dict(state.get("loop_progress", {})) if continuing else {}
        progress["timeout"] = max(0, config.get_int("workflow.timeout_seconds", 0))
        max_failures = max(0, config.get_int("workflow.max_repeated_failures", 3))
        failure = _failed_batch(messages) if continuing and max_failures else ""
        repeated = progress.get("repeated", 0) if failure == progress.get("failure") else 0
        progress.update(failure=failure, repeated=repeated + 1 if failure else 0)
        return cls(progress, max(0, config.get_int("workflow.max_tool_calls", 0)),
                   max(0, config.get_int("workflow.max_tokens", 0)), max_failures, monotonic())

    def remaining_time(self) -> float | None:
        if not self.progress["timeout"]:
            return None
        return self.progress["timeout"] - self.progress.get("elapsed", 0) - (monotonic() - self.started)

    def summary_reason(self) -> str:
        if self.max_failures and self.progress["repeated"] >= self.max_failures:
            return REPEATED_FAILURE
        if self.max_calls and self.progress.get("calls", 0) >= self.max_calls:
            return TOOL_LIMIT
        return ""

    def tokens_exhausted(self, estimated_input=0) -> bool:
        return bool(self.max_tokens and self.progress.get("tokens", 0) + estimated_input >= self.max_tokens)

    def summary_output_limit(self, estimated_input: int) -> int:
        remaining = self.max_tokens - self.progress.get("tokens", 0) - estimated_input
        if remaining <= 0:
            raise TokenLimitExceeded(TOKEN_LIMIT)
        return remaining

    def record_usage(self, response, estimated_input: int) -> None:
        if not self.max_tokens:
            return
        usage = getattr(response, "usage_metadata", None) or {}
        used = usage.get("total_tokens") or (
            (usage.get("input_tokens") or estimated_input)
            + (usage.get("output_tokens") or count_tokens_approximately([response]))
        )
        self.progress["tokens"] = self.progress.get("tokens", 0) + used

    def finish(self, response, summary_reason: str):
        """Reject the whole batch if it cannot fit. Never run a partial plan."""
        calls = getattr(response, "tool_calls", None)
        if not calls:
            return response, {}
        count = self.progress.get("calls", 0) + len(calls)
        reason = summary_reason
        if self.tokens_exhausted():
            reason = TOKEN_LIMIT
        elif self.max_calls and count > self.max_calls:
            reason = TOOL_LIMIT
        if reason:
            return AIMessage(content=f"{reason} The requested tool batch was not run."), {}
        self.progress.update(calls=count, elapsed=self.progress.get("elapsed", 0) + (monotonic() - self.started))
        return response, self.progress
