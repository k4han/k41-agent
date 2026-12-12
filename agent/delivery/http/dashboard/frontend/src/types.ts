import type { PermissionMode } from "@/lib/permissionMode";
import type { ThreadSummary } from "@/lib/chatThreads";

export type ServiceStatus = {
  name: string;
  status: string;
  error: string | null;
};

export type SystemHealth = {
  status: "healthy" | "degraded" | "down";
  uptime_seconds: number;
  uptime_display: string;
  started_at: string | null;
  version: string;
};

export type SystemVersionInfo = {
  current_version: string;
  latest_version: string;
  has_update: boolean;
  release_name: string;
  release_notes: string;
  release_url: string;
  published_at: string | null;
  is_managed_install: boolean;
  install_type: "managed" | "development";
  last_checked_at: string;
  error?: string | null;
};

export type HomeCounters = {
  channels: { total: number; running: number; error: number };
  agents: number;
  tasks: { total: number; active: number; failed: number };
  scheduler: { total: number; upcoming: number };
  sessions_active: number;
  providers: { total: number; ready: number };
  mcp_servers: { total: number; connected: number };
};

export type ProviderHealth = {
  name: string;
  type: string;
  enabled: boolean;
  ready: boolean;
  has_api_key: boolean;
  default_model: string;
  model_count: number;
};

export type UpcomingJob = {
  id: string;
  task: string;
  platform: string;
  user_id: string;
  trigger_type: string;
  trigger_args: Record<string, unknown>;
  next_run_time: string | null;
  paused: boolean;
};

export type OnboardingState = {
  show_checklist: boolean;
  needs_provider: boolean;
  needs_channel: boolean;
  needs_agent: boolean;
};

export type HomePayload = {
  services: ServiceStatus[];
  system: SystemHealth;
  counters: HomeCounters;
  recent: {
    tasks: BackgroundTask[];
    threads: ThreadSummary[];
    upcoming_jobs: UpcomingJob[];
  };
  active_sessions: ActiveSession[];
  providers_health: ProviderHealth[];
  scheduler_timezone: string;
  onboarding: OnboardingState;
};

export type Identity = {
  id: number | null;
  user_id: number | null;
  platform: string;
  external_id: string;
  created_at: string | null;
  updated_at: string | null;
};

export type ModelOption = {
  id: string;
  label: string;
  source: string;
  context_window?: number;
  input_types?: string[] | null;
  output_types?: string[] | null;
  reasoning_effort_levels?: string[] | null;
  reasoning_effort_default?: string | null;
};

export type ModelCatalog = {
  provider: string;
  provider_type: string;
  default_model: string;
  can_list_models: boolean;
  models: ModelOption[];
  error: string | null;
};

export type AcpAgentSettings = {
  agent: "antigravity-cli" | "opencode";
  tools?: string[] | null;
  config_options: Record<string, string>;
};

export type AcpTool = {
  name: string;
  description: string;
  always_enabled: boolean;
  // Whether tools=null (no explicit selection) enables this tool. Differs per
  // runtime: AGY enables everything, OpenCode only its default subset.
  default_enabled?: boolean;
};

export type AgentCard = {
  name: string;
  display_name: string;
  description: string;
  graph_type: string;
  provider: string;
  model: string;
  reasoning_effort?: string | null;
  permission_mode?: PermissionMode | null;
  tool_permissions?: { action?: string; resource?: string; effect: "allow" | "ask" | "deny" }[] | null;
  tools: string[];
  tool_configs?: Record<string, Record<string, unknown>>;
  sub_agents: string[] | null;
  plan_approval_targets: string[];
  internal: boolean;
  context_compact_threshold: number;
  system_prompt: string;
  acp?: AcpAgentSettings | null;
  source: "builtin" | "user";
  path: string;
  editable: boolean;
  overrides_builtin: boolean;
  valid: boolean;
  error: string;
};

