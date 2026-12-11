import logging
from agent.modules.workflows.message_history import normalize_messages_for_chat_model
from agent.shared.thread_ids import resolve_thread_id
from typing import Any

from agent.modules.workflows.run_config import (
    DEFAULT_CONTEXT_COMPACT_THRESHOLD,
    DEFAULT_WORKING_DIR,
    make_context as make_run_context,
    make_config as make_run_config,
)
from agent.modules.workflows.thread_graph import (
    checkpoint_workflow,
    graph_family_for,
    graph_name_for_thread,
    thread_graph_family,
    thread_is_acp,
)
from agent.modules.workflows.constants import (
    ACP_AGENT_GRAPH_TYPE,
    GRAPH_FAMILY_ACP,
    REACT_AGENT_GRAPH_TYPE,
    ROUTER_GRAPH_TYPE,
)
from agent.modules.workflows.checkpoint.queries import (
    find_delegation_checkpoint,
    get_checkpoint_stats_batch,
    list_checkpoint_summaries,
    list_root_checkpoint_links,
    read_root_checkpoint_id,
    read_root_checkpoint_messages,
)
from agent.modules.workflows.prompt_builders import (
    build_llm_system_prompt,
    get_system_default_variables,
    replace_known_prompt_placeholders,
    resolve_prompt_variables,
)
from agent.modules.workflows.message_history import project_workspace_command, remember_workspace_command


logger = logging.getLogger(__name__)


def register_builtin_workflows() -> None:
    from agent.modules.workflows.register_builtin_workflows import (
        register_builtin_workflows as _register_builtin_workflows,
    )

    _register_builtin_workflows()


def get_workflow_graph(name: str):
    from agent.modules.workflows.registry import GraphRegistry

    return GraphRegistry.get(name)


def list_registered_workflows() -> list[str]:
    from agent.modules.workflows.registry import GraphRegistry

    return list(GraphRegistry.all().keys())


async def initialize_checkpointer(container=None) -> Any:
    from agent.modules.workflows.checkpoint.store import (
        initialize_checkpointer as _initialize_checkpointer,
    )

    return await _initialize_checkpointer(container=container)


async def close_checkpointer(container=None) -> None:
    from agent.modules.workflows.checkpoint.store import (
        close_checkpointer as _close_checkpointer,
    )

    await _close_checkpointer(container=container)


async def estimate_thread_prompt_breakdown(thread_id: str, *, agent_name: str, state: dict) -> dict[str, int]:
    from agent.modules.workflows.prompt_builders import (
        estimate_thread_prompt_breakdown as _estimate,
    )

    return await _estimate(thread_id, agent_name=agent_name, state=state)


def get_checkpointer():
    from agent.modules.workflows.checkpoint import get_checkpointer as _get_checkpointer

    return _get_checkpointer()


async def delete_workflow_thread(thread_id: str) -> None:
    thread_id = resolve_thread_id(thread_id)
    from agent.modules.agent_runtime import get_active_session_registry
    from agent.modules.workflows.checkpoint.store import get_checkpointer

    checkpointer = get_checkpointer()
    if checkpointer is not None:
        async with get_active_session_registry().wait_for_thread_mutation(thread_id):
            await checkpointer.adelete_thread(thread_id)


def _checkpoint_tuple_thread_id(checkpoint_tuple: object) -> str:
    tuple_config = getattr(checkpoint_tuple, "config", {}) or {}
    if not isinstance(tuple_config, dict):
        return ""

    configurable = tuple_config.get("configurable", {})
    if not isinstance(configurable, dict):
        return ""

    return str(configurable.get("thread_id", "") or "")


async def _release_thread_machines(thread_id: str) -> None:
    """Detach auxiliary machines of a deleted conversation; they are never deleted silently."""
    if ":sub:" in thread_id:
        return
    try:
        from agent.modules.workspaces import release_thread_resources

        released = await release_thread_resources(thread_id)
    except Exception as exc:
        logger.warning("Failed to release auxiliary machines of thread %s: %s", thread_id, exc)
        return
    machines = [record.locator for record in released if record.kind == "machine"]
    if machines:
        logger.warning("Deleted thread %s left auxiliary machines %s; remove them from the Sandboxes page.",
                       thread_id, ", ".join(machines))


