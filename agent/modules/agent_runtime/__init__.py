from agent.modules.agent_runtime.models import BackgroundTaskRecord
from agent.modules.agent_runtime import active_sessions
from agent.modules.agent_runtime.active_sessions import (
    ActiveSession,
    ActiveSessionRegistry,
    ThreadMutationConflictError,
    current_session_id_var,
    current_thread_id_var,
)


def get_active_session_registry(*args, **kwargs) -> ActiveSessionRegistry:
    return active_sessions.get_active_session_registry(*args, **kwargs)
from agent.modules.agent_runtime.runner import (
    _get_plan_resume_source_agent_name,
    _normalize_human_resume_payload,
    _validate_human_resume_payload,
    _resolve_agent_name_for_resume,
    resolve_approval_supported,
    build_run_params,
    clear_agent_session,
    get_pending_chat_requests,
    run_agent,
    run_agent_edit_stream,
    run_agent_full,
    run_agent_stream,
    track_active_session,
)
from agent.modules.agent_runtime.async_subagents import (
    SubagentExecutionRecord,
    SubagentNotificationRecord,
    SubagentTaskRecord,
    get_async_subagent_service,
    active_async_subagent_service,
)
from agent.modules.agent_runtime.async_subagents.service import AsyncSubagentService, _run_context
from agent.modules.agent_runtime.async_subagents.repository import encode, job_dict

from agent.modules.agent_runtime.background_tasks import (
    BackgroundTask,
    BackgroundTaskCompletionError,
    BackgroundTaskManager,
    MAX_COMPLETED_TASKS,
    NotifyChannel,
    TaskStatus,
    get_background_task_manager,
)
from agent.modules.agent_runtime.migrations import migrate_agent_runtime_tables
from agent.modules.agent_runtime.models import BackgroundTaskRecord
from agent.modules.agent_runtime.repository import (
    BackgroundTaskRepository,
    get_background_task_repository,
)
from agent.shared.thread_ids import SessionManager
from agent.modules.agent_runtime.chat_stream_manager import (
    ChatStreamManager,
    ChatStreamSession,
    StreamRunResult,
    get_chat_stream_manager,
    run_idle_stream,
)
from agent.modules.agent_runtime.chat_message_queue import ChatQueueConflict, ChatQueueTurn
from agent.modules.agent_runtime.protocol import (
    application_event,
    protocol_event,
    run_agent_protocol_stream,
    run_agent_edit_protocol_stream,
)
from agent.modules.agent_runtime.delegation import (
    annotate_delegation_results,
    copy_delegated_history,
    enrich_delegated_calls,
    get_subagent_history,
)

from agent.modules.agent_runtime.input_messages import (
    DEFAULT_IMAGE_PROMPT,
    MISSING_IMAGE_PROMPT,
)

__all__ = [
    "SubagentExecutionRecord",
    "SubagentNotificationRecord",
    "SubagentTaskRecord",
    "get_async_subagent_service",
    "active_async_subagent_service",
    "AsyncSubagentService",
    "_run_context",
    "_get_plan_resume_source_agent_name",
    "application_event",
    "encode",
    "job_dict",
    "_normalize_human_resume_payload",
    "_validate_human_resume_payload",
    "_resolve_agent_name_for_resume",
    "ActiveSession",
    "ActiveSessionRegistry",
    "ThreadMutationConflictError",
    "BackgroundTask",
    "BackgroundTaskCompletionError",
    "BackgroundTaskManager",
    "BackgroundTaskRecord",
    "BackgroundTaskRepository",
    "DEFAULT_IMAGE_PROMPT",
    "MAX_COMPLETED_TASKS",
    "MISSING_IMAGE_PROMPT",
    "NotifyChannel",
    "SessionManager",
    "TaskStatus",
    "resolve_approval_supported",
    "build_run_params",
    "get_pending_chat_requests",
    "clear_agent_session",
    "current_session_id_var",
    "current_thread_id_var",
    "get_active_session_registry",
    "get_background_task_manager",
    "get_background_task_repository",
    "migrate_agent_runtime_tables",
    "run_agent",
    "run_agent_edit_stream",
    "run_agent_full",
    "run_agent_stream",
    "run_agent_protocol_stream",
    "run_agent_edit_protocol_stream",
    "track_active_session",
    "ChatStreamManager",
    "ChatStreamSession",
    "StreamRunResult",
    "ChatQueueConflict",
    "ChatQueueTurn",
    "get_chat_stream_manager",
    "run_idle_stream",
    "protocol_event",
    "annotate_delegation_results",
    "copy_delegated_history",
    "enrich_delegated_calls",
    "get_subagent_history",
]