export type AgentConfig = {
  name: string;
  display_name: string;
  description: string;
  graph_type: string;
  provider: string;
  model: string;
  reasoning_effort?: string | null;
  permission_mode?: PermissionMode | null;
  tools: string[];
  tool_configs?: Record<string, Record<string, unknown>>;
  sub_agents: string[] | null;
  plan_approval_targets: string[];
  internal: boolean;
  context_compact_threshold: number;
  system_prompt: string;
};

export type ToolGroup = {
  category: string;
  tools: string[];
};

export type ToolConfigField = {
  name: string;
  input_type: "text" | "number" | "boolean" | "password" | "select";
  label: string;
  description: string;
  default: unknown;
  required: boolean;
  options: string[];
  secret: boolean;
  min?: number;
  max?: number;
  step?: number;
  show_when?: Record<string, string[]>;
};

export type WebConnection = {
  name: string;
  type: string;
  fields: Record<string, string>;
  has_api_key: boolean;
  configured: boolean;
  is_default: boolean;
  capabilities: string[];
  sources: Record<string, string>;
};

export type WebConnectionsPayload = {
  connections: WebConnection[];
  defaults: Record<string, string>;
  services: Array<{ type: string; label: string; fields: string[]; capabilities: string[] }>;
};

export type DecisionProvidersPayload = {
  providers: Array<{
    name: string;
    type: string;
    fields: Record<string, string | number>;
    configured: boolean;
    is_default: boolean;
    has_api_token: boolean;
    stored_secrets?: Record<string, boolean>;
  }>;
  default_provider: string;
  services: Array<{
    type: string;
    label: string;
    fields: Array<{ name: string; label: string; input_type: string; required?: boolean; default?: string | number; min?: number; step?: number }>;
  }>;
};

export type ToolConfigSchema = {
  fields: ToolConfigField[];
  default_config: Record<string, unknown>;
};

export type SkillInfo = {
  name: string;
  description: string;
  path: string;
  skill_file?: string;
  license?: string | null;
  compatibility?: string | null;
  metadata?: Record<string, string>;
  allowed_tools?: string[];
  resources?: string[];
  content?: string;
};

export type SkillsPayload = {
  skills_root: string;
  settings: Record<string, SettingInfo>;
  settings_sources: Record<string, SourceValue[]>;
  skills: SkillInfo[];
};

export type AgentCardsPayload = {
  cards: AgentCard[];
  agent_names: string[];
};

export type AgentToolsPayload = {
  web_connections?: WebConnectionsPayload;
  tool_config_sources?: Record<string, Record<string, string>>;
  tools: string[];
  tool_groups?: ToolGroup[];
  tool_descriptions?: Record<string, string>;
  acp_unavailable_tools?: string[];
  acp_tools?: AcpTool[];
  acp_opencode_tools?: AcpTool[];
  tool_config_schemas?: Record<string, ToolConfigSchema>;
  tool_config_effective?: Record<string, Record<string, unknown>>;
};

export type AgentWorkflowsPayload = {
  workflows: string[];
};

export type AgentProviderOptionsPayload = {
  provider_names: string[];
  default_provider: string;
  default_model: string;
  model_catalogs: ModelCatalog[];
  model_catalog_error: string;
};

export type AgentMcpOptionsPayload = {
  mcp_server_options?: string[];
  mcp_tools?: Record<string, string[]>;
  mcp_installs?: Record<string, AgentMcpInstall[]>;
};

export type AgentsPayload = AgentCardsPayload
  & AgentToolsPayload
  & AgentWorkflowsPayload
  & AgentProviderOptionsPayload
  & AgentMcpOptionsPayload;

export type AgentChatPayload = AgentCardsPayload & AgentProviderOptionsPayload;

export type PromptVariable = {
  name: string;
  value: string;
  placeholder: string;
  created_at: string | null;
  updated_at: string | null;
  is_system?: boolean;
};

export type PromptVariablesPayload = {
  variables: PromptVariable[];
};

export type WorkspaceBackendKey = "local" | "daytona" | "modal" | "instabox";

