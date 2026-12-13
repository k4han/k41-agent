"""ACP agent graph: an external agent runs the loop; this graph streams and records it.

    START -> acp_prepare -> acp_turn -> (permission pending?) acp_permission -> acp_turn ... -> END

Node writes are discarded when a node interrupts. ``acp_turn`` therefore commits
the transcript at every permission boundary, and only ``acp_permission`` interrupts.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from agent.modules.acp import (
    ACP_LIVE_EVENT,
    ACP_LIVE_KWARG,
    STOP_TURN_OPTION_ID,
    AcpError,
    AcpNotInstalled,
    AcpTurn,
    PendingHandoff,
    PendingToolPermission,
    ToolOutput,
    TurnRequest,
    describe_failure,
    get_acp_service,
    tool_output,
)
from agent.modules.browser import BROWSER_HANDOFF_WAIT_KEY, BrowserHandoffResume, abandon_thread_handoffs
from agent.modules.tools import ToolResolver, is_browser_tool
from agent.modules.tools import coding_message_for_model
from agent.modules.tools import AcpPermissionResume, PermissionResume
from agent.modules.tools import RunTools
from agent.modules.tools import get_thread_id
from agent.modules.tools import get_permissions, offered_decision
from agent.modules.workflows.checkpoint import get_checkpointer
from agent.modules.workflows.constants import ACP_AGENT_GRAPH_TYPE
from agent.modules.workflows.nodes.tool import tool_node
from agent.modules.workflows.prompt_builders import prompt_tool_names, resolve_prompt_variables, with_browser_reporting_rules
from agent.modules.workflows.registry import GraphRegistry
from agent.modules.workflows.run_config import WorkflowContext
from agent.modules.workflows.state.acp import AcpState

logger = logging.getLogger(__name__)

TURN_LOST_NOTICE = (
    "This agent turn was interrupted by a restart and cannot continue. "
    "Any actions it already took were not undone. Send your message again to continue."
)
REMOTE_WORKSPACE_NOTICE = "ACP agents can only run in a local workspace. Switch this conversation to a local workspace first."


def _notice_message(turn_id: str, label: str, text: str) -> AIMessage:
    return AIMessage(
        content=text,
        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{turn_id}:{label}")),
        additional_kwargs={ACP_LIVE_KWARG: True},
    )


def _emit(writer: Any, event: dict[str, Any]) -> None:
    writer({"type": ACP_LIVE_EVENT, "event": event})


def _emit_notice(writer: Any, text: str) -> None:
    _emit(writer, {"type": "message", "content": text})
    _emit(writer, {"type": "final", "content": text, "already_streamed": True})


def _end_with_notice(writer: Any, turn_id: str, label: str, text: str, queue_turn=None) -> dict[str, Any]:
    if queue_turn is not None:
        queue_turn.failed = True
    _emit_notice(writer, text)
    return {"messages": [_notice_message(turn_id, label, text)], "acp_pending": False}


def _last_human_message(state: AcpState) -> HumanMessage | None:
    return next((message for message in reversed(state["messages"]) if isinstance(message, HumanMessage)), None)


def prompt_blocks(message: HumanMessage) -> list[dict[str, Any]]:
    """Convert a stored user message to ACP content blocks."""
    if isinstance(message.content, str):
        return [{"type": "text", "text": message.content}]
    blocks: list[dict[str, Any]] = []
    for part in message.content:
        if isinstance(part, str):
            blocks.append({"type": "text", "text": part})
        elif part.get("type") == "text":
            blocks.append({"type": "text", "text": str(part.get("text") or "")})
        elif part.get("type") == "image" and part.get("base64"):
            blocks.append({"type": "image", "data": part["base64"], "mimeType": part.get("mime_type") or "image/png"})
    return blocks


class CardToolProvider:
    """Run a card's tools through an isolated, resumable tool graph.

    Reusing the node keeps policy, tool configs, coding permissions and output
    retention identical to other agents. K41 operation approvals and browser
    handoffs wait on the turn, and ``acp_permission`` asks the user for them.
    Each call has its own in-memory checkpoint so resuming one cannot replay
    another call or the external agent's prompt.
    """

    def __init__(self, context: WorkflowContext, config: RunnableConfig, turn_id: str) -> None:
        self._context = context
        self._turn_id = turn_id
        self._can_interrupt = bool(config.get("configurable", {}).get("approval_supported"))
        # Only what tools read. The rest of a node's config belongs to that graph run.
        self._config: RunnableConfig = {
            "configurable": {
                "thread_id": get_thread_id(config),
                "approval_supported": self._can_interrupt,
                BROWSER_HANDOFF_WAIT_KEY: self._wait_for_handoff,
            },
            "metadata": dict(config.get("metadata") or {}),
        }
        self._browser_lock = asyncio.Lock()
        self._tools: RunTools | None = None

    async def _wait_for_handoff(self, payload: dict[str, Any]) -> str:
        turn = get_acp_service().turn(self._turn_id)
        return await turn.wait_for_handoff(payload) if turn is not None else "cancel"

    async def _resolve(self) -> RunTools:
        """The card's tools for this turn. tool_node still enforces policy on every call."""
        if self._tools is None:
            self._tools = await ToolResolver().resolve_for_run(
                self._context.get_agent_name(),
                workspace=self._context.get_workspace(),
                config=self._config,
                override_tool_names=self._context.get_allowed_tool_names(),
            )
        return self._tools

    async def tool_names(self, *, for_prompt: bool = False) -> frozenset[str]:
        tools = await self._resolve()
        return frozenset(
            prompt_tool_names(tools.direct, deferred=tools.deferred) if for_prompt
            else (tool.name for tool in tools.direct)
        )

    async def list_tools(self) -> list[dict[str, Any]]:
        tools = (await self._resolve()).direct
        if any(tool.name == "skill" for tool in tools):
            # The external agent only sees this description, so it needs the
            # available skill names the same way a K41 model's tool gets them.
            try:
                from agent.modules.skills import (
                    get_effective_skills_catalog_xml,
                    get_repository_skill_dir,
                )
                from agent.modules.tools import bind_tool_catalogs, build_tool_catalogs

                sections = build_tool_catalogs(
                    tools=tools,
                    agent_name=self._context.get_agent_name(),
                    catalog=None,
                    skills_catalog_xml=await get_effective_skills_catalog_xml(
                        allowed_names=self._context.get_allowed_skill_names(),
                        workspace=self._context.get_workspace(),
                        thread_id=get_thread_id(self._config) or "",
                        repository_dir=get_repository_skill_dir(),
                    ),
                )
                tools = bind_tool_catalogs(tools, sections, keep_skill=True)
            except Exception:
                logger.warning("Could not bind the skills catalog to the bridged skill tool.", exc_info=True)
        return [
            {
                "name": tool.name,
                "description": tool.description or "",
                "inputSchema": convert_to_openai_tool(tool)["function"]["parameters"],
            }
            for tool in tools
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolOutput:
        # Checked here because the node restores control tools named by a pending call.
        if name not in await self.tool_names():
            return ToolOutput(f"Tool '{name}' is not available to this agent.", is_error=True)
        target = arguments.get("tool_name") if name == "execute_tool" else name
        if target == "browser_handoff" and not self._can_interrupt:
            return ToolOutput("Nobody can take over the browser from this surface. Use a dashboard conversation.", is_error=True)
        if not isinstance(target, str) or not is_browser_tool(target):
            return await self._invoke(name, arguments)
        # One browser call at a time, as tool_node enforces for a model's batch.
        async with self._browser_lock:
            try:
                return await self._invoke(name, arguments)
            finally:
                turn = get_acp_service().turn(self._turn_id)
                if target == "browser_handoff" and turn is not None:
                    # The transcript names this call acp_other, so the dashboard cannot recognise its result.
                    turn.add_event({"type": "browser_handoff_settled"})

    async def _invoke(self, name: str, arguments: dict[str, Any]) -> ToolOutput:
        call = {"id": uuid.uuid4().hex, "name": name, "args": arguments, "type": "tool_call"}
        state = {"messages": [AIMessage(content="", id=uuid.uuid4().hex, tool_calls=[call])]}
        graph = StateGraph(MessagesState, context_schema=WorkflowContext)
        graph.add_node("tools", tool_node)
        graph.add_edge(START, "tools")
        graph.add_edge("tools", END)
        compiled = graph.compile(checkpointer=InMemorySaver())
        result = await compiled.ainvoke(state, self._config, context=self._context)
        while result.get("__interrupt__"):
            pending = result["__interrupt__"][0]
            payload = pending.value
            if not isinstance(payload, dict) or payload.get("type") != "permission_request":
                return ToolOutput("This tool requires an unsupported user interaction.", is_error=True)
            turn = get_acp_service().turn(self._turn_id)
            if turn is None or turn.done or turn.cancel_requested:
                return ToolOutput("The tool call was cancelled.", is_error=True)
            decision = await turn.wait_for_tool_permission(payload)
            if turn.done or turn.cancel_requested:
                return ToolOutput("The tool call was cancelled.", is_error=True)
            approval = PermissionResume(action="permission", request_id=payload["request_id"], decision=decision)
            get_permissions().record_reply(turn.thread_id, payload, approval, message_id=state["messages"][0].id)
            result = await compiled.ainvoke(Command(resume={pending.id: approval.model_dump()}),
                                            self._config, context=self._context)
        message = coding_message_for_model(result["messages"][-1])
        display = message.artifact.get("display_content") if name == "search_tools" and isinstance(message.artifact, dict) else None
        return tool_output(message.content, is_error=message.status == "error", display_text=display)


async def acp_prepare_node(state: AcpState, config: RunnableConfig, runtime: Runtime[WorkflowContext]) -> dict[str, Any]:
    """Name this turn and end any turn the thread still has running."""
    service = get_acp_service()
    thread_id = get_thread_id(config)
    await service.supersede(thread_id)
    # A handoff left by a restart has no tool call waiting on it anymore.
    await abandon_thread_handoffs(thread_id)
    user_message = _last_human_message(state)
    message_id = user_message.id if user_message is not None else uuid.uuid4().hex
    return {
        "acp_turn_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread_id}:{message_id}")),
        "acp_boot_id": service.boot_id,
        "acp_pending": False,
    }


