export const API_PATHS = {
  logs: "/dashboard-api/logs",
  logContent: (source: string) => `/dashboard-api/logs/${encodeURIComponent(source)}`,
  acpAgents: "/dashboard-api/acp/agents",
  acpInstall: (agentId: string) => `/dashboard-api/acp/agents/${encodeURIComponent(agentId)}/install`,
  acpUpdate: (agentId: string) => `/dashboard-api/acp/agents/${encodeURIComponent(agentId)}/update`,
  acpAgent: (agentId: string, agentName?: string | null, cwd?: string) => {
    const query = new URLSearchParams();
    if (agentName?.trim()) query.set("agent_name", agentName.trim());
    if (cwd?.trim()) query.set("cwd", cwd.trim());
    return `/dashboard-api/acp/agents/${encodeURIComponent(agentId)}${query.size ? `?${query}` : ""}`;
  },
  browserProfiles: "/dashboard-api/browser/profiles",
  browserDefaultProfile: "/dashboard-api/browser/default-profile",
  browserTemporaryProfile: "/dashboard-api/browser/temporary-profile",
  browserProjectProfile: (projectId: number) => `/dashboard-api/browser/projects/${projectId}/profile`,
  projects: "/dashboard-api/projects",
  catalog: "/dashboard-api/catalog",
  config: "/dashboard-api/config",
  keyboardShortcuts: "/dashboard-api/keyboard-shortcuts",
  tools: "/dashboard-api/tools",
  providers: "/dashboard-api/providers",
  backends: "/dashboard-api/backends",
  scheduler: "/dashboard-api/scheduler",
  agentCards: "/dashboard-api/agents/cards",
  agentTools: "/dashboard-api/agents/tools",
  agentWorkflows: "/dashboard-api/agents/workflows",
  agentProviders: "/dashboard-api/agents/providers",
  agentMcpOptions: "/dashboard-api/agents/mcp",
  sessions: "/dashboard-api/sessions",
  sessionsEvents: "/dashboard-api/sessions/events",
  sessionsStop: "/dashboard-api/sessions/stop",
  chatHistory: "/dashboard-api/chat-history",
  navProjects: "/dashboard-api/nav-projects",
  navProjectThreads: "/dashboard-api/nav-projects/threads",
  promptVariables: "/dashboard-api/prompt-variables",
  mcpServers: "/dashboard-api/mcp/servers",
  mcpSearch: "/api/mcp/search",
  mcpInstall: "/api/mcp/install",
  mcpAgentInstallBind: (agentName: string) =>
    `/api/mcp/agents/${encodeURIComponent(agentName)}/installs`,
  mcpAgentInstallToggle: (agentName: string, installId: number) =>
    `/api/mcp/agents/${encodeURIComponent(agentName)}/installs/${encodeURIComponent(String(installId))}/toggle`,
  githubRepositories: "/dashboard-api/github/repositories",
  googleCalendar: "/dashboard-api/google-calendar",
  googleCalendarConfig: "/dashboard-api/google-calendar/config",
  googleCalendarAuthUrl: "/dashboard-api/google-calendar/auth-url",
  googleCalendarDisconnect: "/dashboard-api/google-calendar/disconnect",
  usage: "/dashboard-api/usage",
  usageWorkspaces: "/dashboard-api/usage/workspaces",
  usageThreads: "/dashboard-api/usage/threads",
  channels: "/dashboard-api/channels",
  github: "/dashboard-api/github",
  githubSync: "/dashboard-api/github/sync",
  channelsRuntime: (name: string) =>
    `/dashboard-api/channels/${encodeURIComponent(name)}/runtime`,
  channelsRuntimeStart: (name: string) =>
    `/dashboard-api/channels/${encodeURIComponent(name)}/runtime/start`,
  channelsRuntimeStop: (name: string) =>
    `/dashboard-api/channels/${encodeURIComponent(name)}/runtime/stop`,
  providersUpdateCatalog: "/dashboard-api/providers/update-catalog",
  settings: "/settings",
  settingsKey: (key: string) => `/settings/${encodeURIComponent(key)}`,
  thread: (threadId: string, checkpointId?: string, before?: number,
    options?: { view: "messages" | "actions"; limit?: number; previewToolOutputs?: boolean }) => {
    const path = `/dashboard-api/chat-history/${encodeURIComponent(threadId)}`;
    const query = new URLSearchParams();
    if (checkpointId) query.set("checkpoint_id", checkpointId);
    if (before !== undefined) query.set("before", String(before));
    if (options) query.set("view", options.view);
    if (options?.limit !== undefined) query.set("limit", String(options.limit));
    if (options?.previewToolOutputs) query.set("tool_output", "preview");
    return query.size ? `${path}?${query}` : path;
  },
  taskCancel: (taskId: string) => `/tasks/${encodeURIComponent(taskId)}/cancel`,
  schedulerJob: (jobId: string) => `/scheduler/jobs/${encodeURIComponent(jobId)}`,
  schedulerJobAction: (jobId: string, action: "run" | "pause" | "resume") =>
    `/scheduler/jobs/${encodeURIComponent(jobId)}/${action}`,
  schedulerJobs: "/scheduler/jobs",
  schedulerRun: (runId: string, action?: "resume" | "cancel") =>
    `/scheduler/runs/${encodeURIComponent(runId)}${action ? `/${action}` : ""}`,
  schedulerRuns: (params: { jobId?: string; limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.jobId) query.set("job_id", params.jobId);
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    const suffix = query.toString();
    return suffix ? `/scheduler/runs?${suffix}` : "/scheduler/runs";
  },
  promptVariableItem: (name: string) => `/prompt-variables/${encodeURIComponent(name)}`,
  promptVariablesResource: "/prompt-variables",
  provider: (name: string) => `/dashboard-api/providers/${encodeURIComponent(name)}`,
  providerModels: "/providers/models",
  chatEvents: "/v2/api/chat/events",
  chatEventsReconnect: "/v2/api/chat/events/reconnect",
  chatEventsEdit: "/v2/api/chat/events/edit",
  chatMessageQueue: (threadId: string) => `/v2/api/chat/${encodeURIComponent(threadId)}/message-queue`,
  chatStream: "/api/chat/stream",
  chatStreamRun: "/api/chat/stream/run",
  backgroundTaskStream: (threadId: string) =>
    `/dashboard-api/background-task-events?thread_id=${encodeURIComponent(threadId)}`,
  mcpServer: (name: string) => `/dashboard-api/mcp/servers/${encodeURIComponent(name)}`,
  githubRepository: (bindingId: number) =>
    `/dashboard-api/github/repositories/${encodeURIComponent(String(bindingId))}`,
  githubRepositoryActivity: (bindingId: number) =>
    `/dashboard-api/github/repositories/${encodeURIComponent(String(bindingId))}/activity`,
  workspaceDefault: "/dashboard-api/workspace/default",
  workspaceResolve: "/dashboard-api/workspace/resolve",
  workspaceTree: "/dashboard-api/workspace/tree",
  workspaceChanges: "/dashboard-api/workspace/changes",
  workspaceDiff: "/dashboard-api/workspace/diff",
  workspaceFile: "/dashboard-api/workspace/file",
  workspaceBrowse: "/dashboard-api/workspace/browse",
  workspaceCreate: "/dashboard-api/workspace/create",
  workspaceTest: "/dashboard-api/workspace/test",
  workspaceRename: "/dashboard-api/workspace/rename",
  workspaceDelete: "/dashboard-api/workspace/delete",
  sandboxes: "/dashboard-api/sandboxes",
  sandbox: (backend: string, sandboxId: string) =>
    `/dashboard-api/sandboxes/${encodeURIComponent(backend)}/${encodeURIComponent(sandboxId)}`,
  sandboxStop: (backend: string, sandboxId: string) =>
    `/dashboard-api/sandboxes/${encodeURIComponent(backend)}/${encodeURIComponent(sandboxId)}/stop`,
  sandboxArchive: (backend: string, sandboxId: string) =>
    `/dashboard-api/sandboxes/${encodeURIComponent(backend)}/${encodeURIComponent(sandboxId)}/archive`,
  agentsCards: "/agents/cards",
  agentCard: (name: string) => `/agents/cards/${encodeURIComponent(name)}`,
  agentCardClone: (name: string) => `/agents/cards/${encodeURIComponent(name)}/clone`,
  agentsReload: "/agents/reload",
  serviceStart: (name: string) => `/services/${encodeURIComponent(name)}/start`,
  serviceStop: (name: string) => `/services/${encodeURIComponent(name)}/stop`,
  serviceTest: (name: string) => `/services/${encodeURIComponent(name)}/test`,
  channelPair: "/channels/pair",
  channelIdentity: (id: number) => `/channels/identities/${encodeURIComponent(String(id))}`,
} as const;

export const SSE_URLS = {
  sessions: "/dashboard-api/sessions/events",
} as const;