export function isSandboxBackend(backend: string): boolean {
  return backend !== "local";
}

export type WorkspaceExecutionRef = {
  backend: WorkspaceBackendKey;
  locator: string;
  label: string;
  metadata: Record<string, unknown>;
};

export type WorkspaceRef = WorkspaceExecutionRef;

export type WorkspaceScope = {
  key: string;
  kind: "github" | "local" | "sandbox" | string;
  label: string;
  metadata: Record<string, unknown>;
};

export type WorkspaceBinding = {
  scope: WorkspaceScope;
  execution: WorkspaceExecutionRef;
  project_id?: number | null;
  project_workspace_id?: number | null;
  runtime_generation?: number | null;
};

export type ProjectPersistence = {
  status: "clean" | "dirty" | "error";
  revision: string | null;
  last_saved_at: string | null;
  last_error: string;
  blocked_for_writes: boolean;
};

export type ProjectWorkspaceSummary = {
  sync_policy?: "manual_apply" | "mirror_strict";
  host_mirror?: WorkspaceHostMirrorState | null;
  id: number;
  kind: "shared" | "session" | "github_task" | "legacy";
  source: WorkspaceRef;
  runtime: WorkspaceRuntimeSummary;
  persistence: ProjectPersistence;
  name?: string;
  local_link?: ProjectLocalLink | null;
};

export type ProjectLocalLink = {
  path: string;
  revision: string | null;
  status: "active" | "baseline_missing" | "applied" | "pending";
};

export type WorkspaceHostMirrorState = {
  sync_policy?: "manual_apply" | "mirror_strict";
  backend_status?: string | null;
  path: string;
  status: "pending" | "syncing" | "synced" | "conflict" | "error";
  revision: string | null;
  remote_revision: string | null;
  generation: number | string;
  last_synced_at: string | null;
  last_error: string;
  conflicts: string[];
  resolution_token: string | null;
};

export type ProjectLocalSyncPreview = {
  path: string;
  revision: string;
  preview_token: string;
  changes: { path: string; action: "add" | "update" | "delete" }[];
  conflicts: string[];
  applied: boolean;
};

export type WorkspaceRuntimeTransition = {
  operation_id: string;
  phase: "saving" | "provisioning" | "restoring" | "verifying" | "activating" | "completed" | "failed" | "allocation_unknown";
  target_backend: WorkspaceBackendKey;
  revision?: string | null;
  error?: string;
  cleanup_error?: string;
  started_at?: string;
  updated_at?: string;
};

export type WorkspaceRuntimeDecision = {
  reason: string;
  backend: WorkspaceBackendKey;
  label?: string;
  revision?: string | null;
};

export type WorkspaceRuntimeSummary = {
  status: string;
  generation: number;
  transition?: WorkspaceRuntimeTransition | null;
  decision?: WorkspaceRuntimeDecision | null;
};

export type ThreadRuntimePayload = {
  transition?: WorkspaceRuntimeTransition | null;
  sync_policy?: "manual_apply" | "mirror_strict";
  host_mirror?: WorkspaceHostMirrorState | null;
  workspace: WorkspaceBinding | null;
  runtime: WorkspaceRuntimeSummary | null;
  kind?: "shared" | "session" | "github_task" | "legacy";
  transition_workspace_id?: number | null;
  workspace_name?: string;
  persistence?: ProjectPersistence;
  local_link?: ProjectLocalLink | null;
};

export type ProjectSummary = {
  sync_policy?: "manual_apply" | "mirror_strict";
  host_mirror?: WorkspaceHostMirrorState | null;
  id: number;
  key: string;
  label: string;
  status: "active" | "archived" | "removed";
  is_pinned: boolean;
  workspace: WorkspaceBinding;
  migration_status?: string;
  workspaces?: ProjectWorkspaceSummary[];
  runtime?: WorkspaceRuntimeSummary;
  persistence?: ProjectPersistence;
  workspace_name?: string;
  local_link?: ProjectLocalLink | null;
  created_at: string;
  updated_at: string;
};