async def _start_turn(state: AcpState, config: RunnableConfig, runtime: Runtime[WorkflowContext], turn_id: str):
    from agent.modules.agents import get_catalog_service
    from agent.modules.prompt_variables import get_runtime_prompt_variable_values

    ctx = runtime.context
    workspace = ctx.get_workspace()
    agent_config = get_catalog_service().get_agent(ctx.get_agent_name())
    if agent_config is None or agent_config.acp is None:
        raise AcpError(f"Agent '{ctx.get_agent_name()}' has no ACP settings.")
    settings = agent_config.acp
    options = {**settings.config_options, **(ctx.acp_config_options or {})}
    source = {field: getattr(agent_config, field) for field in (
        "system_prompt", "tools", "tool_configs", "permission_mode", "tool_permissions",
    )}
    session_config_key = hashlib.sha256(json.dumps(source, sort_keys=True, default=str).encode()).hexdigest()
    from types import SimpleNamespace
    from agent.modules.tools import permissions
    from agent.modules.tools import invocation_context
    policy_context = invocation_context(SimpleNamespace(context=ctx, state=state, config=config))
    native_grants = permissions.get_permissions().granted_keys(policy_context)

    thread_id = get_thread_id(config)
    cwd_path = Path(ctx.get_working_dir()).resolve()
    # Thread workspaces are created on first use, and no K41 tool runs here to do it.
    cwd_path.mkdir(parents=True, exist_ok=True)
    cwd = str(cwd_path)
    user_message = _last_human_message(state)
    tools = CardToolProvider(ctx, config, turn_id) if agent_config.tools else None

    async def resolve_system_prompt() -> str:
        template = agent_config.system_prompt or ""
        prompt = ""
        if template.strip():
            prompt = resolve_prompt_variables(template, await get_runtime_prompt_variable_values(workspace, thread_id=thread_id))
        try:
            tool_names = await tools.tool_names(for_prompt=True) if tools else frozenset()
        except Exception:
            # The service already tells the user when the tools cannot be offered.
            tool_names = frozenset()
        return with_browser_reporting_rules(prompt, tool_names)

    # OpenCode bakes the prompt into the managed profile before its process
    # starts, so it must be resolved eagerly. Other runtimes receive the prompt
    # when a fresh session starts; keeping it lazy avoids resolving prompt
    # variables (a database read) on turns that resume an existing session.
    system_prompt = await resolve_system_prompt() if settings.agent == "opencode" else resolve_system_prompt

    return await get_acp_service().begin_turn(TurnRequest(
        turn_id=turn_id,
        thread_id=thread_id,
        agent_id=settings.agent,
        native_tools=settings.tools,
        cwd=cwd,
        blocks=prompt_blocks(user_message) if user_message is not None else [],
        session_id=str(state.get("acp_session_id") or ""),
        session_cwd=str(state.get("acp_session_cwd") or ""),
        session_runtime_key=str(state.get("acp_runtime_key") or ""),
        session_config_key=session_config_key,
        previous_session_config_key=str(state.get("acp_session_config_key") or ""),
        permission_context=policy_context,
        native_grants=native_grants,
        can_interrupt=bool(config.get("configurable", {}).get("approval_supported")),
        config_options=options,
        system_prompt=system_prompt,
        tools=tools,
        commit_stopped=_commit_stopped_turn,
    ))


