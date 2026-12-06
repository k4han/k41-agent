"""In-memory manager for executing agent chat streams in background tasks.

This allows chat stream runs to survive client disconnections (F5 or tab close),
while buffering generated stream events for client reconnection.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import tempfile
from bisect import bisect_right
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import aclosing, asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncGenerator
from uuid import uuid4

from langgraph.errors import GraphDrained, GraphRecursionError

from agent.modules.agent_runtime.chat_message_queue import (
    ChatMessageQueue,
    ChatQueueConflict,
    ChatQueueTurn,
    QueuedChatMessage,
)
from agent.modules.agent_runtime.protocol import application_event, protocol_event, run_agent_protocol_stream
from agent.shared.infrastructure.errors import (
    classify_agent_error,
    friendly_agent_error_message,
    find_exception as _find_exception,
)
from agent.shared.thread_ids import resolve_thread_id

if TYPE_CHECKING:
    from agent.modules.tools import PermissionMode

logger = logging.getLogger(__name__)

# Bound recent event memory; archive older events to disk in batches.
MAX_BUFFER_BYTES = 1_048_576

# Grace period (in seconds) after stream completes before removing the session.
# This gives reconnecting clients time to subscribe and consume buffered events.
SESSION_GRACE_PERIOD_SECONDS = 30

# Allow cleanup to finish before retrying cancellation, then bound the retry too.
CANCELLATION_GRACE_PERIOD_SECONDS = 5


def _snapshot_json(value: Any) -> Any:
    """Copy JSON containers without serializing immutable scalar values."""
    if isinstance(value, dict):
        return {key: _snapshot_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_snapshot_json(item) for item in value]
    return value


def _snapshot_json_with_size(value: Any) -> tuple[Any, int]:
    """Snapshot JSON and estimate memory without measuring every Python object.

    Container overhead and four bytes per character deliberately overestimate
    typical JSON payloads, including non-ASCII text. Snapshots still isolate
    replay from producer and subscriber mutations.
    """
    if isinstance(value, dict):
        result = {}
        size = 256 + 64 * len(value)
        for key, item in value.items():
            child, child_size = _snapshot_json_with_size(item)
            result[key] = child
            size += (80 + 4 * len(key) if isinstance(key, str) else 32) + child_size
        return result, size
    if isinstance(value, (list, tuple)):
        result = []
        size = 64 + 16 * len(value)
        for item in value:
            child, child_size = _snapshot_json_with_size(item)
            result.append(child)
            size += child_size
        return result, size
    return value, 80 + 4 * len(value) if isinstance(value, str) else 32


class _ReplayLog:
    """Keep live events in memory and archive only older batches."""

    def __init__(self) -> None:
        self._events: list[dict[str, Any]] = []
        self._memory_bytes = 0
        self._first_seq = 1
        self._file = None
        self._file_size = 0
        # Each entry records the first sequence, byte offset, and batch length.
        self._batches: list[tuple[int, int, int]] = []
        self.closed = False

    def append(self, event: dict[str, Any]) -> None:
        snapshot, size = _snapshot_json_with_size(event)
        if self._events and self._memory_bytes + size > MAX_BUFFER_BYTES:
            self._spill()
        self._events.append(snapshot)
        self._memory_bytes += size
        if self._memory_bytes > MAX_BUFFER_BYTES:
            self._spill()

    def _spill(self) -> None:
        payload = json.dumps(self._events, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if self._file is None:
            self._file = tempfile.TemporaryFile(mode="w+b")
        self._file.seek(self._file_size)
        self._file.write(payload)
        self._batches.append((self._first_seq, self._file_size, len(payload)))
        self._file_size += len(payload)
        self._first_seq += len(self._events)
        self._events = []
        self._memory_bytes = 0

    def events_after(self, after_seq: int) -> Iterator[dict[str, Any]]:
        sequence = max(1, after_seq + 1)
        while True:
            if sequence >= self._first_seq:
                index = sequence - self._first_seq
                if index >= len(self._events):
                    return
                event = _snapshot_json(self._events[index])
                sequence += 1
                yield event
            else:
                batch_index = bisect_right(self._batches, sequence, key=lambda batch: batch[0]) - 1
                first_seq, offset, length = self._batches[batch_index]
                self._file.seek(offset)
                events = json.loads(self._file.read(length))
                for index in range(sequence - first_seq, len(events)):
                    event = events[index]
                    sequence = event["seq"] + 1
                    yield event
                del events

    def close(self) -> None:
        self.closed = True
        self._events.clear()
        self._memory_bytes = 0
        self._batches.clear()
        if self._file is not None:
            self._file.close()


class ChatStreamSession:
    """Represents a background agent stream execution session."""

    def __init__(
        self,
        thread_id: str,
        params: dict[str, Any],
        run_fn: Any = None,
        *,
        message_queue: ChatMessageQueue | None = None,
        queued_message: QueuedChatMessage | None = None,
    ) -> None:
        self.thread_id = thread_id
        self.run_fn = run_fn or run_agent_protocol_stream
        self.run_id = uuid4().hex
        self.last_seq = 0
        self.params = {**params, "_run_id": self.run_id}
        self._event_log = _ReplayLog()
        self._closed = False
        # Subscribers have independent cursors and a single coalesced wakeup.
        self.queues: set[asyncio.Queue[None]] = set()
        self.task: asyncio.Task[None] | None = None
        self.done = False
        self.stopped_by_user = False
        self._superseded = False
        self._on_done: Callable[[ChatStreamSession], None] | None = None
        self.message_queue = message_queue
        self._queued_message = queued_message
        self._outcome = "failed"
        self.exception: BaseException | None = None

    def start(self, *, on_done: Callable[[ChatStreamSession], None] | None = None) -> None:
        """Start the agent stream execution in a background task."""
        self._on_done = on_done
        if self.message_queue is not None:
            self.message_queue.begin(self.run_id, self._queue_event)
        self.task = asyncio.create_task(
            self._run_agent_background(),
            name=f"chat-stream-{self.thread_id}",
        )
        self.task.add_done_callback(self._task_finished)

    def _finish(self) -> None:
        """End subscriptions, including when the task never started."""
        if self.message_queue is not None:
            self.message_queue.finish(self.run_id, self._outcome)
        self.done = True
        for queue in self.queues:
            if queue.empty():
                queue.put_nowait(None)

    def _task_finished(self, task: asyncio.Task[None]) -> None:
        self._finish()
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.error(
                    "Chat stream task failed for thread %s", self.thread_id,
                    exc_info=(type(error), error, error.__traceback__),
                )
        if self._on_done is not None:
            self._on_done(self)

    async def _run_agent_background(self) -> None:
        logger.info("Starting chat stream run %s for thread %s", self.run_id, self.thread_id)
        try:
            if self.message_queue is not None:
                await self._run_queued_turns(self.message_queue)
            else:
                async with aclosing(self.run_fn(**self.params)) as events:
                    async for event in events:
                        await self._forward_event(event)
        except GraphDrained:
            logger.info("Graph drained for thread %s", self.thread_id)
        except asyncio.CancelledError:
            logger.info("Background chat stream task cancelled for thread %s", self.thread_id)
            event = {"type": "error", "content": "Chat execution stopped."}
            if self.stopped_by_user:
                event["code"] = "execution_stopped"
            await self._push_error_event(event)
            raise
        except BaseException as exc:
            self.exception = exc
            recursion_exc = _find_exception(exc, GraphRecursionError)
            if recursion_exc is not None:
                logger.warning("Recursion limit reached for thread %s", self.thread_id)
                await self._push_error_event({
                    "type": "error",
                    "code": "recursion_limit_reached",
                    "content": str(recursion_exc),
                })
            else:
                logger.exception(
                    "Error running background agent stream for thread %s", self.thread_id
                )
                from agent.modules.providers import ModelPoolExhausted

                agent_error = classify_agent_error(exc)
                error = {
                    "type": "error",
                    "code": agent_error.code,
                    "content": agent_error.message,
                }
                exhausted = _find_exception(exc, ModelPoolExhausted)
                if exhausted is not None:
                    error.update(pool_name=exhausted.pool_name, retry_at=exhausted.retry_at)
                await self._push_error_event(error)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
        finally:
            self._finish()

    async def _forward_event(self, event: dict[str, Any]) -> bool:
        update = application_event(event)
        if update is not None and update.get("type") == "error":
            await self._push_error_event(update)
            return False
        await self.push_event(event)
        return True

    async def _run_queued_turns(self, queue: ChatMessageQueue) -> None:
        from agent.bootstrap.container import get_active_container
        from agent.modules.agent_runtime.runner import track_active_session

        # Keep one active session and replay cursor across the automatic turns.
        tracking = nullcontext()
        if get_active_container() is not None:
            tracking = track_active_session(
                self.thread_id, self.params.get("agent_name", "default"),
                usage_context=self.params.get("usage_context"),
            )
        run_fn = self.run_fn
        params = self.params
        message = self._queued_message
        first_turn = True
        with tracking:
            while True:
                turn = ChatQueueTurn(queue, message)
                try:
                    terminal = await self._stream_queue_turn(run_fn, params, turn, first_turn=first_turn)
                finally:
                    await turn.settle()

                outcome = (terminal or {}).get("params", {}).get("data", {}).get("event")
                if turn.failed or outcome != "completed" or not queue.run_options:
                    self._outcome = "interrupted" if outcome == "interrupted" and not turn.failed else "failed"
                    if terminal is not None:
                        await self.push_event(terminal)
                    return

                message = queue.next_message()
                if message is None:
                    await self.push_event(terminal)
                    self._outcome = "completed"
                    return

                params = self._queued_params(queue, message)
                run_fn = run_agent_protocol_stream
                first_turn = False

    def _queued_params(self, queue: ChatMessageQueue, message: QueuedChatMessage) -> dict[str, Any]:
        return {
            **message.run_options(queue.run_options or {}),
            "_run_id": self.run_id,
            "user_input": message.text,
            "attachments": message.attachments,
        }

    async def _stream_queue_turn(self, run_fn, params, turn: ChatQueueTurn, *, first_turn: bool):
        terminal = None
        async with aclosing(run_fn(**params, _queue_turn=turn)) as events:
            async for event in events:
                if event.get("method") == "lifecycle" and not event["params"].get("namespace"):
                    outcome = event["params"]["data"].get("event")
                    if outcome == "started" and not first_turn:
                        continue
                    if outcome in {"completed", "interrupted"}:
                        terminal = event
                        continue
                if not await self._forward_event(event):
                    turn.failed = True
        return terminal

    def _queue_event(self, event_type: str, payload: dict[str, Any]) -> None:
        self._append_event(protocol_event("custom:k41", {**payload, "type": event_type, "projection": "ui"}))

    async def _push_error_event(self, event: dict[str, Any]) -> None:
        """Save an error before delivering it so history can restore identical text."""
        from agent.modules.conversations import record_thread_run_error

        event = {**event, "message": friendly_agent_error_message(
            event.get("message") or event.get("content"), code=event.get("code"),
        )}
        try:
            if not self._superseded:
                await record_thread_run_error(self.thread_id, event)
        except Exception:
            logger.warning("Failed to persist chat error for thread %s", self.thread_id, exc_info=True)
        await self.push_event(protocol_event("custom:k41", {**event, "projection": "ui"}))

    async def push_event(self, event: dict[str, Any]) -> None:
        """Append an event to the replay log and wake subscribers."""
        self._append_event(event)

    def _append_event(self, event: dict[str, Any]) -> None:
        # Log access and subscriber registration never suspend on this event loop.
        self.last_seq += 1
        event = {**event, "seq": self.last_seq, "event_id": f"{self.run_id}:{self.last_seq}"}
        self._event_log.append(event)
        for q in self.queues:
            if q.empty():
                q.put_nowait(None)

    async def subscribe(self, *, after_seq: int = 0) -> AsyncGenerator[dict[str, Any], None]:
        """Subscribe to stream events. Yields buffered events first, then new ones."""
        q: asyncio.Queue[None] = asyncio.Queue(maxsize=1)
        if self._closed:
            return
        self.queues.add(q)

        try:
            while True:
                for event in self._event_log.events_after(after_seq):
                    after_seq = event["seq"]
                    yield event
                if self.done:
                    break
                try:
                    await asyncio.wait_for(q.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.queues.discard(q)
            if self._closed and not self.queues:
                self._event_log.close()

    def read_event(self, seq: int) -> dict[str, Any] | None:
        if self._closed or not 1 <= seq <= self.last_seq:
            return None
        return next(self._event_log.events_after(seq - 1), None)

    def close(self) -> None:
        """Release the replay log after the last existing subscriber leaves."""
        self._closed = True
        if not self.queues:
            self._event_log.close()

    def cancel(self, *, superseded: bool = False, force: bool = False) -> None:
        """Request cancellation, optionally interrupting an earlier cancellation."""
        self._superseded = self._superseded or superseded
        if self.message_queue is not None and self.message_queue.run_id == self.run_id:
            self.message_queue.pause()
        if self.task and not self.task.done() and (force or not self.task.cancelling()):
            self.task.cancel()


class ChatStreamManager:
    """Registry and manager for active ChatStreamSessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, ChatStreamSession] = {}
        self._message_queues: dict[str, ChatMessageQueue] = {}
        self._thread_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        self._expiry_handles: dict[ChatStreamSession, asyncio.TimerHandle] = {}
        self._closing = False

    @property
    def closing(self) -> bool:
        """Whether shutdown has begun and new runs are rejected."""
        return self._closing

    @asynccontextmanager
    async def _lock_thread(self, thread_id: str) -> AsyncIterator[None]:
        lock_state = self._thread_locks.get(thread_id)
        if lock_state is None:
            lock, users = asyncio.Lock(), 0
        else:
            lock, users = lock_state
        self._thread_locks[thread_id] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            _, users = self._thread_locks[thread_id]
            if users == 1:
                del self._thread_locks[thread_id]
            else:
                self._thread_locks[thread_id] = (lock, users - 1)

    def _ensure_open(self) -> None:
        if self._closing:
            raise RuntimeError("Chat stream manager is shutting down.")

    @staticmethod
    async def _prepare_new_run(thread_id: str, *, check_only: bool = False) -> None:
        from agent.modules.notifications import active_manager

        notifications = active_manager()
        if notifications is not None:
            await notifications.prepare_new_run(thread_id, check_only=check_only)

    def _session_finished(self, session: ChatStreamSession) -> None:
        """Retain replay independently of execution and cancellation."""
        if self._closing or self._sessions.get(session.thread_id) is not session:
            self._remove_session(session.thread_id, session)
            return
        self._expiry_handles[session] = asyncio.get_running_loop().call_later(
            SESSION_GRACE_PERIOD_SECONDS, self._remove_session, session.thread_id, session,
        )

    def _remove_session(self, thread_id: str, session: ChatStreamSession) -> None:
        # All registry mutations run synchronously on the manager's event loop.
        if self._sessions.get(thread_id) is session:
            self._sessions.pop(thread_id)
        handle = self._expiry_handles.pop(session, None)
        if handle is not None:
            handle.cancel()
        session.close()

    async def _wait_for_sessions(self, sessions: list[ChatStreamSession]) -> None:
        """Wait for cleanup, retry cancellation, and fail if execution still runs."""
        tasks = {session.task for session in sessions if session.task is not None}
        if not tasks:
            return
        # asyncio.wait never propagates a waiting request's cancellation to runs.
        _, pending = await asyncio.wait(tasks, timeout=CANCELLATION_GRACE_PERIOD_SECONDS)
        if not pending:
            return
        for session in sessions:
            if session.task in pending:
                logger.warning("Retrying chat stream cancellation for thread %s", session.thread_id)
                session.cancel(force=True)
        _, pending = await asyncio.wait(pending, timeout=CANCELLATION_GRACE_PERIOD_SECONDS)
        if pending:
            thread_ids = ", ".join(session.thread_id for session in sessions if session.task in pending)
            raise TimeoutError(f"Chat stream cancellation timed out for threads: {thread_ids}")

    async def get_or_create_session(
        self, thread_id: str, params: dict[str, Any], run_fn: Any = None, *, queue_owner: str | None = None,
    ) -> ChatStreamSession:
        """Get or create an active background stream session for a thread.

        Wait for the previous execution to stop before starting its replacement.
        Cancelling a waiting request must not interrupt the old run's cleanup.
        """
        thread_id = resolve_thread_id(thread_id)
        self._ensure_open()
        async with self._lock_thread(thread_id):
            self._ensure_open()
            existing = self._sessions.get(thread_id)
            active = existing is not None and existing.task is not None and not existing.task.done()
            if queue_owner and active and existing.message_queue is not None:
                run_id = existing.run_id if existing.message_queue.owner == queue_owner else None
                raise ChatQueueConflict("This conversation is running. Add the message to its queue.", run_id=run_id)
            if not (params.get("resume") or params.get("resume_payload")):
                await self._prepare_new_run(thread_id)
            if active:
                logger.info("Cancelling existing stream session for thread %s to start new message", thread_id)
                existing.cancel(superseded=True)
                await self._wait_for_sessions([existing])

            self._ensure_open()
            queue = self._message_queue(thread_id, queue_owner)
            if queue_owner and queue is None:
                queue = self._message_queues[thread_id] = ChatMessageQueue(thread_id, queue_owner)
            return self._start_session(thread_id, params, run_fn, queue=queue)

    async def start_if_idle(
        self, thread_id: str, params: dict[str, Any], run_fn: Any = None, *, queue_owner: str | None = None,
    ) -> ChatStreamSession | None:
        """Admit a system run without superseding a user's execution."""
        from agent.bootstrap.container import get_active_container
        from agent.modules.agent_runtime import get_active_session_registry, ThreadMutationConflictError

        thread_id = resolve_thread_id(thread_id)
        self._ensure_open()
        async with self._lock_thread(thread_id):
            self._ensure_open()
            existing = self._sessions.get(thread_id)
            if existing and existing.task and not existing.task.done():
                return None
            try:
                reservation = (
                    get_active_session_registry().reserve_thread_mutation(thread_id, require_idle=True)
                    if get_active_container() is not None
                    else nullcontext()
                )
                with reservation:
                    queue = self._message_queue(thread_id, queue_owner)
                    return self._start_session(thread_id, params, run_fn, queue=queue)
            except ThreadMutationConflictError:
                return None

    def _start_session(
        self, thread_id: str, params: dict[str, Any], run_fn: Any = None, *,
        queue: ChatMessageQueue | None = None, message: QueuedChatMessage | None = None,
    ) -> ChatStreamSession:
        existing = self._sessions.get(thread_id)
        if existing is not None:
            self._remove_session(thread_id, existing)
        session = ChatStreamSession(thread_id, params, run_fn, message_queue=queue, queued_message=message)
        self._sessions[thread_id] = session
        session.start(on_done=self._session_finished)
        return session

    def _message_queue(self, thread_id: str, owner: str | None) -> ChatMessageQueue | None:
        queue = self._message_queues.get(thread_id)
        return queue if queue is not None and queue.owner == owner else None

    def _require_message_queue(self, thread_id: str, owner: str) -> ChatMessageQueue:
        queue = self._message_queue(thread_id, owner)
        if queue is None:
            raise ChatQueueConflict("There is no message queue for this conversation.")
        return queue

    def message_queue_snapshot(self, thread_id: str, owner: str) -> dict[str, Any]:
        thread_id = resolve_thread_id(thread_id)
        return (self._message_queue(thread_id, owner) or ChatMessageQueue(thread_id, owner)).snapshot()

    async def enqueue_message(
        self, thread_id: str, owner: str, run_id: str, message_id: str, text: str, attachments: list[Any],
        *, permission_mode: PermissionMode | None = None,
    ) -> dict[str, Any]:
        from agent.modules.agent_runtime.runner import _normalize_chat_attachments

        thread_id = resolve_thread_id(thread_id)
        normalized = await asyncio.to_thread(_normalize_chat_attachments, attachments) if attachments else []
        message = QueuedChatMessage(message_id, text.strip(), normalized, permission_mode=permission_mode)
        async with self._lock_thread(thread_id):
            self._ensure_open()
            queue = self._require_message_queue(thread_id, owner)
            queue.enqueue(run_id, message)
            if queue.run_id is None and (next_message := queue.next_message()) is not None:
                # An enqueue can arrive just after the run sends its last event.
                run_options = queue.run_options
                try:
                    await self._start_pending_message(queue, next_message, run_options)
                except ChatQueueConflict:
                    queue.pause()
            return queue.snapshot()

    async def change_queued_message(
        self, thread_id: str, owner: str, message_id: str, revision: int, *, text: str | None = None,
    ) -> dict[str, Any]:
        thread_id = resolve_thread_id(thread_id)
        async with self._lock_thread(thread_id):
            queue = self._require_message_queue(thread_id, owner)
            message = queue.editable(message_id, revision)
            if text is None:
                del queue.messages[message.id]
            else:
                message.update_text(text.strip())
                message.revision += 1
            queue.changed()
            return queue.snapshot()

    async def send_queued_message_now(
        self, thread_id: str, owner: str, message_id: str, revision: int,
        *, permission_mode: PermissionMode | None = None,
    ) -> dict[str, Any]:
        thread_id = resolve_thread_id(thread_id)
        async with self._lock_thread(thread_id):
            self._ensure_open()
            queue = self._require_message_queue(thread_id, owner)
            message = queue.editable(message_id, revision)
            if queue.run_id is not None:
                if not queue.can_insert:
                    raise ChatQueueConflict("This agent can only receive queued messages after the current turn.")
                if permission_mode is not None:
                    message.permission_mode = permission_mode
                message.priority = True
                message.error = None
                message.revision += 1
                queue.paused = False
                queue.changed()
            elif queue.waiting:
                raise ChatQueueConflict("Answer the pending request before sending a new message.")
            else:
                if permission_mode is not None:
                    message.permission_mode = permission_mode
                await self._start_pending_message(queue, message, queue.run_options)
            return queue.snapshot()

    async def _start_pending_message(
        self, queue: ChatMessageQueue, message: QueuedChatMessage, run_options: dict[str, Any] | None,
    ) -> None:
        from agent.modules.agent_runtime import ThreadMutationConflictError, get_active_session_registry

        existing = self._sessions.get(queue.thread_id)
        if not run_options or (existing and existing.task and not existing.task.done()):
            raise ChatQueueConflict("The conversation is not ready to send this message yet.")
        pause_version = queue.pause_version
        try:
            await self._prepare_new_run(queue.thread_id, check_only=True)
            self._ensure_open()
            if queue.pause_version != pause_version:
                raise ValueError("The queue was paused before the message could be sent.")
            with get_active_session_registry().reserve_thread_mutation(queue.thread_id, require_idle=True):
                queue.paused = False
                self._start_session(
                    queue.thread_id, {**message.run_options(run_options), "user_input": message.text,
                                      "attachments": message.attachments},
                    queue=queue, message=message,
                )
        except (ThreadMutationConflictError, ValueError) as exc:
            raise ChatQueueConflict(str(exc)) from exc

    def pause_message_queue(self, thread_id: str) -> bool:
        queue = self._message_queues.get(resolve_thread_id(thread_id))
        if queue is not None:
            queue.pause()
            return bool(queue.messages or queue.run_id)
        return False

    async def discard_message_queue(self, thread_id: str) -> None:
        thread_id = resolve_thread_id(thread_id)
        async with self._lock_thread(thread_id):
            queue = self._message_queues.pop(thread_id, None)
            session = self._sessions.get(thread_id)
            if queue is not None and session is not None and session.message_queue is queue:
                session.cancel(superseded=True)
                await self._wait_for_sessions([session])
                self._remove_session(thread_id, session)

    async def get_session(self, thread_id: str) -> ChatStreamSession | None:
        """Retrieve an active stream session for a thread, if any exists."""
        return self._sessions.get(resolve_thread_id(thread_id))

    async def wait_for_session_stop(self, session: ChatStreamSession) -> None:
        """Wait for the selected run to release its checkpoint and queue."""
        await self._wait_for_sessions([session])

    async def remove_session(self, thread_id: str, session: ChatStreamSession | None = None) -> None:
        """Remove a session on the manager's event loop.

        When ``session`` is provided, only remove the entry if it is still the
        same object. This prevents a just-cancelled session's grace-period
        cleanup from deleting a newly created session for the same thread
        (e.g. user cancelled then immediately sent a new message).
        """
        thread_id = resolve_thread_id(thread_id)
        target = session if session is not None else self._sessions.get(thread_id)
        if target is not None:
            self._remove_session(thread_id, target)

    async def shutdown(self) -> None:
        """Reject new runs and finish cancellation before dependencies close."""
        self._closing = True
        sessions = list(self._sessions.values())
        for session in sessions:
            session.cancel()
        try:
            await self._wait_for_sessions(sessions)
        finally:
            for session in sessions:
                if session.task is None or session.task.done():
                    self._remove_session(session.thread_id, session)
            self._message_queues.clear()