export type ProjectsPayload = {
  projects: ProjectSummary[];
  has_more: boolean;
  next_cursor: string | null;
};

export type BackgroundTask = {
  task_id: string;
  request: string;
  agent_name: string;
  workspace: WorkspaceBinding | null;
  status: string;
  result: string;
  error: string;
  created_at: number;
  started_at: number | null;
  completed_at: number | null;
  elapsed_seconds: number;
  elapsed_display: string;
  thread_id: string;
  thread_deleted: boolean;
  notify_channel: {
    platform: string;
    external_id: string;
    channel_id: string;
  } | null;
};

export type ActiveSession = {
  thread_id: string;
  session_id: string;
  platform: string;
  user_id: string;
  channel_id: string;
  agent_name: string;
  started_at: number;
  elapsed_seconds: number;
  elapsed_display: string;
  current_step: string;
  tools_called: string[];
};

export type SchedulerJob = {
  id: string;
  task: string;
  platform: string;
  user_id: string;
  project_id: number | null;
  trigger_type: string;
  trigger_args: Record<string, unknown>;
  next_run_time: string | null;
  paused: boolean;
};

export type SchedulerExecutor = {
  agent_name: string;
  provider: string;
  model: string;
  configured: string;
  error: string;
};

export type SchedulerRunModel = {
  provider: string;
  model: string;
  calls: number;
  total_tokens: number;
};

export type SchedulerRun = {
  run_id: string;
  job_id: string;
  task: string;
  platform: string;
  user_id: string;
  trigger_source: "schedule" | "manual" | string;
  status: "running" | "completed" | "failed" | "interrupted" | string;
  thread_id: string;
  agent_name: string;
  provider: string;
  model: string;
  response: string;
  error: string;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  models_used: SchedulerRunModel[];
  total_tokens: number;
};

export type SchedulerRunsPayload = {
  runs: SchedulerRun[];
  total: number;
  limit: number;
  offset: number;
};

export type SettingInfo = {
  key: string;
  value: unknown;
  source: string;
  input_type: string;
  description: string;
  category: string;
  label: string;
  min?: number;
  max?: number;
  step?: number;
  options?: Array<string | { value: string; label: string }>;
  default?: unknown;
  required?: boolean;
  restart_required?: boolean;
};

export type SourceValue = {
  key: string;
  value: unknown;
  source: string;
};

export type ChatGPTSession = {
  connected: boolean;
  sharing: boolean;
  email: string;
  usage_url?: string;
};

export type CopilotSession = {
  connected: boolean;
  enterprise_url: string;
  api_endpoint: string;
  login: string;
};

export type ProviderRow = {
  name: string;
  catalog_id?: string;
  chatgpt_session?: ChatGPTSession;
  copilot_session?: CopilotSession;
  fields: Record<string, { key: string; info: SettingInfo }>;
  type: string;
  type_label: string;
  requires_base_url: boolean;
  enabled: boolean;
  is_default: boolean;
  ready: boolean;
  can_delete: boolean;
  delete_block_reason: string;
  can_set_default: boolean;
  default_block_reason: string;
};

export type ProviderTypeOption = {
  value: string;
  label: string;
  description: string;
  requires_base_url: boolean;
};

export type ChannelCatalogSection = {
  id: string;
  title: string;
  subtitle?: string;
  default_collapsed?: boolean;
};

export type ChannelCatalogSetting = {
  name: string;
  key: string;
  label: string;
  description: string;
  input_type: string;
  required: boolean;
  secret: boolean;
  section: string;
  default: unknown;
  options?: string[];
};

export type ChannelCatalogItem = {
  name: string;
  title: string;
  required_env: string[];
  summary?: string;
  tagline?: string;
  capabilities?: string[];
  settings?: ChannelCatalogSetting[];
  sections?: ChannelCatalogSection[];
};