async def _list_workflow_child_thread_ids(checkpointer: object, thread_id: str) -> set[str]:
    from agent.modules.workflows.checkpoint.queries import list_checkpoint_child_thread_ids

    thread_id = resolve_thread_id(thread_id)
    indexed_ids = await list_checkpoint_child_thread_ids(checkpointer, thread_id)
    if indexed_ids is not None:
        return indexed_ids
    child_prefix = f"{thread_id}:sub:"
    child_thread_ids: set[str] = set()
    alist = getattr(checkpointer, "alist", None)
    if not callable(alist):
        logger.warning("Cannot list child workflow threads: checkpointer has no alist API.")
        return child_thread_ids

    async for checkpoint_tuple in alist(None):
        child_thread_id = _checkpoint_tuple_thread_id(checkpoint_tuple)
        if child_thread_id.startswith(child_prefix):
            child_thread_ids.add(child_thread_id)

    return child_thread_ids


async def delete_workflow_thread_tree(thread_id: str) -> None:
    thread_id = resolve_thread_id(thread_id)
    from agent.modules.agent_runtime import get_active_session_registry, get_chat_stream_manager

    await get_chat_stream_manager().discard_message_queue(thread_id)
    async with get_active_session_registry().wait_for_thread_mutation(thread_id):
        await _delete_workflow_thread_tree_reserved(thread_id)


async def _delete_workflow_thread_tree_reserved(thread_id: str) -> None:
    from agent.modules.acp import peek_acp_service
    from agent.modules.agent_runtime import get_active_session_registry
    from agent.modules.browser import delete_thread_browsers
    from agent.modules.tools import clear_conversation_storage
    from agent.modules.workflows.checkpoint.store import get_checkpointer
    from agent.modules.agent_runtime import active_async_subagent_service

    subagents = active_async_subagent_service()
    async_child_ids = []
    if subagents is not None:
        async_child_ids = await subagents.repository.child_thread_ids(thread_id)
        await subagents.cancel_tree(thread_id, delete=True)

    acp_service = peek_acp_service()
    if acp_service is not None:
        acp_service.forget_thread(thread_id)
    await delete_thread_browsers(thread_id)
    await _release_thread_machines(thread_id)
    await clear_conversation_storage(thread_id)
    checkpointer = get_checkpointer()
    thread_ids = {thread_id, *async_child_ids}
    try:
        thread_ids.update(await _list_workflow_child_thread_ids(checkpointer, thread_id))
    except Exception as exc:
        logger.warning(
            "Failed to list child workflow threads for %s: %s",
            thread_id,
            exc,
        )

    parent_error: Exception | None = None
    for target_thread_id in sorted(thread_ids, key=lambda value: (value == thread_id, value)):
        try:
            if target_thread_id == thread_id:
                await checkpointer.adelete_thread(target_thread_id)
            else:
                async with get_active_session_registry().wait_for_thread_mutation(target_thread_id):
                    await checkpointer.adelete_thread(target_thread_id)
        except Exception as exc:
            logger.warning(
                "Failed to delete workflow thread %s: %s",
                target_thread_id,
                exc,
            )
            if target_thread_id == thread_id:
                parent_error = exc

    if parent_error is not None:
        raise parent_error


__all__ = [
    "DEFAULT_CONTEXT_COMPACT_THRESHOLD",
    "normalize_messages_for_chat_model",
    "DEFAULT_WORKING_DIR",
    "delete_workflow_thread",
    "delete_workflow_thread_tree",
    "ACP_AGENT_GRAPH_TYPE",
    "GRAPH_FAMILY_ACP",
    "graph_family_for",
    "thread_graph_family",
    "get_workflow_graph",
    "graph_name_for_thread",
    "checkpoint_workflow",
    "thread_is_acp",
    "initialize_checkpointer",
    "get_checkpointer",
    "find_delegation_checkpoint",
    "get_checkpoint_stats_batch",
    "list_checkpoint_summaries",
    "list_root_checkpoint_links",
    "read_root_checkpoint_id",
    "read_root_checkpoint_messages",
    "list_registered_workflows",
    "make_run_context",
    "make_run_config",
    "register_builtin_workflows",
    "close_checkpointer",
    "REACT_AGENT_GRAPH_TYPE",
    "ROUTER_GRAPH_TYPE",
    "build_llm_system_prompt",
    "estimate_thread_prompt_breakdown",
    "get_system_default_variables",
    "replace_known_prompt_placeholders",
    "resolve_prompt_variables",
    "project_workspace_command",
    "remember_workspace_command",
]
