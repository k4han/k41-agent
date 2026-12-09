export const STREAM_EVENTS = {
  ASYNC_WAKEUP: "async_wakeup",
  THREAD_CREATED: "thread_created",
  THREAD_TITLE: "thread_title",
  CONTEXT_USAGE: "context_usage",
  MESSAGE: "message",
  FINAL: "final",
  THINKING: "thinking",
  TOOL_CALL: "tool_call",
  TOOL_RESULT: "tool_result",
  PLAN_REVIEW: "plan_review",
  USER_INPUT_REQUEST: "user_input_request",
  ERROR: "error",
} as const;

export const STREAM_ERROR_CODES = {
  EXECUTION_STOPPED: "execution_stopped",
  EXECUTION_INCOMPLETE: "execution_incomplete",
} as const;

export const SESSION_EVENTS = {
  SCHEDULER_RUN_UPDATED: "scheduler_run_updated",
  SUBAGENT_TASK_UPDATED: "subagent_task_updated",
  BROWSER_SESSION_CHANGED: "browser_session_changed",
  COMPUTER_SESSION_CHANGED: "computer_session_changed",
  TERMINAL_SESSIONS_CHANGED: "terminal_sessions_changed",
  WORKSPACE_FILES_CHANGED: "workspace_files_changed",
  SNAPSHOT: "snapshot",
  SESSION_STARTED: "session_started",
  SESSION_STOPPED: "session_stopped",
  SESSION_UPDATED: "session_updated",
  WORKSPACE_RUNTIME_CHANGED: "workspace_runtime_changed",
} as const;

export const BACKGROUND_TASK_EVENTS = {
  SNAPSHOT: "snapshot",
  DONE: "done",
  HEARTBEAT: "heartbeat",
} as const;

export const CUSTOM_DOM_EVENTS = {
  SCHEDULER_RUN_UPDATED: "k41:scheduler-run-updated",
  SUBAGENT_TASK_UPDATED: "k41:subagent-task-updated",
  BROWSER_SESSION_CHANGED: "k41:browser-session-changed",
  COMPUTER_SESSION_CHANGED: "k41:computer-session-changed",
  TERMINAL_SESSIONS_CHANGED: "k41:terminal-sessions-changed",
  SESSIONS_RECONNECTED: "k41:sessions-reconnected",
  WORKSPACE_FILES_CHANGED: "k41:workspace-files-changed",
  SESSION_STARTED: "k41:session-started",
  SESSION_STOPPED: "k41:session-stopped",
  SESSION_UPDATED: "k41:session-updated",
  THREAD_START_RUNNING: "k41:thread-start-running",
  THREAD_STOP_RUNNING: "k41:thread-stop-running",
  THREAD_AGENT_UPDATED: "k41:thread-agent-updated",
  THREAD_TITLE_UPDATED: "k41:thread-title-updated",
  THREAD_EXTERNAL_ABORT: "k41:thread-external-abort",
  THREADS_CHANGED: "k41:threads-changed",
  PROJECTS_CHANGED: "k41:projects-changed",
  WORKSPACE_CHANGED: "k41:workspace-changed",
  WORKSPACE_RUNTIME_CHANGED: "k41:workspace-runtime-changed",
  TASKS_CHANGED: "k41:tasks-changed",
  TRANSCRIPT_TOOL_TOGGLE: "k41:transcript-tool-toggle",
  SHOW_THINKING_CHANGED: "k41:show-thinking-changed",
  OPEN_MOBILE_NAV: "k41:open-mobile-nav",
} as const;