export type BackendCatalogItem = {
  name: string;
  title: string;
  summary?: string;
  capabilities?: string[];
  availability?: Record<string, unknown>;
  install_extra?: string;
  enabled: boolean;
  supports_stop?: boolean;
  supports_archive?: boolean;
  default_root?: string;
};

export type SelectOption = {
  value: string;
  label: string;
};

export type CatalogResponse = {
  provider_types: ProviderTypeOption[];
  channels: ChannelCatalogItem[];
  backends: BackendCatalogItem[];
  trigger_types: SelectOption[];
  channel_statuses: SelectOption[];
  platforms: SelectOption[];
  mcp_transports: SelectOption[];
  prompt_variable_name_pattern: string;
  system_variable_names: string[];
};

export type SettingsPayload = {
  web_connections?: WebConnectionsPayload;
  tool_config_sources?: Record<string, Record<string, string>>;
  active_nav: "config" | "providers" | "backends" | "tools" | "decisions";
  page_title: string;
  page_subtitle: string;
  settings: Record<string, SettingInfo>;
  by_category: Record<string, Record<string, SettingInfo>>;
  settings_sources: Record<string, SourceValue[]>;
  provider_rows?: ProviderRow[];
  provider_name_options?: string[];
  provider_names?: string[];
  provider_field_order?: string[];
  provider_type_options?: ProviderTypeOption[];
  providers_catalog?: Record<string, any>;
  model_catalogs?: ModelCatalog[];
  model_catalog_error?: string;
  default_provider?: string;
  default_model?: string;
  tool_config_schemas?: Record<string, ToolConfigSchema>;
  tool_config_effective?: Record<string, Record<string, unknown>>;
};

export type DecisionsPayload = SettingsPayload & {
  decision_providers: DecisionProvidersPayload;
  llm_model_options: Array<{ value: string; label: string }>;
};

export type UsageSummary = {
  event_count: number;
  known_usage_count: number;
  missing_usage_count: number;
  internal_event_count: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
};

export type UsageRow = {
  platform: string;
  user_id: string;
  channel_id: string;
  identity_label: string;
  event_count: number;
  missing_usage_count: number;
  internal_event_count: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  last_used_at: string | null;
};

export type UsageFilterOption = {
  platform: string;
  user_id: string;
  channel_id?: string;
  label: string;
};

export interface WorkspaceUsageDetail {
  key: string;
  kind: string;
  label: string;
  metadata: Record<string, unknown>;
  thread_count: number;
  event_count: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  last_used_at: string | null;
  models: {
    model: string;
    provider: string;
    total_tokens: number;
    percentage: number;
  }[];
}

export interface ThreadUsageDetail {
  thread_id: string;
  title: string;
  agent_name: string;
  thread_count?: number;
  event_count: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  last_used_at: string | null;
  models: {
    model: string;
    provider: string;
    total_tokens: number;
    percentage: number;
  }[];
}

export type UsagePayload = {
  summary: UsageSummary;
  rows: UsageRow[];
  workspaces: WorkspaceUsageDetail[];
  threads: ThreadUsageDetail[];
  view?: "all" | "users" | "workspaces" | "threads";
  display_timezone?: string;
  filters: {
    platforms: string[];
    users: UsageFilterOption[];
    channels: UsageFilterOption[];
    agents: string[];
    providers: string[];
    models: string[];
    call_kinds: string[];
  };
  pagination: {
    limit: number;
    offset: number;
    total: number;
    has_more: boolean;
    next_offset: number | null;
  };
  range: {
    start: string;
    end: string;
  };
};