@dataclass
class StreamRunResult:
    """Outcome collected from consuming a ChatStreamSession via application_event."""

    session: ChatStreamSession
    final_text: str = ""
    message_chunks: list[str] = field(default_factory=list)
    error: dict[str, Any] | None = None
    exception: BaseException | None = None
    interrupted: bool = False
    waiting_for_input: bool = False
    cancelled: bool = False

    @property
    def text(self) -> str:
        return self.final_text or "".join(self.message_chunks)


async def run_idle_stream(
    thread_id: str,
    params: dict[str, Any],
    *,
    run_fn: Any = None,
    on_event: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    stream_manager: ChatStreamManager | None = None,
) -> StreamRunResult | None:
    """Run an idle thread through ChatStreamManager and project application events.

    Returns ``None`` when the thread already has an active session or thread mutation.
    """
    manager = stream_manager or get_chat_stream_manager()
    session = await manager.start_if_idle(
        thread_id, params, run_fn=run_fn or run_agent_protocol_stream,
    )
    if session is None:
        return None

    result = StreamRunResult(session=session)
    try:
        async with aclosing(session.subscribe()) as events:
            async for event in events:
                if event.get("type") == "event":
                    method = event.get("method")
                    event_params = event.get("params") or {}
                    data = event_params.get("data")
                    if (
                        method == "lifecycle"
                        and not event_params.get("namespace")
                        and isinstance(data, dict)
                        and data.get("event") == "interrupted"
                    ):
                        result.interrupted = True
                projected = application_event(event)
                if projected is None:
                    continue
                event_type = str(projected.get("type") or "")
                content = projected.get("content")
                if event_type == "message" and isinstance(content, str):
                    result.message_chunks.append(content)
                elif event_type == "final" and isinstance(content, str):
                    result.final_text = content
                elif event_type in {"user_input_request", "browser_handoff_request", "plan_review_request"}:
                    result.waiting_for_input = True
                elif event_type == "error":
                    result.error = projected
                if on_event is not None:
                    maybe_awaitable = on_event(projected)
                    if inspect.isawaitable(maybe_awaitable):
                        await maybe_awaitable
    except BaseException:
        if not session.done:
            session.cancel(force=True)
        if session.task is not None:
            await asyncio.gather(session.task, return_exceptions=True)
        raise

    if session.task is not None:
        await asyncio.gather(session.task, return_exceptions=True)
        result.cancelled = session.task.cancelled()
    result.exception = session.exception
    return result


def get_chat_stream_manager(container=None) -> ChatStreamManager:
    """Return container-scoped chat stream manager."""
    from agent.bootstrap.container import require_active_container

    return require_active_container(container).chat_stream_manager


__all__ = [
    "ChatStreamSession",
    "ChatStreamManager",
    "StreamRunResult",
    "get_chat_stream_manager",
    "run_idle_stream",
]