async def _commit_stopped_turn(turn: AcpTurn) -> None:
    """Record a turn stopped during a K41 input request and release its paused graph.

    No run can do this: the input request is gone, so the dashboard has nothing
    left to answer. The graph is moved directly, the way forking moves one.
    """
    from agent.modules.agent_runtime import get_active_session_registry
    from agent.modules.workflows import get_workflow_graph, make_run_config

    graph = get_workflow_graph(ACP_AGENT_GRAPH_TYPE)
    config = make_run_config(thread_id=turn.thread_id)
    async with get_active_session_registry().wait_for_thread_mutation(turn.thread_id):
        state = await graph.aget_state(config)
        # A new message may have replaced this turn while the agent acknowledged the cancel.
        if state.values.get("acp_turn_id") == turn.turn_id and "acp_permission" in state.next:
            values = {"messages": turn.messages(notice=turn.result_notice()), "acp_pending": False}
            updated = await graph.aupdate_state(config, values, as_node="acp_turn")
            await graph.aupdate_state(updated, None, as_node=END)
    turn.committed = True


async def acp_turn_node(state: AcpState, config: RunnableConfig, runtime: Runtime[WorkflowContext]) -> dict[str, Any]:
    """Drive the turn until it ends or needs a human, then commit its transcript."""
    service = get_acp_service()
    writer = get_stream_writer()
    queue_turn = getattr(runtime.context, "chat_queue_turn", None)
    turn_id = str(state.get("acp_turn_id") or "")
    turn = service.turn(turn_id)
    if turn is None:
        if service.was_started(turn_id) or state.get("acp_boot_id") != service.boot_id:
            # The prompt may already have run, so it must not be sent again.
            await abandon_thread_handoffs(get_thread_id(config))
            return _end_with_notice(writer, turn_id, "lost", TURN_LOST_NOTICE, queue_turn)
        if runtime.context.get_workspace().backend != "local":
            return _end_with_notice(writer, turn_id, "remote", REMOTE_WORKSPACE_NOTICE, queue_turn)
        try:
            turn = await _start_turn(state, config, runtime, turn_id)
        except AcpNotInstalled as exc:
            return _end_with_notice(writer, turn_id, "setup", str(exc), queue_turn)
        except AcpError as exc:
            from agent.modules.agents import get_catalog_service

            agent = get_catalog_service().get_agent(runtime.context.get_agent_name())
            agent_id = agent.acp.agent if agent and agent.acp else ""
            return _end_with_notice(writer, turn_id, "setup", describe_failure(exc, agent_id), queue_turn)
    turn.attached = True
    try:
        while True:
            # Read before draining, so a turn seen as done has no events left behind.
            done = turn.done
            paused = not done and turn.next_pending() is not None
            for event in turn.take_events():
                _emit(writer, event)
            if done or paused:
                break
            await turn.wait_for_progress()
    except BaseException:
        # Cancelled runs were stopped or superseded. A client disconnect does not
        # reach here, because the run outlives its subscribers.
        turn.attached = False
        turn.cancel()
        raise
    update: dict[str, Any] = {
        "acp_session_id": turn.session_id,
        "acp_session_cwd": str(Path(runtime.context.get_working_dir()).resolve()),
        "acp_runtime_key": turn.runtime_key,
        "acp_session_config_key": turn.session_config_key,
    }
    if paused:
        turn.attached = False
        update.update(messages=turn.messages(), acp_pending=True)
        return update
    if queue_turn is not None and (turn.error is not None or turn.stop_reason != "end_turn"):
        queue_turn.failed = True
    notice = turn.result_notice()
    if notice:
        _emit(writer, {"type": "message", "content": notice})
    final_text = turn.final_text(notice)
    if final_text:
        _emit(writer, {"type": "final", "content": final_text, "already_streamed": True})
    update.update(messages=turn.messages(notice=notice), acp_pending=False)
    turn.committed = True
    return update