export type GitHubRepositoryBinding = {
  id: number;
  repository_id: number;
  installation_id: number;
  full_name: string;
  account_login: string;
  private: boolean;
  default_branch: string;
  enabled: boolean;
  agent_name: string;
  trigger_label: string;
  mention_triggers: string[];
  notify_platform: string;
  notify_external_id: string;
  notify_channel_id: string;
  issue_label_enabled: boolean;
  issue_comment_enabled: boolean;
  pr_review_comment_enabled: boolean;
  allowed_author_associations: string[];
  close_issue_on_merge: boolean;
  repository_instructions: string;
  provider_name: string;
  model_name: string;
  context_compact_threshold: number | null;
  tool_policy_mode: "inherit" | "custom";
  allowed_tools: string[];
  allowed_skills: string[];
  branch_prefix: string;
  workspace_backend: WorkspaceBackendKey;
  last_synced_at: string | null;
  created_at: string | null;
  updated_at: string | null;
};

export type RepositoryActivity = {
  active_count: number;
  recent_count: number;
  tasks: BackgroundTask[];
};

export type GitHubPayload = {
  configured: boolean;
  enabled: boolean;
  platform_managed?: boolean;
  platform_env_status?: Record<string, boolean>;
  missing_requirements?: string[];
  app_slug: string;
  webhook_url: string;
  install_url: string;
  default_agent: string;
  trigger_label: string;
  mention_triggers: string[];
  repositories: GitHubRepositoryBinding[];
  repository_activity?: Record<string, RepositoryActivity>;
  agent_names: string[];
};

export type GitHubRepositoryDetailPayload = {
  repository: GitHubRepositoryBinding;
  activity: RepositoryActivity;
  identities: Identity[];
  agent_names: string[];
  tools: string[];
  tool_groups: ToolGroup[];
  skills: SkillInfo[];
  repository_skill_dir: string;
  provider_names: string[];
  default_provider: string;
  default_model: string;
  model_catalogs: ModelCatalog[];
  model_catalog_error: string;
};

export type McpTransport = "stdio" | "streamable_http";

export type McpRegistryInput = {
  key: string;
  label: string;
  description: string;
  required: boolean;
  secret: boolean;
  default: string;
  placeholder: string;
  source: string;
};

export type McpInstallTarget = {
  id: string;
  label: string;
  transport: McpTransport;
  registry_type: string;
  runtime_hint: string;
  command: string;
  args: string[];
  url: string;
  env_template: Record<string, string>;
  headers_template: Record<string, string>;
  required_inputs: McpRegistryInput[];
};

export type McpSearchResult = {
  registry_name: string;
  title: string;
  description: string;
  version: string;
  is_latest: boolean;
  verified: boolean;
  repository_url: string;
  website_url: string;
  install_targets: McpInstallTarget[];
  required_inputs: McpRegistryInput[];
  auth_summary: string;
};

export type McpSearchPayload = {
  servers: McpSearchResult[];
  next_cursor: string;
  count: number;
};

export type AgentMcpInstall = {
  id: number;
  install_id: number;
  agent_name: string;
  server_name: string;
  registry_name: string;
  registry_version: string;
  source_type: string;
  title: string;
  description: string;
  verified: boolean;
  transport: McpTransport;
  enabled: boolean;
  agent_enabled: boolean;
};

export type AgentMcpInstallsPayload = {
  installs: AgentMcpInstall[];
};

export type McpInstallResponse = {
  status: "installed" | "auth_required";
  install_id: number | null;
  credential_ref: string;
  redirect_url?: string;
  server_name?: string;
};

export type McpToolInfo = {
  name: string;
  prefixed_name: string;
  description: string;
};

export type McpServerStatus = {
  name: string;
  transport: McpTransport;
  enabled: boolean;
  loaded: boolean;
  tool_count: number;
  tools: McpToolInfo[];
  error: string;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
};

export type McpServersPayload = {
  servers: McpServerStatus[];
};

export type McpServerInput = {
  name: string;
  transport: McpTransport;
  command: string;
  args: string[];
  env: Record<string, string>;
  url: string;
  headers: Record<string, string>;
  enabled: boolean;
};

export type McpTestResult = {
  ok: boolean;
  error: string;
  tools: McpToolInfo[];
};

export type GoogleCalendarAccountInfo = {
  email: string;
  user_id: string;
  is_primary: boolean;
  updated_at: string | null;
};

