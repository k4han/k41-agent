"""Container-scoped owner of ACP processes, sessions and turns."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.modules.acp.agents import OPENCODE_AGENT_ID, get_agent_definition
from agent.modules.acp.client import AcpClient
from agent.modules.acp.errors import AcpConflict, AcpError, AcpNotInstalled, AcpRpcError
from agent.modules.acp.installations import acp_data_root
from agent.modules.acp.launcher import opencode_agent_id, resolve_cli_command, runtime_key, wrap_opencode_system_prompt
from agent.modules.acp.process import AgentCommand
from agent.modules.acp.tool_bridge import SessionTools, ToolBridge, ToolProvider
from agent.modules.acp.turns import AcpTurn, PendingHandoff, PendingToolPermission

logger = logging.getLogger(__name__)

DEFAULT_IDLE_SECONDS = 600.0
FINISHED_TURN_TTL_SECONDS = 3600.0
STOP_COMMIT_TIMEOUT_SECONDS = 10.0
SUPERSEDE_TIMEOUT_SECONDS = 10.0
SESSION_LOST_NOTICE = "The earlier agent session could not be restored, so this one starts without earlier context."


def _mode_option_values(result: dict[str, Any], config_id: str) -> list[str] | None:
    """Selectable values of one config option in a session result, if reported."""
    for option in result.get("configOptions") or []:
        if isinstance(option, dict) and option.get("id") == config_id:
            return [str(item["value"]) for item in option.get("options") or [] if isinstance(item, dict) and item.get("value") is not None]
    return None

CommandResolver = Callable[[str], AgentCommand]


@dataclass
class TurnRequest:
    """Everything a new turn needs from the graph."""

    turn_id: str
    thread_id: str
    agent_id: str
    cwd: str
    blocks: list[dict[str, Any]]
    native_tools: list[str] | None = None
    session_id: str = ""
    session_cwd: str = ""
    session_runtime_key: str = ""
    session_config_key: str = ""
    previous_session_config_key: str = ""
    permission_context: Any = None
    native_grants: frozenset[str] = frozenset()
    can_interrupt: bool = False
    config_options: dict[str, str] | None = None
    # OpenCode callers pass the already-resolved prompt: it is baked into the
    # managed profile before the process starts and keys the runtime. Other
    # callers may pass a lazy callable, resolved only when a fresh session
    # actually needs the prompt (resumed turns never pay for it). The runtime
    # key/process launch only receives the string form; a callable means the
    # runtime does not bake the prompt (AGY).
    system_prompt: str | Callable[[], Awaitable[str]] = ""
    tools: ToolProvider | None = None
    commit_stopped: Callable[[AcpTurn], Awaitable[None]] | None = None


def _static_system_prompt(request: TurnRequest) -> str:
    """The prompt text usable before a process starts, or "" for lazy prompts."""
    return request.system_prompt if isinstance(request.system_prompt, str) else ""


class AcpService:
    def __init__(
        self,
        *,
        command_resolver: CommandResolver | None = None,
        idle_seconds: float = DEFAULT_IDLE_SECONDS,
    ) -> None:
        self._resolve_command = command_resolver
        self.idle_seconds = idle_seconds
        # A checkpoint from another boot proves its turn ran in a process that
        # is gone, so its prompt must never be sent again.
        self.boot_id = uuid.uuid4().hex
        self._clients: dict[str, AcpClient] = {}
        self._client_agents: dict[str, str] = {}
        self._client_locks: dict[str, asyncio.Lock] = {}
        self._turns: dict[str, AcpTurn] = {}
        self._started_turn_ids: set[str] = set()
        self._active_by_thread: dict[str, str] = {}
        self._thread_sessions: dict[str, tuple[str, str]] = {}
        self._stranded_commits: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._idle_handles: dict[str, asyncio.TimerHandle] = {}
        self._holds: dict[str, int] = {}
        self._inspections: dict[str, int] = {}
        self._maintenance: set[str] = set()
        self._applied_options: dict[tuple[str, str], dict[str, str]] = {}
        self._option_categories: dict[tuple[str, str], dict[str, str]] = {}
        self._tool_bridge = ToolBridge()
        self._session_tools: dict[tuple[str, str], SessionTools] = {}
        self._closed = False

    # Client lifetime --------------------------------------------------------

    async def client_for(
        self, agent_id: str, *, cwd: str | None = None, native_tools: list[str] | None = None, system_prompt: str = "",
    ) -> AcpClient:
        self.require_available(agent_id)
        self._loop = asyncio.get_running_loop()
        key = runtime_key(agent_id, cwd, native_tools=native_tools, system_prompt=system_prompt)
        self._client_agents[key] = agent_id
        lock = self._client_locks.setdefault(key, asyncio.Lock())
        async with lock:
            client = self._clients.get(key)
            if client is not None and not client.closed:
                self._cancel_idle(key)
                return client
            if client is not None:
                # It died by itself. Stopping it still releases its job and pipes.
                await asyncio.to_thread(client.stop)
            if self._resolve_command is None:
                command = await asyncio.to_thread(
                    resolve_cli_command, agent_id=agent_id, cwd=cwd, native_tools=native_tools, system_prompt=system_prompt,
                )
            else:
                command = await asyncio.to_thread(self._resolve_command, agent_id)
            client = await asyncio.to_thread(AcpClient, command)
            try:
                await client.initialize()
            except BaseException:
                await asyncio.to_thread(client.stop)
                raise
            self._clients[key] = client
            return client

    async def restart_client(self, agent_id: str) -> None:
        """Stop an agent so its next use picks up new credentials or a new version."""
        for key in list(self._client_agents):
            if self._client_agents[key] == agent_id:
                await self._restart_runtime(key)

    async def _restart_runtime(self, key: str) -> None:
        lock = self._client_locks.setdefault(key, asyncio.Lock())
        async with lock:
            self._cancel_idle(key)
            client = self._clients.pop(key, None)
            if client is not None:
                await asyncio.to_thread(client.stop)

    async def close_unused_runtime(self, key: str) -> None:
        """Stop a runtime that no thread session or unresolved turn uses.

        For one-shot probes (auth checks) whose runtime key matches no turn
        process: without this, OpenCode probes leave a process — and its
        orphan session — alive per workspace until the idle reap. The caller
        is expected to hold the key (one hold), which does not count as use.
        """
        if any(session_runtime_key == key for session_runtime_key, _session_id in self._thread_sessions.values()):
            return
        if any(turn.runtime_key == key and turn.has_unresolved_work() for turn in self._turns.values()):
            return
        if self._holds.get(key, 0) > 1:
            return
        await self._restart_runtime(key)

    def agent_is_busy(self, agent_id: str) -> bool:
        if any(count and self._client_agents.get(key, key) == agent_id for key, count in self._holds.items()):
            return True
        return any(turn.agent_id == agent_id and turn.has_unresolved_work() for turn in self._turns.values())

    def require_available(self, agent_id: str) -> None:
        if agent_id in self._maintenance:
            raise AcpConflict("ACP maintenance is in progress. Try again when it finishes.")

    @contextlib.contextmanager
    def inspect_agent(self, agent_id: str) -> Iterator[None]:
        self.require_available(agent_id)
        self._inspections[agent_id] = self._inspections.get(agent_id, 0) + 1
        try:
            yield
        finally:
            self._inspections[agent_id] -= 1

    def begin_maintenance(self, agent_id: str) -> None:
        self.require_available(agent_id)
        if self._inspections.get(agent_id) or self.agent_is_busy(agent_id):
            raise AcpConflict("The ACP agent is in use. Try again after its current work finishes.")
        self._maintenance.add(agent_id)

    def end_maintenance(self, agent_id: str) -> None:
        self._maintenance.discard(agent_id)

    def hold(self, agent_id: str) -> None:
        """Keep an agent process alive while something outside a turn uses it."""
        self._holds[agent_id] = self._holds.get(agent_id, 0) + 1
        self._cancel_idle(agent_id)

    def release(self, agent_id: str) -> None:
        self._holds[agent_id] = max(0, self._holds.get(agent_id, 0) - 1)
        self._schedule_idle(agent_id)

    def _cancel_idle(self, agent_id: str) -> None:
        handle = self._idle_handles.pop(agent_id, None)
        if handle is not None:
            handle.cancel()

    def _schedule_idle(self, agent_id: str) -> None:
        if self._closed or self._loop is None or self._loop.is_closed():
            return
        self._cancel_idle(agent_id)
        self._idle_handles[agent_id] = self._loop.call_later(
            self.idle_seconds, lambda: asyncio.ensure_future(self._reap(agent_id)),
        )

    async def _reap(self, agent_id: str) -> None:
        self._idle_handles.pop(agent_id, None)
        busy = self._holds.get(agent_id) or any(
            turn.runtime_key == agent_id and turn.has_unresolved_work() for turn in self._turns.values()
        )
        if not busy:
            await self._restart_runtime(agent_id)

    async def close(self) -> None:
        self._closed = True
        for agent_id in list(self._idle_handles):
            self._cancel_idle(agent_id)
        for turn in list(self._turns.values()):
            turn.cancel()
        commits = list(self._stranded_commits)
        for task in commits:
            task.cancel()
        await asyncio.gather(*commits, return_exceptions=True)
        clients = list(self._clients.values())
        self._clients.clear()
        await asyncio.gather(*(asyncio.to_thread(client.stop) for client in clients), return_exceptions=True)
        await self._tool_bridge.close()

    # Turns ------------------------------------------------------------------

    def turn(self, turn_id: str) -> AcpTurn | None:
        return self._turns.get(turn_id)

    def was_started(self, turn_id: str) -> bool:
        return turn_id in self._started_turn_ids

    def active_turn(self, thread_id: str) -> AcpTurn | None:
        turn_id = self._active_by_thread.get(thread_id)
        turn = self._turns.get(turn_id) if turn_id else None
        return turn if turn is not None and turn.has_unresolved_work() else None

    def has_active_turn(self, thread_id: str) -> bool:
        return self.active_turn(thread_id) is not None

    def _prune_finished(self) -> None:
        now = time.monotonic()
        for turn_id, turn in list(self._turns.items()):
            if turn.finished_at is not None and now - turn.finished_at > FINISHED_TURN_TTL_SECONDS:
                del self._turns[turn_id]

    def _on_turn_done(self, turn: AcpTurn) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._schedule_idle, turn.runtime_key)
            except RuntimeError:
                pass

    async def begin_turn(self, request: TurnRequest) -> AcpTurn:
        """Prepare a session and send the prompt exactly once."""
        self.require_available(request.agent_id)
        self._prune_finished()
        # Recorded before any I/O: a failure part-way must not allow a re-send.
        self._started_turn_ids.add(request.turn_id)
        key = runtime_key(request.agent_id, request.cwd, native_tools=request.native_tools, system_prompt=_static_system_prompt(request))
        self._client_agents[key] = request.agent_id
        self.hold(key)
        try:
            client = await self.client_for(
                request.agent_id, cwd=request.cwd, native_tools=request.native_tools, system_prompt=_static_system_prompt(request),
            )
            session_id, blocks, notices = await self._prepare_session(client, request)
            tools = self._session_tools.get((key, session_id))
            turn = AcpTurn(
                turn_id=request.turn_id,
                thread_id=request.thread_id,
                session_id=session_id,
                agent_id=request.agent_id,
                runtime_key=key,
                session_config_key=request.session_config_key,
                client=client,
                permission_context=request.permission_context,
                native_grants=request.native_grants,
                can_interrupt=request.can_interrupt,
                on_done=self._on_turn_done,
                tools=tools,
                commit_stopped=request.commit_stopped,
            )
            if tools is not None:
                tools.begin_turn(turn, request.tools)
            self._turns[request.turn_id] = turn
            self._active_by_thread[request.thread_id] = request.turn_id
            self._thread_sessions[request.thread_id] = (key, session_id)
            turn.start(blocks, notices=notices)
            return turn
        finally:
            self.release(key)

    async def _prepare_session(self, client: AcpClient, request: TurnRequest) -> tuple[str, list[dict[str, Any]], list[str]]:
        notices: list[str] = []
        tool_names = await self._wanted_tool_names(client, request, notices)
        session_id = ""
        result: dict[str, Any] = {}
        key = runtime_key(request.agent_id, request.cwd, native_tools=request.native_tools, system_prompt=_static_system_prompt(request))
        # Checkpoints without a runtime key predate CLI integration and cannot be resumed.
        previous_key = request.session_runtime_key
        configuration_changed = previous_key != key or (
            bool(request.previous_session_config_key)
            and request.previous_session_config_key != request.session_config_key
        )
        if request.session_id and request.session_cwd != request.cwd:
            notices.append("The workspace changed, so the agent started a new session without earlier context.")
        elif request.session_id and configuration_changed:
            notices.append("The agent configuration changed, so the agent started a new session without earlier context.")
        elif request.session_id and request.session_cwd == request.cwd:
            if request.session_id in client.live_sessions and self._attached_tools_match((key, request.session_id), tool_names):
                session_id = request.session_id
            else:
                # A live session also takes this path when the card's tools changed or
                # their endpoint moved: session/resume makes the agent connect again.
                session_id, result = await self._reattach(client, request, tool_names)
                if not session_id:
                    notices.append(SESSION_LOST_NOTICE)
        if request.session_id and (session_id != request.session_id or configuration_changed):
            # The thread moves to a new session and nothing uses this one again.
            self._forget_session((previous_key, request.session_id))
        blocks = [block for block in request.blocks if block.get("type") != "image" or client.supports_image()]
        # OpenCode callers pass a resolved string (it keys the managed profile);
        # lazy callables are only resolved below, at the moment a fresh session
        # is actually created, so resumed turns never pay for prompt resolution.
        prompt_text = _static_system_prompt(request)
        # OpenCode carries the card prompt and native tool selection in the
        # managed profile baked into this process. It only applies when the
        # agent lists the managed id as a mode; older builds that ignore the
        # OPENCODE_CONFIG file fall back to the injected prompt block below.
        managed_id = (
            opencode_agent_id(request.native_tools, prompt_text) if request.agent_id == OPENCODE_AGENT_ID else ""
        )
        managed_available = bool(managed_id) and managed_id in (_mode_option_values(result, "mode") or [])
        fresh_session = False
        append_via_meta = request.agent_id != OPENCODE_AGENT_ID and client.supports_system_prompt_append()
        if not session_id:
            fresh_session = True
            if callable(request.system_prompt):
                prompt_text = await request.system_prompt()
            meta = None
            if prompt_text.strip() and append_via_meta:
                meta = {"antigravity": {"systemPrompt": {"append": prompt_text}}}
            tools = self._tool_bridge.open_session(tool_names, request.tools) if tool_names else None
            with self._revoke_on_failure(tools):
                result = await client.new_session(request.cwd, meta=meta, mcp_servers=self._mcp_servers(tools))
                session_id = str(result.get("sessionId") or "")
                if not session_id:
                    raise AcpError("The agent did not return a session id.")
            self._bind_tools((key, session_id), tools)
            managed_available = bool(managed_id) and managed_id in (_mode_option_values(result, "mode") or [])
        if fresh_session and request.agent_id == OPENCODE_AGENT_ID and not managed_available:
            notices.append(
                "This OpenCode version did not load the K41 managed agent, so the card's native tool "
                "selection may not apply. Update OpenCode, then retry."
            )
        if fresh_session and prompt_text.strip() and not managed_available and not append_via_meta:
            injected = wrap_opencode_system_prompt(prompt_text) if request.agent_id == OPENCODE_AGENT_ID else prompt_text
            blocks.insert(0, {"type": "text", "text": f"<system_instructions>\n{injected}\n</system_instructions>"})
        client.live_sessions.add(session_id)
        wanted_options = dict(request.config_options or {})
        if managed_available:
            wanted_options["mode"] = managed_id
        applied_notices, managed_mode_failed = await self._apply_config_options(
            client, session_id, result, wanted_options, key=key, allowed_mode=managed_id if managed_available else "",
        )
        notices.extend(applied_notices)
        if managed_mode_failed and prompt_text.strip() and not append_via_meta:
            # The agent listed the managed mode but refused the switch, so the
            # turn would otherwise run under the default agent with neither the
            # card prompt nor the managed tool selection. The prompt block is
            # sent after this returns, so fall back to injecting the card
            # instructions now.
            injected = wrap_opencode_system_prompt(prompt_text) if request.agent_id == OPENCODE_AGENT_ID else prompt_text
            blocks.insert(0, {"type": "text", "text": f"<system_instructions>\n{injected}\n</system_instructions>"})
            notices.append(
                "The K41 managed OpenCode agent could not be selected, so the card's native tool "
                "selection may not apply; the card instructions were included with the prompt instead."
            )
        return session_id, blocks, notices

    async def _wanted_tool_names(self, client: AcpClient, request: TurnRequest, notices: list[str]) -> frozenset[str]:
        """Names of the K41 tools this turn should offer. A problem here only costs the tools."""
        if request.tools is None:
            return frozenset()
        if not client.supports_http_mcp():
            notices.append("This agent cannot connect to K41 tools, so it runs with its own tools only.")
            return frozenset()
        try:
            names = await request.tools.tool_names()
            if names:
                await self._tool_bridge.ensure_started()
            return names
        except Exception as exc:
            logger.warning("K41 tools are unavailable for an ACP turn: %s", exc, exc_info=not isinstance(exc, AcpError | OSError | ValueError))
            notices.append(f"K41 tools are unavailable for this message: {exc}")
            return frozenset()

    def _attached_tools_match(self, session_id: tuple[str, str], wanted: frozenset[str]) -> bool:
        tools = self._session_tools.get(session_id)
        if tools is None:
            return not wanted
        return tools.names == wanted and self._tool_bridge.is_reachable(tools)

    @contextlib.contextmanager
    def _revoke_on_failure(self, tools: SessionTools | None) -> Iterator[None]:
        try:
            yield
        except BaseException:
            if tools is not None:
                self._tool_bridge.revoke(tools)
            raise

    def _mcp_servers(self, tools: SessionTools | None) -> list[dict[str, Any]]:
        return [self._tool_bridge.server_entry(tools)] if tools is not None else []

    def _bind_tools(self, session_id: tuple[str, str], tools: SessionTools | None) -> None:
        previous = self._session_tools.pop(session_id, None)
        if previous is not None:
            self._tool_bridge.revoke(previous)
        if tools is not None:
            self._session_tools[session_id] = tools

    def _forget_session(self, session_id: tuple[str, str]) -> None:
        self._bind_tools(session_id, None)
        self._applied_options.pop(session_id, None)
        self._option_categories.pop(session_id, None)
        client = self._clients.get(session_id[0])
        if client is not None:
            client.live_sessions.discard(session_id[1])

    def forget_thread(self, thread_id: str) -> None:
        """End what a deleted conversation still holds. The agent's session itself just stays unused."""
        turn = self.active_turn(thread_id)
        if turn is not None:
            turn.cancel()
        self._active_by_thread.pop(thread_id, None)
        session_id = self._thread_sessions.pop(thread_id, None)
        if session_id:
            self._forget_session(session_id)

    async def _reattach(self, client: AcpClient, request: TurnRequest, tool_names: frozenset[str]) -> tuple[str, dict[str, Any]]:
        """Return the restored session and the agent's answer; an empty id means the session is lost."""
        if client.supports_resume():
            restore = client.resume_session
        elif client.supports_load():
            restore = client.load_session
        else:
            return "", {}
        tools = self._tool_bridge.open_session(tool_names, request.tools) if tool_names else None
        try:
            with self._revoke_on_failure(tools):
                # No listener is subscribed yet, so history replayed by session/load
                # is dropped instead of being shown again.
                result = await restore(request.session_id, request.cwd, mcp_servers=self._mcp_servers(tools))
        except AcpRpcError as exc:
            if exc.auth_required:
                raise
            logger.info("ACP session could not be restored (code %s).", exc.code)
            return "", {}
        self._bind_tools((runtime_key(request.agent_id, request.cwd, native_tools=request.native_tools, system_prompt=_static_system_prompt(request)), request.session_id), tools)
        return request.session_id, result

    async def _apply_config_options(
        self,
        client: AcpClient,
        session_id: str,
        session_result: dict[str, Any],
        wanted: dict[str, str] | None,
        *,
        key: str,
        allowed_mode: str = "",
    ) -> tuple[list[str], bool]:
        """Apply wanted options; the bool reports a failed managed-mode switch."""
        session_key = (key, session_id)
        self._record_options(session_key, session_result)
        if not wanted:
            return [], False
        applied = self._applied_options.setdefault(session_key, {})
        categories = self._option_categories.get(session_key, {})
        notices: list[str] = []
        managed_mode_failed = False
        # A model change can reset what depends on it, so the model is set first.
        for config_id, value in sorted(wanted.items(), key=lambda item: categories.get(item[0]) != "model"):
            if categories.get(config_id) == "mode" and value != allowed_mode:
                # Tool approvals belong to the card's permission_mode. The one
                # exception is the K41 managed OpenCode agent, whose baked-in
                # permissions ask before every selected native tool.
                notices.append(f"The agent kept its current '{config_id}' setting because K41 controls tool approvals.")
                continue
            if config_id == "mode" and value == allowed_mode:
                # Always re-assert: sessions created before this path existed
                # report the managed mode as current while still running the
                # previous agent's system prompt, so the recorded value
                # cannot be trusted to skip the switch.
                try:
                    self._record_options(session_key, await client.set_mode(session_id, value))
                    applied[config_id] = value
                except AcpRpcError as exc:
                    if exc.auth_required:
                        raise
                    managed_mode_failed = True
                    notices.append(f"The agent kept its current '{config_id}' setting because '{value}' is not available.")
                continue
            if applied.get(config_id) == value:
                continue
            try:
                self._record_options(session_key, await client.set_config_option(session_id, config_id, value))
                applied[config_id] = value
            except AcpRpcError as exc:
                if exc.auth_required:
                    raise
                notices.append(f"The agent kept its current '{config_id}' setting because '{value}' is not available.")
        return notices, managed_mode_failed

    def _record_options(self, session_id: tuple[str, str], result: dict[str, Any]) -> None:
        """Remember what the agent reported; a live session reports nothing until it changes."""
        for option in result.get("configOptions") or []:
            if isinstance(option, dict):
                config_id = str(option.get("id"))
                self._applied_options.setdefault(session_id, {})[config_id] = option.get("currentValue")
                self._option_categories.setdefault(session_id, {})[config_id] = str(option.get("category") or "")

    async def stop_thread(self, thread_id: str, *, timeout: float = STOP_COMMIT_TIMEOUT_SECONDS) -> bool:
        """Cancel a thread's turn and wait for its node to commit the partial output.

        Returns True when the run finished by itself, so the caller has no task
        to cancel. Cancelling that task could lose the commit in flight.
        """
        turn = self.active_turn(thread_id)
        if turn is None:
            return False
        stranded = self._stop_turn(turn)
        if not turn.attached and not stranded:
            # Paused on a permission card: no run is active, so there is no task to
            # cancel. Answering the card later commits the partial output.
            return True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if turn.done and turn.committed:
                return True
            await asyncio.sleep(0.05)
        return stranded

    def cancel_thread_now(self, thread_id: str) -> bool:
        """Signal cancellation without waiting. Usable from synchronous code."""
        turn = self.active_turn(thread_id)
        if turn is None:
            return False
        self._stop_turn(turn)
        return True

    def _stop_turn(self, turn: AcpTurn) -> bool:
        """Cancel a turn and return whether it gets committed without a graph run.

        An ACP permission card outlives the cancel; answering it resumes the graph.
        K41 input requests end with their tool calls, which leaves nothing to
        resume the paused graph, so their output would stay uncommitted.
        """
        stranded = (
            not turn.attached
            and turn.commit_stopped is not None
            and self._loop is not None
            and isinstance(turn.next_pending(), (PendingHandoff, PendingToolPermission))
        )
        turn.cancel()
        if stranded:
            # The caller's context holds the container that the commit needs.
            self._loop.call_soon_threadsafe(self._start_stranded_commit, turn, context=contextvars.copy_context())
        return stranded

    def _start_stranded_commit(self, turn: AcpTurn) -> None:
        task = asyncio.ensure_future(self._commit_stranded(turn))
        self._stranded_commits.add(task)
        task.add_done_callback(self._stranded_commits.discard)

    async def _commit_stranded(self, turn: AcpTurn) -> None:
        await self._end_cancelled_turn(turn)
        try:
            await turn.commit_stopped(turn)
        except Exception:
            logger.exception("The output of a stopped ACP turn could not be committed.")

    async def supersede(self, thread_id: str) -> None:
        """End a thread's previous turn before a new prompt starts."""
        turn = self.active_turn(thread_id)
        if turn is None:
            return
        turn.cancel()
        await self._end_cancelled_turn(turn)

    async def _end_cancelled_turn(self, turn: AcpTurn) -> None:
        deadline = time.monotonic() + SUPERSEDE_TIMEOUT_SECONDS
        while not turn.done and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if not turn.done:
            # The agent ignored the cancel. A new prompt in the same session would
            # interleave with the old one, so the process has to go.
            logger.warning("ACP agent ignored a cancel; restarting it.")
            await self._restart_runtime(turn.runtime_key)


def get_acp_service(container: Any | None = None) -> AcpService:
    """Return the container-scoped service, creating it on first use."""
    if container is None:
        from agent.bootstrap.container import require_active_container

        container = require_active_container()
    with container._lazy_lock:
        if container._acp_service is None:
            container._acp_service = AcpService()
        return container._acp_service


def peek_acp_service() -> AcpService | None:
    """Return the service only if it already exists, for cleanup-style hooks."""
    from agent.bootstrap.container import get_active_container

    container = get_active_container()
    return getattr(container, "_acp_service", None) if container is not None else None


def not_installed_notice(agent_id: str) -> str:
    definition = get_agent_definition(agent_id)
    name = definition.display_name if definition else agent_id
    return f"{name} is not installed. Install it in Settings > ACP Agents, then retry."


__all__ = [
    "AcpNotInstalled",
    "AcpService",
    "TurnRequest",
    "acp_data_root",
    "get_acp_service",
    "not_installed_notice",
    "peek_acp_service",
]