def _apply_answer(turn: AcpTurn, pending: Any, response: Any) -> bool:
    """Apply a resume value. False means the question has to be asked again."""
    if isinstance(pending, PendingToolPermission):
        try:
            permission = PermissionResume.model_validate(response)
        except ValidationError:
            return False
        if permission.request_id != pending.request_id or not offered_decision(pending.payload, permission.decision):
            return False
        return turn.answer_tool_permission(pending.request_id, permission.decision) or turn.next_pending() is None or turn.done
    if isinstance(pending, PendingHandoff):
        try:
            handoff = BrowserHandoffResume.model_validate(response)
        except ValidationError:
            return False
        if handoff.handoff_id != pending.request_id:
            return False
        turn.answer_handoff(pending.request_id, handoff.decision)
        return True
    try:
        decision = AcpPermissionResume.model_validate(response)
    except ValidationError:
        return False
    # A resume value for another request, or for an option that was not
    # offered, authorizes nothing, so the question is asked again.
    if decision.request_id != pending.request_id:
        return False
    if decision.option_id == STOP_TURN_OPTION_ID:
        turn.cancel()
        return True
    return turn.answer(pending.request_id, decision.option_id) or turn.next_pending() is None or turn.done


async def acp_permission_node(state: AcpState, config: RunnableConfig, runtime: Runtime[WorkflowContext]) -> dict[str, Any]:
    """Pause for one decision and hand it to whatever in the turn waits for it."""
    # Being here again means the person answered, which also dismisses an expired handoff.
    await abandon_thread_handoffs(get_thread_id(config), expired_only=True)
    turn = get_acp_service().turn(str(state.get("acp_turn_id") or ""))
    pending = turn.next_pending() if turn is not None else None
    if pending is None:
        # The turn ended while paused, or the server restarted. acp_turn reports it.
        return {"acp_pending": False}
    # Refresh on the graph thread before applying an answer. Reader callbacks use
    # only this immutable context snapshot and the in-memory grant index.
    from types import SimpleNamespace
    from agent.modules.tools import permissions
    from agent.modules.tools import invocation_context
    policy = invocation_context(SimpleNamespace(context=runtime.context, state=state, config=config))
    grants = permissions.get_permissions().granted_keys(policy)
    turn.update_policy(policy, grants, bool(config.get("configurable", {}).get("approval_supported")))
    provider = turn.tools.provider if turn.tools else None
    if isinstance(provider, CardToolProvider):
        provider._context = runtime.context
        provider._can_interrupt = turn.can_interrupt
        provider._config["configurable"]["approval_supported"] = turn.can_interrupt
    while not _apply_answer(turn, pending, interrupt(pending.interrupt_value())):
        pass
    return {"acp_pending": False}


def _after_turn(state: AcpState) -> str:
    return "acp_permission" if state.get("acp_pending") else END


def compile_acp_agent_graph(checkpointer):
    graph = StateGraph(AcpState, context_schema=WorkflowContext)
    graph.add_node("acp_prepare", acp_prepare_node)
    graph.add_node("acp_turn", acp_turn_node)
    graph.add_node("acp_permission", acp_permission_node)
    graph.add_edge(START, "acp_prepare")
    graph.add_edge("acp_prepare", "acp_turn")
    graph.add_conditional_edges("acp_turn", _after_turn, {"acp_permission": "acp_permission", END: END})
    graph.add_edge("acp_permission", "acp_turn")
    return graph.compile(checkpointer=checkpointer)


def build_acp_agent_graph(checkpointer=None, *, graph_name: str = ACP_AGENT_GRAPH_TYPE) -> None:
    if checkpointer is None:
        checkpointer = get_checkpointer()
    GraphRegistry.register(
        graph_name,
        compile_acp_agent_graph(checkpointer),
        description="an external coding agent connected through the Agent Client Protocol",
        routeable=False,
    )


__all__ = ["build_acp_agent_graph", "compile_acp_agent_graph", "prompt_blocks"]