export type GoogleCalendarPayload = {
  connected: boolean;
  email: string;
  configured: boolean;
  enabled: boolean;
  client_id: string;
  client_secret_configured: boolean;
  redirect_uri: string;
  scopes: string[];
  updated_at: string | null;
  accounts: GoogleCalendarAccountInfo[];
};

export type GoogleCalendarAuthUrlPayload = {
  url: string;
  state: string;
};

export interface ModelUsageDetail {
  model: string;
  provider: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  percentage: number;
}

export const CONTEXT_CATEGORIES = [
  "system_prompt", "system_tools", "skills", "subagents",
  "user_messages", "agent_responses", "tool_calls",
] as const;

export type ContextCategory = typeof CONTEXT_CATEGORIES[number];
export type ContextBreakdown = Record<ContextCategory, number>;

export function parseContextBreakdown(value: unknown): ContextBreakdown | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return undefined;
  const breakdown = value as Record<string, unknown>;
  if (!CONTEXT_CATEGORIES.every((key) => typeof breakdown[key] === "number"
    && Number.isSafeInteger(breakdown[key]) && (breakdown[key] as number) >= 0)) return undefined;
  return Object.fromEntries(CONTEXT_CATEGORIES.map((key) => [key, breakdown[key]])) as ContextBreakdown;
}

export interface ThreadUsagePayload {
  estimated_cost_usd?: number | null;
  cost_complete?: boolean;
  host_platform?: string;
  pool_name?: string | null;
  thread_id: string;
  total_tokens: number;
  input_tokens: number;
  output_tokens: number;
  current_context_tokens?: number;
  context_updated_at?: string | null;
  context_window?: number | null;
  reserved_tokens?: number | null;
  context_estimated?: boolean;
  has_context_usage?: boolean;
  context_breakdown?: ContextBreakdown | null;
  latest_input_tokens?: number;
  latest_cache_read_tokens?: number | null;
  latest_output_tokens?: number;
  latest_total_tokens?: number;
  latest_model?: string;
  latest_provider?: string;
  latest_used_at?: string | null;
  models: ModelUsageDetail[];
}

export interface WorkspaceUsagePayload {
  key: string;
  total_tokens: number;
  input_tokens: number;
  output_tokens: number;
  models: ModelUsageDetail[];
}

export type SandboxStatus =
  | "started"
  | "starting"
  | "stopped"
  | "paused"
  | "archived"
  | "destroyed"
  | "error"
  | "unknown";

export type SandboxBackendKey = Exclude<WorkspaceBackendKey, "local">;

export function sandboxBackendDefaultRoot(backend: SandboxBackendKey): string {
  if (backend === "modal") return "/workspace";
  if (backend === "instabox") return "/data/home/workspace";
  return "workspace";
}

export interface SandboxSummary {
  sandbox_id: string;
  backend: SandboxBackendKey;
  label: string;
  root: string;
  status: SandboxStatus;
  thread_id: string | null;
  thread_alive: boolean;
  repository_full_name: string | null;
  last_used_at: string | null;
  last_started_at: string | null;
  last_stopped_at: string | null;
  last_archived_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  on_cloud: boolean;
  is_orphan: boolean;
  metadata: Record<string, unknown>;
}

export interface SandboxListPayload {
  backend: SandboxBackendKey;
  include_all: boolean;
  count: number;
  sandboxes: SandboxSummary[];
}

export interface SandboxDeleteResult {
  status: "deleted";
  backend: SandboxBackendKey;
  sandbox_id: string;
  cloud_status: string;
  detached_threads: string[];
}

export type BrowserProfile = { profile_id: string; name: string; is_builtin?: boolean; is_default?: boolean;
  open_thread_id?: string | null; open_thread_ids?: string[]; projects?: { id: number; label: string }[] };
export type BrowserProjectProfile = {
  mode: "inherit" | "profile";
  profile_id: string | null;
  default_profile_id: string | null;
  effective_profile_id: string | null;
};
