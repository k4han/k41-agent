import "@/styles/routes/chat.css";
import "@/styles/routes/workspace.css";

import { clearProtocolRetries, handleProtocolEvent } from "@/lib/protocolStreamHandler";
import { useLocation, useNavigate, useParams, useSearchParams } from "@solidjs/router";
import {
  Menu,
  PanelRightOpen,
  X,
} from "lucide-solid";
import { batch, createEffect, createMemo, createSignal, For, lazy, on, onCleanup, onMount, Show, Suspense } from "solid-js";
import { createStore, reconcile } from "solid-js/store";

import { AppShell } from "@/components/AppShell";
import { ChatComposer } from "@/components/ChatComposer";
import { ChatActionsMenu } from "@/components/ChatActionsMenu";
import { ComposerWorkspacePicker } from "@/components/ComposerWorkspacePicker";
import { Dialog } from "@/components/Dialog";
import { ExportChatDialog } from "@/components/ExportChatDialog";
import { useShortcutAction } from "@/components/KeyboardShortcutsProvider";
import { RenameChatDialog } from "@/components/RenameChatDialog";
import { Markdown } from "@/components/Markdown";
import { ChatThreadBadges } from "@/components/ChatThreadBadges";
import { ChatTranscript } from "@/components/ChatTranscript";
import { SubagentDetails } from "@/components/SubagentDetails";
import { createTranscriptUserInputRequest, type ForkMessagePayload, type TranscriptAttachment, type TranscriptMessageActions, type TranscriptRole, type TranscriptUserInputRequest } from "@/components/Transcript";
import type { UserInputRequestSubmitPayload } from "@/components/UserInputRequestCard";
import type { WorkspaceSelectionDraft } from "@/components/WorkspaceSelector";
import { useToast } from "@/components/Toast";
import { ProjectLocalSync } from "@/components/ProjectLocalSync";
import type { TodoProgress } from "@/components/ChatTodos";
import { apiFetch, fetchWithCsrf, postJson, readError } from "@/lib/api";
import { fetchAgentChatOptions } from "@/lib/agents";
import { acpPermissionRequestId, isAcpCard, selectableAgentCards } from "@/lib/acp";
import { readChatModelPreference, writeChatModelPreference, type ChatModelPreference } from "@/lib/chatModelPreference";
import { resolveModelAndProvider } from "@/lib/modelSelection";
import {
  chatThreadHref,
  prependIndependentThreadPage,
  threadApiPath,
  threadMessageKey,
  toThreadTranscript,
} from "@/lib/chatThreads";
import type { NewChatNavigationState } from "@/lib/chatNavigation";
import type { ThreadMessagesPage, ThreadMessagesPayload, ThreadTranscriptItem } from "@/lib/chatThreads";
import { fetchEarlierThreadPage, fetchThreadForRegeneration, fetchThreadMessageActions } from "@/lib/threadHistory";
import { TOOL_OUTPUT_PREVIEW_HEADERS } from "@/lib/toolOutput";
import type { ChatExportTarget } from "@/lib/chatExport";
import {
  isNoWorkspace,
  localWorkspaceRef,
  sandboxWorkspaceRef,
  resolveWorkspaceWorkingDir,
  workspaceExecution,
} from "@/lib/workspace";
import type {
  ActiveSession,
  AgentCard,
  AgentChatPayload,
  ModelOption,
  SandboxBackendKey,
  WorkspaceRef,
  WorkspaceBinding,
  WorkspaceBackendKey,
} from "@/types";
import { isSandboxBackend } from "@/types";
import {
  persistedStreams,
  getOrCreateStreamSignals,
  cleanupStreamSignals,
  cleanupStaleStreams,
  allocItemId,
  type ChatTranscriptItem,
  type PersistedStreamSignals,
} from "@/lib/chatStreamStore";
import {
  toTranscriptAttachment,
  toPayloadAttachment,
} from "@/lib/chatAttachments";
import {
  mergeToolActivity,
  settleStreamThinking,
  readNDJSONStream,
  type StreamCallbacks,
  type AssistantIdRef,
  type StreamedRef,
  type StreamThreadIdRef,
} from "@/lib/chatStreamHandler";
import { CUSTOM_DOM_EVENTS, STREAM_ERROR_CODES } from "@/lib/eventConstants";
import { API_PATHS } from "@/lib/endpoints";
import {
  type ChatAttachmentPayload,
  type ChatPayload,
  type DefaultWorkspacePayload,
  type ChatResumePayload,
  type WorkspaceResolvePayload,
  ATTACHMENT_ACCEPT,
  CHAT_PANEL_MIN_WIDTH,
  DEFAULT_ATTACHMENT_MESSAGE,
  WORKSPACE_EXPLORER_MIN_WIDTH,
} from "@/lib/chatTypes";
import { ACTIVE_TASK_STATUSES, DRAWER_MEDIA_QUERY, MOBILE_MEDIA_QUERY } from "@/lib/uiConstants";
import { createMediaQuery } from "@/lib/useMediaQuery";
import { useChatScroll } from "@/lib/useChatScroll";
import { closeMobileDrawer } from "@/lib/useMobileDrawer";
import { useChatStreams } from "@/lib/useChatStreams";
import { createReplayCallbacks, preserveTranscriptIds } from "@/lib/chatStreamReplay";
import { useAsyncTasks } from "@/lib/useAsyncSubagent";
import { attachAsyncTaskActivities, missingAsyncTasks } from "@/lib/asyncSubagents";
import { useWorkspaceExplorer } from "@/lib/useWorkspaceExplorer";
import { useWorkspaceGit } from "@/lib/useWorkspaceGit";
import { useBrowserSession } from "@/lib/useBrowserSession";
import { useWorkspaceRuntime } from "@/lib/useWorkspaceRuntime";
import { singleFlight } from "@/lib/workspaceRefresh";
import { fetchCatalog, getBackendDisplayName, isBackendEnabled } from "@/lib/catalogStore";
import { useChatAttachments } from "@/lib/useChatAttachments";
import { useChatMessageQueue, type QueuedMessage } from "@/lib/useChatMessageQueue";
import { useContextWindow } from "@/lib/useContextWindow";
import { useBackgroundStream } from "@/lib/useBackgroundStream";
import {
  readChatPermissionPreference,
  readPermissionMode,
  savePermissionMode,
  writeChatPermissionPreference,
  type PermissionMode,
} from "@/lib/permissionMode";
import { useReasoningEffort } from "@/lib/useReasoningEffort";
import { useAcpSessionOptions } from "@/lib/useAcpSessionOptions";
import { isPermissionDecision, normalizeUserInputRequest, TOOL_PERMISSION_QUESTION_PREFIX } from "@/lib/userInputRequest";
import {
  INITIALIZING_ENVIRONMENT_TEXT,
  isChatStatusText,
  THINKING_TEXT,
} from "@/lib/chatStatus";

const DAYTONA_STATUS_STARTED = "started";
const WorkspaceExplorer = lazy(() => import("@/components/WorkspaceExplorer").then(module => ({ default: module.WorkspaceExplorer })));

type WorkspaceResolveRequest = {
  kind: string;
  thread_id: string | null;
  repository_id?: number;
  backend?: string;
  workspace?: WorkspaceRef | null;
  locator?: string | null;
};

function isStoppedCheckpoint(error: NonNullable<ThreadMessagesPayload["resume_error"]>): boolean {
  return error.code === STREAM_ERROR_CODES.EXECUTION_STOPPED
    || error.code === STREAM_ERROR_CODES.EXECUTION_INCOMPLETE
    || (error.code === "unknown" && error.content === "Chat execution stopped.");
}

function workspaceSelectionReady(selection: WorkspaceSelectionDraft | null): boolean {
  if (!selection) {
    return false;
  }
  if (selection.source === "no-workspace") {
    return true;
  }
  if (selection.source === "path") {
    return Boolean(selection.localPath.trim());
  }
  if (selection.source === "github") {
    return selection.repositoryId !== null;
  }
  return isSandboxBackend(selection.backend);
}

function workspaceSelectionLocator(selection: WorkspaceSelectionDraft): string {
  if (selection.source === "no-workspace") {
    return "";
  }
  if (selection.source === "path") {
    return selection.localPath.trim();
  }
  if (selection.source === "github") {
    return selection.repositoryFullName || selection.label;
  }
  return selection.sandboxId || selection.label;
}

function workspaceEnvironmentKey(workspace: WorkspaceRef | null | undefined): string {
  if (!workspace) {
    return "";
  }
  const root = typeof workspace.metadata?.root === "string"
    ? workspace.metadata.root.trim()
    : "";
  return `${workspace.backend}:${workspace.locator}:${root}`;
}

function workspaceNeedsEnvironmentInitialization(
  workspace: WorkspaceRef | null | undefined,
  initializedWorkspaces: Set<string>,
): boolean {
  if (!workspace) {
    return false;
  }
  if (!isSandboxBackend(workspace.backend)) {
    return false;
  }

  const key = workspaceEnvironmentKey(workspace);

  if (workspace.backend === "daytona") {
    const status = typeof workspace.metadata?.status === "string"
      ? workspace.metadata.status.trim().toLowerCase()
      : "";
    if (status === DAYTONA_STATUS_STARTED) {
      return false;
    }
    return !initializedWorkspaces.has(key);
  }

  return !initializedWorkspaces.has(key);
}

export function ChatPage() {
  const navigate = useNavigate();
  const location = useLocation<NewChatNavigationState>();
  const params = useParams<{ threadId?: string }>();
  const [searchParams] = useSearchParams();
  const routeThreadId = () => params.threadId ? decodeURIComponent(params.threadId)
    : typeof searchParams.thread_id === "string" ? searchParams.thread_id : "";

  const { showToast } = useToast();

  const [data, setData] = createSignal<AgentChatPayload>();
  const [chatOptionsError, setChatOptionsError] = createSignal("");
  const chatOptionsReady = () => Boolean(data());
  const [threadData, setThreadData] = createSignal<ThreadMessagesPayload>();
  const [messageActions, setMessageActions] = createStore<Record<string, TranscriptMessageActions>>({});
  const [historyActionLoads, setHistoryActionLoads] = createSignal<{ page: ThreadMessagesPage; failed: boolean }[]>([]);
  const historyActionsFor = (key: string | undefined) => key ? messageActions[key] : undefined;
  const [threadError, setThreadError] = createSignal("");
  const [threadLoading, setThreadLoading] = createSignal(false);
  const [earlierMessagesLoad, setEarlierMessagesLoad] = createSignal<"scroll" | "regenerate" | null>(null);
  const earlierMessagesLoading = () => earlierMessagesLoad() !== null;
  const [currentThreadId, setCurrentThreadId] = createSignal("");
  const asyncTasks = useAsyncTasks(currentThreadId);
  const [browserHandoffThreads, setBrowserHandoffThreads] = createSignal(new Set<string>());
  const updateBrowserHandoff = (pending: boolean, threadId: string) => {
    setBrowserHandoffThreads((current) => {
      if (current.has(threadId) === pending) return current;
      const next = new Set(current);
      if (pending) next.add(threadId);
      else next.delete(threadId);
      return next;
    });
  };
  const [forkRequest, setForkRequest] = createSignal<{ threadId: string; itemId?: number } | null>(null);
  const forking = () => forkRequest()?.threadId === currentThreadId();
  const [activeCheckpointId, setActiveCheckpointId] = createSignal("");
  const [threadTitleOverride, setThreadTitleOverride] = createSignal("");
  const [exportTarget, setExportTarget] = createSignal<ChatExportTarget | null>(null);
  const [renameTarget, setRenameTarget] = createSignal<{ thread_id: string; title?: string } | null>(null);
  const isDrawerActive = createMediaQuery(DRAWER_MEDIA_QUERY);
  const isMobileViewport = createMediaQuery(MOBILE_MEDIA_QUERY);

  const [agentName, setAgentName] = createSignal("");
  const [provider, setProvider] = createSignal("default");
  const [model, setModel] = createSignal("");
  const [customModel, setCustomModel] = createSignal(false);
  const [reasoningScope, setReasoningScope] = createSignal(0);
  const permissionScope = () => currentThreadId() || location.state?.newChatId || "__new__";
  const [permissionMode, setPermissionMode] = createSignal<PermissionMode>(
    readChatPermissionPreference() || "auto",
  );
  const changePermissionMode = (value: PermissionMode | undefined) => {
    const mode = value || "auto";
    setPermissionMode(mode);
    savePermissionMode(localStorage, permissionScope(), mode);
    writeChatPermissionPreference(mode);
    const threadId = currentThreadId();
    if (threadId) {
      permissionDrafts.set(threadId, mode);
    } else {
      const scope = permissionScope();
      if (scope) permissionDrafts.set(scope, mode);
    }
  };
  const [workingDir, setWorkingDir] = createSignal("");
  const [workspaceRef, setWorkspaceRef] = createSignal<WorkspaceRef | null>(null);
  const [workspaceBinding, setWorkspaceBinding] = createSignal<WorkspaceBinding | null>(null);
  const [draftBackend, setDraftBackend] = createSignal<WorkspaceBackendKey>("local");
  const [workspaceSelection, setWorkspaceSelection] = createSignal<WorkspaceSelectionDraft | null>(null);
  const [defaultWorkingDir, setDefaultWorkingDir] = createSignal("");
  const [prompt, setPrompt] = createSignal("");
  const [todosExpanded, setTodosExpanded] = createSignal(false);
  const [activeSession, setActiveSession] = createSignal<ActiveSession | null>(null);
  const [initializedWorkspaces, setInitializedWorkspaces] = createSignal(new Set<string>());
  const [viewingMessage, setViewingMessage] = createSignal<{ text: string; role: TranscriptRole; attachments?: TranscriptAttachment[] } | null>(null);

  let transcriptRef: HTMLDivElement | undefined;
  let chatShellRef: HTMLDivElement | undefined;
  const [chatPromptRef, setChatPromptRef] = createSignal<HTMLTextAreaElement>();

  const handleSelectPrompt = (promptText: string) => {
    setPrompt(promptText);
    chatPromptRef()?.focus();
  };
  let loadedThreadId: string | null = null;
  let loadedNewChatId = "";
  let isUnmounting = false;
  let threadLoadRequestId = 0;
  let threadLoadController: AbortController | undefined;
  let historyActionsController: AbortController | undefined;
  let projectedHistory: { payload: ThreadMessagesPayload; rows: ThreadTranscriptItem[]; revision: number } | undefined;
  let compactRequestId = 0;
  let latestLocalStreamFinish: { threadId: string; finishedAt: number } | null = null;
  const selectionDrafts = new Map<string, ChatModelPreference & { agentName: string }>();
  const permissionDrafts = new Map<string, PermissionMode>();
  const promptDrafts = new Map<string, string>();

  const scroll = useChatScroll(() => transcriptRef);
  const {
    showScrollToBottom,
    handleTranscriptScroll,
    handleScrollToBottomClick,
    turnAnchorSpacerHeight,
  } = scroll;

  const explorer = useWorkspaceExplorer(() => chatShellRef);
  const [explorerMounted, setExplorerMounted] = createSignal(false);
  createEffect(() => {
    if (explorer.open()) setExplorerMounted(true);
  });

  createEffect(() => {
    if (isDrawerActive() && explorer.fullscreen()) {
      explorer.setFullscreen(false);
    }
  });

  const validCards = createMemo(() => (data()?.cards || []).filter((card) => card.valid && !card.internal));
  const agentOptions = createMemo(() =>
    validCards().map((card) => ({
      value: card.name,
      label: card.display_name || card.name,
    })),
  );
  const selectedCard = createMemo<AgentCard | undefined>(() =>
    validCards().find((card) => card.name === agentName()),
  );
  const acpAgentSelected = createMemo(() => isAcpCard(selectedCard()));
  const acpOptions = useAcpSessionOptions(selectedCard, workingDir, permissionScope);
  const selectableCards = createMemo(() => selectableAgentCards(validCards(), selectedCard(), Boolean(currentThreadId())));

  const modelSelectionAvailable = (nextProvider: string, nextModel: string, customModel = false): boolean => {
    const payload = data();
    if (!payload) {
      return false;
    }
    const providerName = (nextProvider || "default").trim();
    const resolvedProvider = providerName === "default"
      ? payload.default_provider
      : providerName;
    if (!resolvedProvider) {
      return providerName === "default";
    }
    const catalog = payload.model_catalogs?.find((item) => item.provider === resolvedProvider);
    const providerKnown = providerName === "default"
      || payload.provider_names.includes(resolvedProvider)
      || Boolean(catalog);
    if (!providerKnown) {
      return false;
    }
    // Only explicitly remembered custom models may bypass catalog membership.
    if (customModel && resolvedProvider !== "@pool") {
      return true;
    }
    const modelName = (nextModel || "").trim();
    if (!modelName || modelName === "provider default") {
      return true;
    }
    return Boolean(
      catalog?.default_model === modelName
      || catalog?.models?.some((item) => item.id === modelName),
    );
  };

  const fallbackModelSelection = (card: AgentCard): ChatModelPreference => ({
    provider: card.provider || "default",
    model: card.model || "",
  });

  const restoredModelSelection = (
    thread: ThreadMessagesPayload | undefined,
    card: AgentCard,
  ): ChatModelPreference => {
    const threadProvider = String(thread?.provider || "").trim();
    const threadModel = String(thread?.model || "").trim();
    if (threadProvider && modelSelectionAvailable(threadProvider, threadModel)) {
      return { provider: threadProvider, model: threadModel };
    }
    const cardSelection = fallbackModelSelection(card);
    if (modelSelectionAvailable(cardSelection.provider, cardSelection.model)) {
      return cardSelection;
    }
    const payload = data();
    return resolveModelAndProvider(
      "default", "", payload?.default_provider || "", payload?.default_model || "", payload?.model_catalogs || [],
    );
  };

  const fallbackPermissionMode = (card?: AgentCard): PermissionMode => {
    if (card?.permission_mode) {
      return card.permission_mode;
    }
    return readChatPermissionPreference() || "auto";
  };

  const restoredPermissionMode = (
    threadId: string | undefined,
    card: AgentCard | undefined,
  ): PermissionMode => {
    if (threadId && permissionDrafts.has(threadId)) {
      return permissionDrafts.get(threadId)!;
    }
    const threadSaved = threadId ? readPermissionMode(localStorage, threadId) : undefined;
    if (threadSaved) {
      if (threadId) permissionDrafts.set(threadId, threadSaved);
      return threadSaved;
    }
    if (!threadId) {
      const scope = location.state?.newChatId || "__new__";
      const draft = permissionDrafts.get(scope);
      if (draft) return draft;
      const savedScope = readPermissionMode(localStorage, scope);
      if (savedScope) return savedScope;
      const remembered = readChatPermissionPreference();
      if (remembered) return remembered;
    }
    return fallbackPermissionMode(card);
  };

  const rememberSelection = () => {
    const selection = {
      agentName: agentName(), provider: provider(), model: model(),
      ...(customModel() ? { customModel: true as const } : {}),
    };
    const threadId = currentThreadId();
    if (threadId) {
      selectionDrafts.set(threadId, selection);
      const mode = permissionMode();
      if (mode) permissionDrafts.set(threadId, mode);
    }
    const stream = persistedStreams.get(currentStreamThreadId() || "");
    if (stream) stream.selection = selection;
    return selection;
  };

  const restoreSelection = (thread?: ThreadMessagesPayload) => batch(() => {
    const cards = validCards();
    if (!cards.length) return;
    const threadId = thread?.thread_id || currentThreadId();
    const draft = selectionDrafts.get(threadId) || persistedStreams.get(threadId)?.selection;
    if (draft && threadId) selectionDrafts.set(threadId, draft);
    const remembered = !threadId ? readChatModelPreference() : null;
    const requested = thread?.agent_name || (!threadId ? String(searchParams.agent || "") : "");
    const card = cards.find((item) => item.name === (draft?.agentName || requested))
      || cards.find((item) => item.name === remembered?.agentName)
      || cards.find((item) => item.name === "default") || cards[0];
    const selection = draft || (
      remembered && modelSelectionAvailable(remembered.provider, remembered.model, remembered.customModel)
        ? remembered
        : restoredModelSelection(thread, card)
    );
    setAgentName(card.name);
    setProvider(selection.provider);
    setModel(selection.model);
    setCustomModel(selection.customModel === true);
    setPermissionMode(restoredPermissionMode(threadId, card));
  });

  const handleProviderModelChange = (nextProvider: string, nextModel: string, isCustomModel = false) => batch(() => {
    setProvider(nextProvider);
    setModel(nextModel);
    setCustomModel(isCustomModel);
    rememberSelection();
  });

  const selectedModelSelection = createMemo(() => {
    const payload = data();
    if (!payload) return undefined;
    const card = selectedCard();
    const activeProvider = provider() || card?.provider || "default";
    const activeModel = model() || card?.model || "";
    return resolveModelAndProvider(
      activeProvider, activeModel, payload.default_provider, payload.default_model, payload.model_catalogs || [],
    );
  });

  const selectedModelIsCustom = () => {
    const selection = selectedModelSelection();
    return Boolean(selection && selection.provider !== "@pool"
      && !modelSelectionAvailable(selection.provider, selection.model));
  };

  const selectedModelOption = createMemo<ModelOption | undefined>(() => {
    const selected = selectedModelSelection();
    return data()?.model_catalogs?.find((c) => c.provider === selected?.provider)?.models
      .find((m) => m.id === selected?.model);
  });
  const { levels: effortLevels, effort: reasoningEffort, setEffort: setReasoningEffort, requestEffort } =
    useReasoningEffort(
      () => JSON.stringify([reasoningScope(), agentName(), selectedModelSelection()]),
      selectedModelOption,
      () => {
        const card = selectedCard();
        const selected = selectedModelSelection();
        const payload = data();
        if (!card || !selected || !payload) return undefined;
        const cardSelection = resolveModelAndProvider(
          card.provider, card.model, payload.default_provider, payload.default_model, payload.model_catalogs || [],
        );
        return cardSelection.provider === selected.provider && cardSelection.model === selected.model
          ? card.reasoning_effort : undefined;
      },
    );

  const modelSupportsImage = createMemo(() => {
    const option = selectedModelOption();
    if (!option || option.input_types == null) return true;
    return option.input_types.includes("image");
  });

  const attachmentAccept = createMemo(() =>
    modelSupportsImage()
      ? ATTACHMENT_ACCEPT
      : ATTACHMENT_ACCEPT.split(",")
          .filter((entry) => entry.trim() !== "image/*")
          .join(","),
  );

  const streams = useChatStreams({
    scroll,
    getCurrentThreadId: currentThreadId,
    getIsUnmounting: () => isUnmounting,
  });
  const {
    items,
    layoutRevision,
    composerItems,
    setItems,
    streaming,
    streamSettlement,
    setStreaming,
    controller,
    setController,
    currentStreamThreadId,
    setCurrentStreamThreadId,
    setLocalItems,
    appendItem,
    updateMessage,
    replaceMessage,
    finishThinking,
    removeItem,
    updateTool,
    updateToolResult,
    updatePlanReview,
    updatePlanReviewResult,
    updateUserInputRequest,
    updateUserInputRequestResult,
    flushPendingMessageChunks,
  } = streams;
  const newChatQueueScope = () => location.state?.newChatId || "__new__";
  const queueScope = () => currentThreadId() || currentStreamThreadId() || newChatQueueScope();
  const queue = useChatMessageQueue({
    scope: queueScope,
    onError: (message) => { if (!isUnmounting) showToast(message, "error"); },
    onSendDraft: (message) => { if (!composerDisabled()) void sendMessage(false, undefined, undefined, message); },
  });
  const viewedQueueRun = () => queue.state()?.run_id;
  const connectedQueueRuns = new Map<string, string>();

  const attach = useChatAttachments({
    getModelSupportsImage: modelSupportsImage,
    showToast,
  });
  const { attachments, addFiles, addTextContent, removeAttachment, clearAttachments, clearAllAttachments } = attach;

  const { contextWindowData, threadUsage, refreshThreadUsage, updateContextUsage, updateCompactedContextUsage } = useContextWindow({
    getCurrentThreadId: currentThreadId,
    getStreaming: streaming,
    getSelectedCard: selectedCard,
    getData: data,
    getProvider: provider,
    getModel: model,
  });

  const [compacting, setCompacting] = createSignal(false);

  const composerRows = createMemo(composerItems);

  const pendingUserInputRequest = createMemo<TranscriptUserInputRequest | null>(() => {
    const allItems = composerRows();
    for (let index = allItems.length - 1; index >= 0; index -= 1) {
      const item = allItems[index];
      if (item.type === "user_input_request" && item.status === "pending") {
        return item;
      }
    }
    return null;
  });

  const pendingPlanReview = createMemo(() => {
    const allItems = composerRows();
    for (let index = allItems.length - 1; index >= 0; index -= 1) {
      const item = allItems[index];
      if (item.type === "plan_review" && item.status === "pending") {
        return item;
      }
    }
    return null;
  });

  const hasPendingInterrupt = createMemo(() => (
    Boolean(pendingUserInputRequest()) || Boolean(pendingPlanReview())
    || browserHandoffThreads().has(currentThreadId())
  ));

  const currentTodos = createMemo(() => {
    const allItems = composerRows();
    for (let i = allItems.length - 1; i >= 0; i--) {
      const item = allItems[i];
      if (item.type === "tool" && item.name === "write_todos") {
        const args = item.args as any;
        if (args && Array.isArray(args.todos)) {
          return args.todos as Array<{ content: string; status: "pending" | "in_progress" | "completed" }>;
        }
      }
    }
    return null;
  });

  const todoProgress = createMemo<TodoProgress>(() => {
    const list = currentTodos();
    if (!list || list.length === 0) {
      return { current: 0, total: 0, activeText: "", activeStatus: "pending" };
    }

    const total = list.length;
    let activeIdx = list.findIndex((t) => t.status === "in_progress");
    if (activeIdx === -1) {
      activeIdx = list.findIndex((t) => t.status === "pending");
    }

    const current = activeIdx === -1 ? total : activeIdx + 1;
    let activeText = "";
    if (activeIdx !== -1) {
      activeText = list[activeIdx].content;
    } else if (list.length > 0) {
      activeText = list[list.length - 1].content;
    }

    const activeStatus = (activeIdx !== -1 ? list[activeIdx].status : "completed") as "completed" | "pending" | "in_progress";
    return { current, total, activeText, activeStatus };
  });

  const loadChatOptions = async () => {
    setChatOptionsError("");
    try {
      const options = await fetchAgentChatOptions();
      if (isUnmounting) return;
      batch(() => {
        setData(options);
        restoreSelection(threadData());
      });
    } catch (err) {
      if (!isUnmounting) setChatOptionsError(err instanceof Error ? err.message : "Failed to load chat options");
    }
  };

  const setWorkspace = (value: WorkspaceRef | WorkspaceBinding | string | null) => {
    setWorkspaceSelection(null);
    setWorkspaceBinding(value && typeof value !== "string" && "execution" in value ? value : null);
    if (value && typeof value !== "string" && "execution" in value) value = value.execution;
    if (!value) {
      setWorkingDir("");
      setWorkspaceRef(null);
      return;
    }

    if (typeof value === "string") {
      const nextValue = value.trim();
      setWorkingDir(nextValue);
      setWorkspaceRef(localWorkspaceRef(nextValue));
      return;
    }

    setWorkingDir(resolveWorkspaceWorkingDir(value));
    setWorkspaceRef(value);
  };

  const draftProjectId = () => !currentThreadId() ? location.state?.projectId ?? undefined : undefined;
  const workspaceRuntime = useWorkspaceRuntime(currentThreadId, setWorkspace, draftProjectId, explorer.open);

  const runtimeDecision = () => workspaceRuntime.payload().runtime?.decision || null;
  const decisionBackendLabel = () => getBackendDisplayName(runtimeDecision()?.backend || "local");
  const decisionBackendEnabled = () => Boolean(runtimeDecision() && isBackendEnabled(runtimeDecision()!.backend));
  // The recovery banner imports backend metadata; make sure the catalog exists
  // even when no workspace picker popover has been opened yet.
  onMount(() => { void fetchCatalog().catch(() => undefined); });
  const runtimeRecoverMessage = () => runtimeDecision()
    ? `Project files are saved. The ${decisionBackendLabel()} environment will be restored automatically when a tool needs to use this workspace.`
    : "";

  const buildWorkspaceResolvePayload = (
    selection: WorkspaceSelectionDraft,
  ): WorkspaceResolveRequest => {
    const threadId = currentThreadId() || null;
    if (selection.source === "github") {
      return {
        kind: "github",
        thread_id: threadId,
        repository_id: selection.repositoryId ?? undefined,
        backend: selection.backend,
        workspace:
          isSandboxBackend(selection.backend)
            ? sandboxWorkspaceRef(selection.backend as SandboxBackendKey, selection.sandboxId)
            : localWorkspaceRef(selection.localPath),
        locator:
          isSandboxBackend(selection.backend)
            ? selection.sandboxId || null
            : selection.localPath || null,
      };
    }
    if (!isSandboxBackend(selection.backend)) {
      return {
        kind: "local",
        thread_id: threadId,
        workspace: localWorkspaceRef(selection.localPath),
      };
    }
    return {
      kind: selection.backend,
      thread_id: threadId,
      workspace: sandboxWorkspaceRef(selection.backend as SandboxBackendKey, selection.sandboxId),
      locator: selection.sandboxId || null,
    };
  };

  const workspaceResolveRequests = new Map<string, Promise<WorkspaceResolvePayload>>();
  const resolveChatWorkspace = async (isCurrent: () => boolean): Promise<WorkspaceRef | null> => {
    if (currentThreadId()) {
      const latest = await workspaceRuntime.refresh();
      if (!isCurrent()) return null;
      if (workspaceRuntime.busy()) throw new Error("Wait for the workspace backend switch to finish.");
      if (latest?.workspace) return latest.workspace.execution;
    }
    const currentWorkspace = workspaceRef();
    if (currentWorkspace) {
      return currentWorkspace;
    }

    const selection = workspaceSelection();
    if (selection?.source === "no-workspace") {
      // Explicitly opted into a temporary workspace. The backend provisions a
      // hidden temporary workspace for the thread automatically.
      return null;
    }
    let payload: WorkspaceResolveRequest | null = null;
    if (workspaceSelectionReady(selection)) {
      payload = buildWorkspaceResolvePayload(selection!);
    } else {
      const localWorkspace = localWorkspaceRef(workingDir());
      if (localWorkspace) {
        payload = {
          kind: "local",
          thread_id: currentThreadId() || null,
          workspace: localWorkspace,
        };
      }
    }
    if (!payload) {
      // No explicit workspace chosen. The backend provisions a hidden
      // temporary workspace for the thread automatically.
      return null;
    }

    const response = await singleFlight(workspaceResolveRequests, JSON.stringify(payload), () =>
      postJson<WorkspaceResolvePayload>("/dashboard-api/workspace/resolve", payload),
    );
    const execution = workspaceExecution(response.workspace);
    if (!execution) {
      throw new Error("Resolved workspace is missing its execution reference.");
    }
    if (isCurrent()) {
      batch(() => {
        if (selection) setDraftBackend(selection.backend);
        setWorkspace(response.workspace);
      });
    }
    return execution;
  };

  const setWorkspaceDraft = (selection: WorkspaceSelectionDraft) => {
    batch(() => {
      setWorkspaceBinding(null);
      setWorkspaceRef(null);
      setWorkingDir(workspaceSelectionLocator(selection));
      setWorkspaceSelection(selection);
    });
    if (currentThreadId() || !workspaceSelectionReady(selection)) return;
    const isCurrent = () => !isUnmounting && !currentThreadId() && workspaceSelection() === selection;
    // Keep the draft so the first message can retry if resolution fails.
    void resolveChatWorkspace(isCurrent).catch(() => undefined);
  };

  createEffect(on([explorer.open, currentThreadId, workspaceSelection], ([open, threadId, selection]) => {
    if (!open || threadId || selection?.source !== "github" || !workspaceSelectionReady(selection)) return;
    const isCurrent = () => !isUnmounting && !currentThreadId() && workspaceSelection() === selection;
    void resolveChatWorkspace(isCurrent).catch((err) => {
      if (isCurrent() && explorer.open()) {
        showToast(err instanceof Error ? err.message : "Failed to open workspace.", "error");
      }
    });
  }));

  const loadDefaultWorkspace = async () => {
    try {
      const payload = await apiFetch<DefaultWorkspacePayload>("/dashboard-api/workspace/default");
      const execution = workspaceExecution(payload.workspace);
      setDefaultWorkingDir(execution?.locator || "");
    } catch {
      setDefaultWorkingDir("");
    }
  };

  const clearHistoryActions = () => {
    historyActionsController?.abort();
    historyActionsController = undefined;
    setHistoryActionLoads([]);
    setMessageActions(reconcile({}));
  };

  const applyThreadPayload = (
    payload: ThreadMessagesPayload,
    preserveStreamError = false,
    showEarlier = false,
    earlierPage?: ThreadMessagesPage,
  ) => batch(() => {
    flushPendingMessageChunks();
    if (!showEarlier) clearHistoryActions();
    const previousPayload = threadData();
    const previous = previousPayload?.thread_id === payload.thread_id ? items() : [];
    const binding = currentThreadId() === payload.thread_id ? workspaceBinding() : null;
    const reportedWorkspace = payload.workspace ?? null;
    const keepBinding = binding?.project_id && reportedWorkspace
      && !("project_id" in reportedWorkspace && reportedWorkspace.project_id)
      && workspaceEnvironmentKey(binding.execution) === workspaceEnvironmentKey(workspaceExecution(reportedWorkspace));
    const lastItem = preserveStreamError ? items().at(-1) : undefined;
    const streamError = lastItem?.type === "message" && lastItem.role === "error" ? lastItem : undefined;
    scroll.clearTurnAnchor();
    setThreadData(payload);
    restoreSelection(payload);
    setThreadTitleOverride(payload.title || "");
    setCurrentThreadId(payload.thread_id);
    setActiveCheckpointId(payload.active_checkpoint_id || "");
    setWorkspace(keepBinding ? binding : reportedWorkspace);
    if (showEarlier || !persistedStreams.get(payload.thread_id)?.streaming[0]()) {
      updateBrowserHandoff(Boolean(payload.pending_browser_handoffs?.length), payload.thread_id);
      const prepended = earlierPage && projectedHistory && projectedHistory.payload === previousPayload
        && projectedHistory.revision === layoutRevision()
        ? prependIndependentThreadPage(earlierPage, projectedHistory.payload, projectedHistory.rows)
        : undefined;
      const rows = prepended ?? toThreadTranscript(payload.messages, payload.thread_id, payload.next_before ?? 0);
      const historyItems = preserveTranscriptIds([
        ...rows,
        ...(payload.pending_requests || []).map((value) => {
          const request = normalizeUserInputRequest(value);
          return createTranscriptUserInputRequest({ toolCallId: request.tool_call_id, interruptId: request.interrupt_id,
            title: request.title, questions: request.questions, submitLabel: request.submit_label });
        }),
      ], previous, allocItemId);
      const stopped = payload.resume_error && isStoppedCheckpoint(payload.resume_error);
      const savedError = stopped ? null : payload.resume_error;
      if (savedError) {
        historyItems.push({
          id: streamError?.id ?? allocItemId(),
          type: "message",
          role: "error",
          text: savedError.message || savedError.content,
        });
      } else if (streamError) {
        historyItems.push(streamError);
      }
      // An interrupted model call may have streamed text before it wrote a checkpoint.
      if ((stopped || streamSettlement() === "stopping")
        && lastItem?.type === "message" && lastItem.role === "assistant" && lastItem.text.trim()
        && !isChatStatusText(lastItem.text) && !historyItems.some((item) => item.id === lastItem.id)) {
        const savedReply = historyItems.at(-1);
        if (savedReply?.type !== "message" || savedReply.role !== "assistant" || !savedReply.text.startsWith(lastItem.text)) {
          historyItems.push(lastItem);
        }
      }
      setItems(historyItems);
      projectedHistory = { payload, rows, revision: layoutRevision() };
    } else {
      projectedHistory = undefined;
    }
    scroll.setAutoScroll(!showEarlier);
    if (!showEarlier) scroll.scrollToBottom(true);
  });

  const onThreadCreated = (threadId: string, streamThreadIdRef: StreamThreadIdRef) => batch(() => {
    // Apply buffered deltas before the persisted stream entry is re-keyed below.
    flushPendingMessageChunks();
    const oldStreamTid = streamThreadIdRef.id;
    if (oldStreamTid === threadId) return;
    const isViewingPending = !isUnmounting && currentStreamThreadId() === oldStreamTid;

    if (oldStreamTid) queue.moveDrafts(oldStreamTid, threadId);

    if (isViewingPending) {
      acpOptions.bindConversation(threadId);
      if (permissionScope() !== threadId) savePermissionMode(localStorage, permissionScope(), undefined);
      savePermissionMode(localStorage, threadId, permissionMode());
      const mode = permissionMode();
      if (mode) {
        writeChatPermissionPreference(mode);
        permissionDrafts.set(threadId, mode);
      }
      loadedThreadId = threadId;
      loadedNewChatId = "";
      setCurrentThreadId(threadId);
    }

    if (oldStreamTid && oldStreamTid !== threadId && persistedStreams.has(oldStreamTid)) {
      const signals = persistedStreams.get(oldStreamTid)!;
      persistedStreams.delete(oldStreamTid);
      persistedStreams.set(threadId, signals);
    }
    streamThreadIdRef.id = threadId;

    if (currentStreamThreadId() === oldStreamTid || currentStreamThreadId() === threadId) {
      setCurrentStreamThreadId(threadId);
    }

    if (oldStreamTid !== threadId) {
      window.dispatchEvent(
        new CustomEvent(CUSTOM_DOM_EVENTS.THREAD_START_RUNNING, {
          detail: {
            threadId,
            title: streamThreadIdRef.message,
            workspace: streamThreadIdRef.workspace,
            agent_name: persistedStreams.get(threadId)?.selection?.agentName,
          },
        }),
      );
    }

    if (isViewingPending) {
      navigate(`/c/${encodeURIComponent(threadId)}`, { replace: true });
    }
  });

  const bindQueueResponse = (response: Response, stream: StreamThreadIdRef) => {
    const threadId = response.headers.get("X-Thread-ID");
    const runId = response.headers.get("X-Run-ID");
    if (threadId && threadId !== stream.id) onThreadCreated(threadId, stream);
    if (runId && stream.id && !stream.id.startsWith("__pending__")) {
      connectedQueueRuns.set(stream.id, runId);
      queue.bindRun(stream.id, runId);
    }
  };

  const streamCallbacks: StreamCallbacks = {
    updateToolActivity: (toolCallId, patch, threadId) => {
      updateTool(toolCallId, (item) => mergeToolActivity(item, patch), threadId);
    },
    appendItem,
    updateMessage,
    replaceMessage,
    finishThinking,
    removeItem,
    updateToolResult,
    updatePlanReviewResult,
    updateUserInputRequestResult,
    onThreadCreated,
    onContextUsage: updateContextUsage,
    onBrowserHandoffChange: updateBrowserHandoff,
    onChatQueue: (snapshot, threadId) => {
      if (snapshot.thread_id === threadId) queue.applySnapshot(snapshot);
    },
    onChatQueueReverted: (messageIds, threadId) => {
      const reverted = new Set(messageIds);
      setItems((current) => current.filter((item) => item.type !== "message" || !item.messageId || !reverted.has(item.messageId)), threadId);
    },
    onThreadTitle: (threadId, title) => {
      if (threadId === currentThreadId()) {
        setThreadTitleOverride(title);
      }
      window.dispatchEvent(
        new CustomEvent(CUSTOM_DOM_EVENTS.THREAD_TITLE_UPDATED, {
          detail: { threadId, title },
        }),
      );
    },
  };

  const background = useBackgroundStream({ applyThreadPayload, streamCallbacks, flushPendingMessageChunks });
  createEffect(() => {
    const tasks = asyncTasks.tasks();
    if (!tasks.length) return;
    const current = items();
    const linked = attachAsyncTaskActivities(current, tasks, currentThreadId());
    if (linked !== current) setItems(linked);
  });
  const missingTasks = createMemo(() => {
    const tasks = asyncTasks.tasks();
    return tasks.length ? missingAsyncTasks(tasks, items()) : [];
  });
  const {
    backgroundTask,
    setBackgroundTask,
    backgroundLive,
    backgroundStreamError,
    backgroundSession,
    openBackgroundStream,
    closeBackgroundStream,
  } = background;

  const displayThreadTitle = createMemo(() => {
    const title = threadTitleOverride() || threadData()?.title;
    if (title && title.trim()) {
      return title.trim();
    }
    if (currentThreadId()) {
      return currentThreadId();
    }
    return "New Chat";
  });

  const fullThreadTitle = createMemo(() => {
    const title = threadTitleOverride() || threadData()?.title;
    if (title && title.trim()) {
      return currentThreadId() ? `${title.trim()} (${currentThreadId()})` : title.trim();
    }
    return currentThreadId() || "New Chat";
  });

  const pageSubtitle = createMemo(() => (
    currentThreadId()
      ? "Continue this thread."
      : "Start a conversation with No workspace. Files stay in a private session folder, or you can select a project."
  ));
  const isBackgroundThread = createMemo(() => threadData()?.kind === "background");
  const supportsMessageQueue = createMemo(() => !isBackgroundThread() && threadData()?.kind !== "scheduled");
  const backgroundTaskActive = createMemo(() => {
    const task = backgroundTask();
    return Boolean(task && ACTIVE_TASK_STATUSES.has(task.status));
  });
  const conversationBusy = createMemo(() => (
    streaming() || Boolean(streamSettlement()) || Boolean(viewedQueueRun()) || threadLoading() || earlierMessagesLoading()
    || backgroundTaskActive() || backgroundLive() || Boolean(activeSession()) || forking()
  ));
  const stopActive = createMemo(() => (
    streamSettlement() !== "refreshing"
    && (streaming() || Boolean(viewedQueueRun()) || backgroundTaskActive() || backgroundLive() || Boolean(activeSession()))
  ));
  const recoveryAction = createMemo(() => {
    const history = threadData();
    const error = history?.resume_error;
    if (history?.thread_id !== currentThreadId() || !error || error.checkpoint_id !== activeCheckpointId()) return null;
    return isStoppedCheckpoint(error) ? "resume" : "retry";
  });
  const workspaceLocked = createMemo(() => Boolean((currentThreadId() || draftProjectId()) && workingDir().trim()));
  const composerDisabled = createMemo(() => (
    conversationBusy() || hasPendingInterrupt() || compacting() || workspaceRuntime.busy()
  ));
  const permissionModeDisabled = createMemo(() => (
    !chatOptionsReady() || threadLoading() || earlierMessagesLoading() || forking() || compacting() || workspaceRuntime.busy()
    || (isBackgroundThread() && backgroundTaskActive())
  ));
  const inputDisabled = createMemo(() => (
    threadLoading() || hasPendingInterrupt() || compacting() || workspaceRuntime.busy()
  ));
  useShortcutAction("focus-message-input", {
    enabled: () => {
      const promptInput = chatPromptRef();
      return Boolean(promptInput?.isConnected) && !inputDisabled();
    },
    run: () => {
      closeMobileDrawer();
      queueMicrotask(() => chatPromptRef()?.focus());
    },
  });
  const queueing = createMemo(() => {
    if (inputDisabled() || streamSettlement() || earlierMessagesLoading() || forking() || !supportsMessageQueue()) return false;
    if (searchParams.checkpoint_id && !streaming()) return false;
    const stream = persistedStreams.get(currentStreamThreadId() || "");
    return Boolean(viewedQueueRun() || (streaming() && stream?.acceptsQueuedMessages));
  });
  const canSendQueuedMessage = createMemo(() => {
    if (!chatOptionsReady() || inputDisabled() || streamSettlement() || forking() || !supportsMessageQueue() || queue.state()?.status === "waiting") return false;
    return viewedQueueRun() ? Boolean(queue.state()?.can_insert) : !conversationBusy();
  });
  const queueSendLabel = () => {
    if (queue.state()?.status === "waiting") return "Answer the pending request first";
    if (!viewedQueueRun()) return "Send queued message now";
    return queue.state()?.can_insert ? "Insert before the next model call" : "Sends after the current turn";
  };
  const userInputRequestDisabled = createMemo(() => !chatOptionsReady() || conversationBusy() || compacting());

  const loadHistoryActions = async (page: ThreadMessagesPage) => {
    if (!page.active_checkpoint_id || !page.messages.length) return;
    const { signal } = historyActionsController ??= new AbortController();
    const load = { page, failed: false };
    setHistoryActionLoads(loads => [...loads.filter(previous => previous.page !== page), load]);
    const isCurrent = () => !isUnmounting && !signal.aborted
      && page.thread_id === currentThreadId() && page.active_checkpoint_id === activeCheckpointId()
      && historyActionLoads().includes(load);
    try {
      const actions = await fetchThreadMessageActions(page, signal);
      if (!isCurrent()) return;
      const offset = page.next_before ?? 0;
      const updates = Object.fromEntries(actions.map((action) => [
        threadMessageKey(action.message_index, page.messages[action.message_index - offset].id),
        { messageIndex: action.message_index, sourceCheckpointId: action.source_checkpoint_id,
          parentCheckpointId: action.parent_checkpoint_id, branch: action.branch },
      ]));
      batch(() => {
        setMessageActions(updates);
        setHistoryActionLoads(loads => loads.filter(previous => previous !== load));
      });
    } catch {
      if (isCurrent()) {
        setHistoryActionLoads(loads => loads.map(previous => previous === load ? { ...load, failed: true } : previous));
      }
    }
  };

  const loadThread = async (threadId: string, checkpointId = "") => {
    const requestId = threadLoadRequestId + 1;
    threadLoadRequestId = requestId;
    threadLoadController?.abort();
    const requestController = new AbortController();
    threadLoadController = requestController;
    setEarlierMessagesLoad(null);
    clearHistoryActions();
    setCurrentThreadId(threadId);
    if (threadData()?.thread_id !== threadId) setThreadData(undefined);
    setThreadError("");
    if (!persistedStreams.has(threadId) && (checkpointId || threadData()?.thread_id !== threadId)) {
      setThreadLoading(true);
      setItems([]);
    }
    closeBackgroundStream();
    setBackgroundTask(null);
    scroll.setAutoScroll(true);

    try {
      const payload = await apiFetch<ThreadMessagesPayload>(
        API_PATHS.thread(threadId, checkpointId, undefined, { view: "messages", previewToolOutputs: true }),
        { signal: requestController.signal },
      );
      if (isUnmounting || requestId !== threadLoadRequestId) {
        return;
      }
      applyThreadPayload(payload);
      void loadHistoryActions(payload);
      if (payload.thread_id !== threadId && routeThreadId() === threadId) {
        loadedThreadId = payload.thread_id;
        const checkpointQuery = checkpointId
          ? `?checkpoint_id=${encodeURIComponent(checkpointId)}`
          : "";
        navigate(`${chatThreadHref(payload.thread_id)}${checkpointQuery}`, { replace: true });
      }
    } catch (err) {
      if (isUnmounting || requestId !== threadLoadRequestId) {
        return;
      }
      setThreadError(err instanceof Error ? err.message : "Failed to load thread");
    } finally {
      if (!isUnmounting && requestId === threadLoadRequestId) {
        setThreadLoading(false);
      }
    }
  };

  const refreshThread = async (threadId: string, checkpointId = "") => {
    const requestId = ++threadLoadRequestId;
    threadLoadController?.abort();
    const requestController = new AbortController();
    threadLoadController = requestController;
    setEarlierMessagesLoad(null);
    try {
      const payload = await apiFetch<ThreadMessagesPayload>(
        API_PATHS.thread(threadId, checkpointId, undefined, { view: "messages", previewToolOutputs: true }),
        { signal: requestController.signal },
      );
      if (!isUnmounting && requestId === threadLoadRequestId
        && payload.thread_id === currentThreadId() && !streaming()) {
        applyThreadPayload(payload, true);
        void loadHistoryActions(payload);
      }
    } catch (err) {
      if (!isUnmounting && requestId === threadLoadRequestId && !requestController.signal.aborted) {
        showToast(err instanceof Error ? err.message : "Failed to refresh thread", "error");
      }
    }
  };

  const loadEarlierMessages = async (preservePosition: (apply: () => void) => void) => {
    const current = threadData();
    if (!current?.has_more || current.thread_id !== currentThreadId() || conversationBusy() || compacting()) return;
    const requestId = threadLoadRequestId;
    const requestController = threadLoadController;
    setEarlierMessagesLoad("scroll");
    try {
      const page = await fetchEarlierThreadPage(current, requestController?.signal, "messages");
      if (isUnmounting || requestId !== threadLoadRequestId || current !== threadData() || stopActive() || compacting()) return;
      preservePosition(() => applyThreadPayload({
        ...current, messages: [...page.messages, ...current.messages],
        has_more: page.has_more, next_before: page.next_before,
      }, true, true, page));
      void loadHistoryActions(page);
    } catch (err) {
      if (!isUnmounting && requestId === threadLoadRequestId && !requestController?.signal.aborted) {
        showToast(err instanceof Error ? err.message : "Failed to load earlier messages", "error");
      }
    } finally {
      if (!isUnmounting && requestId === threadLoadRequestId) setEarlierMessagesLoad(null);
    }
  };

  const updateCurrentThreadAgent = (nextAgentName: string) => {
    const threadId = currentThreadId();
    setThreadData((current) => (
      current
        ? { ...current, agent_name: nextAgentName }
        : current
    ));
    if (!threadId) {
      return;
    }
    window.dispatchEvent(
      new CustomEvent(CUSTOM_DOM_EVENTS.THREAD_AGENT_UPDATED, {
        detail: {
          threadId,
          agent_name: nextAgentName,
        },
      }),
    );
  };

  const handleAgentChange = (nextAgentName: string) => batch(() => {
    setAgentName(nextAgentName);
    const card = validCards().find((item) => item.name === nextAgentName);
    if (card) {
      const selection = fallbackModelSelection(card);
      setProvider(selection.provider);
      setModel(selection.model);
      setCustomModel(selectedModelIsCustom());
      if (card.permission_mode) {
        changePermissionMode(card.permission_mode);
      }
    }
    rememberSelection();
    updateCurrentThreadAgent(nextAgentName);
  });

  createEffect(on(
    [routeThreadId, () => !routeThreadId() ? location.state?.newChatId || "" : ""],
    ([threadId, newChatId]) => {
      if (threadId === loadedThreadId && newChatId === loadedNewChatId) return;
      if (loadedThreadId !== null) {
        promptDrafts.set(loadedThreadId || loadedNewChatId || "__new__", prompt());
      }
      flushPendingMessageChunks();
      loadedThreadId = threadId;
      loadedNewChatId = newChatId;
      // Reset effort on conversation switches, while thread creation keeps the same scope.
      setReasoningScope((scope) => scope + 1);
      setPermissionMode(readPermissionMode(localStorage, threadId || newChatId || "__new__") || restoredPermissionMode(threadId, selectedCard()));
      threadLoadRequestId += 1;
      compactRequestId += 1;
      threadLoadController?.abort();
      clearHistoryActions();
      clearAllAttachments();
      closeBackgroundStream();
      setBackgroundTask(null);
      setActiveSession(null);
      setThreadTitleOverride("");
      setActiveCheckpointId("");
      projectedHistory = undefined;
      setThreadData(undefined);
      setThreadError("");
      setViewingMessage(null);
      setTodosExpanded(false);
      setCompacting(false);
      setPrompt(promptDrafts.get(threadId || newChatId || "__new__") || "");
      setWorkspace(!threadId && newChatId ? location.state?.workspaceBinding || location.state?.workspace || null : null);
      setDraftBackend("local");
      setCurrentThreadId(threadId);
      setCurrentStreamThreadId(persistedStreams.has(threadId) ? threadId : null);
      restoreSelection();
      scroll.clearTurnAnchor();
      setThreadLoading(false);
      setEarlierMessagesLoad(null);
      if (threadId) void loadThread(threadId);
      else setItems([]);
    },
  ));

  const buildPayload = (
    message: string,
    attachedFiles: ChatAttachmentPayload[],
    resolvedWorkspace?: WorkspaceRef | null,
    agentNameOverride?: string,
  ) => {
    const payload: ChatPayload = {
      message,
      user_id: "dashboard",
      enable_message_queue: true,
      agent_name: agentNameOverride || agentName(),
      reasoning_effort: requestEffort(),
      permission_mode: permissionMode(),
    };
    if (provider()) {
      payload.provider = provider();
    }
    if (model()) {
      payload.model = model();
    }
    // A plan approval can hand the run to another agent, which these options do not describe.
    const acpConfigOptions = payload.agent_name === agentName() ? acpOptions.requestOptions() : undefined;
    if (acpConfigOptions) {
      payload.acp_config_options = acpConfigOptions;
    }
    const workspace = resolvedWorkspace || workspaceRef() || localWorkspaceRef(workingDir());
    if (workspace) {
      payload.workspace = workspaceBinding() || workspace;
    }
    if (currentThreadId()) {
      payload.thread_id = currentThreadId();
    } else {
      payload.new_thread = true;
      if (draftProjectId()) payload.execution_backend = draftBackend();
    }
    if (attachedFiles.length) {
      payload.attachments = attachedFiles;
    }
    return payload;
  };

  const makeEventHandler = (
    assistantIdRef: AssistantIdRef,
    streamedRef: StreamedRef,
    streamThreadIdRef: StreamThreadIdRef,
    replayItems?: readonly ChatTranscriptItem[],
  ) => {
    const projection = replayItems ? createReplayCallbacks(streamCallbacks, replayItems) : streamCallbacks;
    return (event: Record<string, unknown>) =>
      handleProtocolEvent(event, assistantIdRef, streamedRef, streamThreadIdRef, projection);
  };

  const finishLocalStream = async (threadId: string, stream: PersistedStreamSignals, refreshQueue = true) => {
    const lastItem = stream.items[0]().at(-1);
    const waitForRefresh = Boolean(stream.settlement[0]() || stream.stopRequest
      || (lastItem?.type === "message" && lastItem.role === "error"));
    if (stream.stopRequest) await stream.stopRequest;

    const release = () => batch(() => {
      if (persistedStreams.get(threadId) === stream) cleanupStreamSignals(threadId);
      if (currentStreamThreadId() === threadId) {
        if (!isUnmounting) setLocalItems(stream.items[0]());
        setCurrentStreamThreadId(null);
      }
      stream.settlement[1](null);
    });

    batch(() => {
      if (waitForRefresh && !stream.settlement[0]()) stream.settlement[1]("refreshing");
      flushPendingMessageChunks(threadId);
      latestLocalStreamFinish = { threadId, finishedAt: Date.now() };
      setStreaming(false, threadId);
      setController(null, threadId);
      if (!waitForRefresh) release();
    });

    if (!isUnmounting && currentThreadId() === threadId) {
      // A send from the latest view can use the server's head if refresh fails.
      if (waitForRefresh && !searchParams.checkpoint_id) setActiveCheckpointId("");
      const refreshed = Promise.all([refreshThread(threadId), refreshQueue ? queue.refresh(threadId) : undefined]);
      if (waitForRefresh) await refreshed;
    }
    if (waitForRefresh) release();
    latestLocalStreamFinish = { threadId, finishedAt: Date.now() };
    window.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.THREAD_STOP_RUNNING, { detail: { threadId } }));
    window.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.THREADS_CHANGED));
  };

  const shouldSkipStopReload = (threadId: string) => {
    if (streaming() || streamSettlement()) {
      return true;
    }
    if (!latestLocalStreamFinish || latestLocalStreamFinish.threadId !== threadId) {
      return false;
    }
    return Date.now() - latestLocalStreamFinish.finishedAt < 5000;
  };

  const clearRunError = () => batch(() => {
    const lastItem = items().at(-1);
    if (lastItem?.type === "message" && lastItem.role === "error") removeItem(lastItem.id);
    setThreadData((current) => current?.resume_error ? { ...current, resume_error: null } : current);
  });

  const sendMessage = async (
    resume = false,
    resumePayload?: ChatResumePayload,
    agentNameOverride?: string,
    queuedDraft?: QueuedMessage,
    permissionReply?: { interruptId?: string | null; onAccepted: (threadId: string) => void },
  ) => {
    if (!chatOptionsReady()) return;
    isUnmounting = false;
    cleanupStaleStreams();
    if (forking()) {
      showToast("Wait for the conversation branch to finish creating.", "warning");
      return;
    }
    if (streaming() || streamSettlement()) {
      showToast("Wait for the current response to finish.", "warning");
      return;
    }
    if (!resume && hasPendingInterrupt()) {
      showToast("Complete the pending request before sending a new message.", "warning");
      return;
    }
    if (compacting()) {
      showToast("Wait for compaction to finish.", "warning");
      return;
    }
    if (workspaceGit.writing()) {
      showToast("Wait for the Git operation to finish.", "warning");
      return;
    }
    const draftScope = currentThreadId() || newChatQueueScope();
    const selectedAttachments = queuedDraft ? [] : attachments();
    const attachedFiles = queuedDraft?.attachments ?? selectedAttachments.map(toPayloadAttachment);
    const message = resume ? "" : ((queuedDraft?.text ?? prompt()).trim() || (
      attachedFiles.length ? DEFAULT_ATTACHMENT_MESSAGE : ""
    ));
    if (!resume && !message && !attachedFiles.length) {
      showToast("Enter a message or attach a file.", "warning");
      return;
    }
    if (threadLoading() || earlierMessagesLoading()) {
      showToast("Wait for the thread to load.", "warning");
      return;
    }
    if (backgroundTaskActive() || backgroundLive()) {
      showToast("Wait for the background task to finish.", "warning");
      return;
    }
    const effectiveAgentName = agentNameOverride || agentName();
    if (!effectiveAgentName) {
      showToast("No valid agent is available.", "error");
      return;
    }

    // Capture the request before workspace resolution yields to navigation.
    const payload = buildPayload(message, resume ? [] : attachedFiles, undefined, effectiveAgentName);
    if (!resume) {
      const selection = selectedModelSelection();
      if (selection) writeChatModelPreference({
        ...selection,
        agentName: effectiveAgentName,
        ...(customModel() && selection.provider !== "@pool"
          ? { customModel: true as const } : {}),
      });
      const mode = permissionMode();
      if (mode) {
        writeChatPermissionPreference(mode);
        if (currentThreadId()) {
          savePermissionMode(localStorage, currentThreadId(), mode);
          permissionDrafts.set(currentThreadId(), mode);
        }
      }
    }
    if (resume) {
      payload.resume = true;
      payload.message = "";
      if (resumePayload) payload.resume_payload = resumePayload;
      if (permissionReply) {
        payload.interrupt_id = permissionReply.interruptId || undefined;
      } else if (resumePayload?.action === "answer") {
        const request = items().slice().reverse().find((item) => item.type === "user_input_request");
        if (request?.type === "user_input_request") payload.interrupt_id = request.interrupt_id || undefined;
      }
    } else if (payload.thread_id && activeCheckpointId()) {
      payload.checkpoint_id = activeCheckpointId();
    }
    threadLoadRequestId += 1;
    compactRequestId += 1;
    threadLoadController?.abort();

    clearRunError();

    const streamThreadIdRef: StreamThreadIdRef = {
      id: currentThreadId() || `__pending__${allocItemId()}`,
      message,
      workspace: workspaceExecution(payload.workspace),
    };

    const stream = getOrCreateStreamSignals(streamThreadIdRef.id, items());
    stream.selection = rememberSelection();
    stream.acceptsQueuedMessages = true;
    queue.start(streamThreadIdRef.id);
    setCurrentStreamThreadId(streamThreadIdRef.id);

    let userItemId: number | undefined;
    if (!resume) {
      setThreadData((current) => current?.total_user_messages !== undefined
        ? { ...current, total_user_messages: current.total_user_messages + 1 } : current);
      userItemId = appendItem(
        {
          type: "message",
          role: "user",
          text: message,
          attachments: attachedFiles.map(toTranscriptAttachment),
        },
        "turn-start",
        streamThreadIdRef.id
      );
      if (!queuedDraft) {
        setPrompt("");
        clearAttachments(selectedAttachments);
      }
    }

    const abortController = new AbortController();
    setController(abortController, streamThreadIdRef.id);
    setStreaming(true, streamThreadIdRef.id);

    const startTid = streamThreadIdRef.id;
    if (startTid && !startTid.startsWith("__pending__")) {
      window.dispatchEvent(
        new CustomEvent(CUSTOM_DOM_EVENTS.THREAD_START_RUNNING, {
          detail: {
            threadId: startTid,
            title: message,
            workspace: workspaceRef() || localWorkspaceRef(workingDir()),
            agent_name: agentName(),
          },
        }),
      );
    }

    const currentWorkspace = workspaceRef();
    const needsWorkspaceResolution = !resume && !currentWorkspace;
    const needsEnvironmentInitialization = !resume && (
      needsWorkspaceResolution || (!currentThreadId() && draftBackend() !== "local" && Boolean(workspaceBinding()))
      || workspaceNeedsEnvironmentInitialization(currentWorkspace, initializedWorkspaces())
    );
    const statusMessageId = !resume
      ? appendItem(
          {
            type: "message",
            role: "assistant",
            text: needsEnvironmentInitialization ? INITIALIZING_ENVIRONMENT_TEXT : THINKING_TEXT,
          },
          "bottom",
          streamThreadIdRef.id,
        )
      : null;
    const assistantIdRef: AssistantIdRef = { id: statusMessageId };
    const streamedRef: StreamedRef = { received: false };
    const removePendingAssistantStatus = () => {
      if (assistantIdRef.id !== null && !streamedRef.received) {
        removeItem(assistantIdRef.id, streamThreadIdRef.id);
        assistantIdRef.id = null;
      }
    };
    const discardUnsentMessage = () => {
      if (userItemId === undefined) return;
      const threadId = streamThreadIdRef.id;
      removeItem(userItemId, threadId);
      setThreadData((current) => current?.thread_id === threadId && current.total_user_messages !== undefined
        ? { ...current, total_user_messages: Math.max(0, current.total_user_messages - 1) } : current);
    };

    try {
      const resolvedWorkspace = resume
        ? streamThreadIdRef.workspace
        : await resolveChatWorkspace(() => !abortController.signal.aborted && !isUnmounting
          && currentStreamThreadId() === streamThreadIdRef.id);
      abortController.signal.throwIfAborted();
      streamThreadIdRef.workspace = resolvedWorkspace;
      if (resolvedWorkspace) payload.workspace = workspaceBinding() || resolvedWorkspace;
      if (!resume && !currentThreadId() && workspaceBinding()) payload.execution_backend = draftBackend();
      if (statusMessageId !== null && !needsEnvironmentInitialization) {
        replaceMessage(statusMessageId, THINKING_TEXT, streamThreadIdRef.id);
      }

      stream.request = fetchWithCsrf(API_PATHS.chatEvents, {
        method: "POST",
        headers: TOOL_OUTPUT_PREVIEW_HEADERS,
        credentials: "same-origin",
        body: JSON.stringify(payload),
        signal: abortController.signal,
      });
      const response = await stream.request;
      if (response.status === 409 && !resume && payload.thread_id) {
        const { detail } = await response.clone().json().catch(() => ({}));
        if (detail?.code === "chat_queue_active" && typeof detail.run_id === "string") {
          removePendingAssistantStatus();
          discardUnsentMessage();
          const threadId = streamThreadIdRef.id;
          queue.bindRun(threadId, detail.run_id);
          if (stream.settlement[0]() !== "stopping") {
            if (queuedDraft) queue.forgetDraft(draftScope, queuedDraft.id);
            queue.enqueue(queuedDraft?.text ?? message, attachedFiles, payload.permission_mode ?? permissionMode(), threadId);
          }
          return;
        }
      }
      if (!response.ok) {
        throw new Error(await readError(response));
      }
      if (!response.body) {
        throw new Error("Streaming response is not available.");
      }
      permissionReply?.onAccepted(streamThreadIdRef.id);
      if (queuedDraft) queue.forgetDraft(draftScope, queuedDraft.id);
      bindQueueResponse(response, streamThreadIdRef);
      if (!resume && resolvedWorkspace) {
        const key = workspaceEnvironmentKey(resolvedWorkspace);
        if (key && !initializedWorkspaces().has(key)) {
          const next = new Set(initializedWorkspaces());
          next.add(key);
          setInitializedWorkspaces(next);
        }
      }
      if (statusMessageId !== null && needsEnvironmentInitialization && !streamedRef.received) {
        replaceMessage(statusMessageId, THINKING_TEXT, streamThreadIdRef.id);
      }

      await readNDJSONStream(
        response.body,
        makeEventHandler(assistantIdRef, streamedRef, streamThreadIdRef),
      );
      if (stream.settlement[0]() === "stopping") removePendingAssistantStatus();
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        removePendingAssistantStatus();
        if (!stream.request) discardUnsentMessage();
      } else {
        removePendingAssistantStatus();
        appendItem({
          type: "message",
          role: "error",
          text: err instanceof Error ? err.message : "Chat failed",
        }, "bottom", streamThreadIdRef.id);
      }
    } finally {
      clearProtocolRetries(assistantIdRef, streamThreadIdRef.id);
      settleStreamThinking(assistantIdRef, streamThreadIdRef, streamCallbacks);
      const finishedTid = streamThreadIdRef.id;
      queue.holdUnboundDrafts(finishedTid, finishedTid.startsWith("__pending__") ? draftScope : finishedTid);
      await finishLocalStream(finishedTid, stream);
    }
  };

  const submitComposer = () => {
    if (!chatOptionsReady() || streamSettlement()) return;
    if (!queueing()) {
      void sendMessage();
      return;
    }
    const text = prompt().trim();
    const files = attachments();
    if (!text && !files.length) return;
    batch(() => {
      queue.enqueue(text, files.map(toPayloadAttachment), permissionMode());
      setPrompt("");
      clearAttachments(files);
    });
  };

  /** Resolves to the number of streamed events, or null when no reconnect was attempted. */
  const reconnectStream = async (threadId: string, runId?: string): Promise<number | null> => {
    if (isUnmounting || threadId !== currentThreadId() || threadLoading()) return null;
    cleanupStaleStreams();
    if (streaming() || streamSettlement()) {
      return null;
    }
    closeBackgroundStream();

    const currentItems = items();
    const supportsQueue = supportsMessageQueue();

    const streamThreadIdRef: StreamThreadIdRef = { id: threadId, message: "" };
    const stream = getOrCreateStreamSignals(streamThreadIdRef.id, items());
    stream.selection = rememberSelection();
    setCurrentStreamThreadId(streamThreadIdRef.id);

    const abortController = new AbortController();
    setController(abortController, streamThreadIdRef.id);
    setStreaming(true, streamThreadIdRef.id);

    const assistantIdRef: AssistantIdRef = { id: null };
    const streamedRef: StreamedRef = { received: false };
    let eventCount = 0;

    try {
      stream.request = fetchWithCsrf(API_PATHS.chatEventsReconnect, {
        method: "POST",
        headers: TOOL_OUTPUT_PREVIEW_HEADERS,
        credentials: "same-origin",
        body: JSON.stringify({ thread_id: threadId, run_id: runId }),
        signal: abortController.signal,
      });
      const response = await stream.request;
      if (!response.ok) {
        throw new Error(await readError(response));
      }
      if (!response.body) {
        throw new Error("Streaming response is not available.");
      }
      if (supportsQueue) bindQueueResponse(response, streamThreadIdRef);

      const handleEvent = makeEventHandler(assistantIdRef, streamedRef, streamThreadIdRef, currentItems);
      await readNDJSONStream(response.body, (event) => {
        eventCount += 1;
        handleEvent(event);
      });
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        // Ignored
      } else {
        appendItem({
          type: "message",
          role: "error",
          text: err instanceof Error ? err.message : "Chat reconnection failed",
        }, "bottom", streamThreadIdRef.id);
      }
    } finally {
      clearProtocolRetries(assistantIdRef, streamThreadIdRef.id);
      settleStreamThinking(assistantIdRef, streamThreadIdRef, streamCallbacks);
      await finishLocalStream(streamThreadIdRef.id, stream, supportsQueue);
    }
    return eventCount;
  };

  const requestSessionStop = async (threadId: string, taskId?: string, runId?: string) => {
    const requests: Promise<unknown>[] = [postJson(API_PATHS.sessionsStop, { thread_id: threadId, run_id: runId })];
    if (taskId) requests.push(postJson(API_PATHS.taskCancel(taskId), {}));
    const [session, task] = await Promise.allSettled(requests);
    if (session.status === "rejected" && task?.status !== "fulfilled") throw session.reason;
  };

  const stopLocalStream = async (threadId: string, stream: PersistedStreamSignals, taskId?: string) => {
    if (!stream.request) {
      stream.controller[0]()?.abort();
      return;
    }

    // An in-flight send can get its conversation and run IDs after Stop is pressed.
    const sessionId = activeSession()?.session_id;
    const response = await stream.request.catch(() => undefined);
    if (!response?.ok) return;
    const targetId = response.headers.get("X-Thread-ID") || threadId;
    const runId = response.headers.get("X-Run-ID") || undefined;
    try {
      if (targetId.startsWith("__pending__")) throw new Error("Could not identify the running conversation.");
      await requestSessionStop(targetId, taskId, runId);
      // The targeted stop closes the stream after emitting the final queue state.
      if (!runId) stream.controller[0]()?.abort();
      if (currentStreamThreadId() === targetId && activeSession()?.session_id === sessionId) {
        sessionEventRevision += 1;
        setActiveSession(null);
      }
    } catch (err) {
      if (!isUnmounting && currentStreamThreadId() === targetId) {
        showToast(err instanceof Error ? err.message : "Failed to stop response", "error");
      }
      stream.settlement[1](null);
    }
  };

  const stopChat = async () => {
    if (streamSettlement()) return;
    const streamId = currentStreamThreadId();
    const stream = streamId ? persistedStreams.get(streamId) : undefined;
    const taskId = backgroundTask()?.task_id;
    if (streaming() && streamId && stream) {
      stream.settlement[1]("stopping");
      stream.stopRequest = stopLocalStream(streamId, stream, taskId);
      await stream.stopRequest;
      return;
    }
    const tid = currentThreadId();
    if (!tid) return;

    try {
      await requestSessionStop(tid, taskId);
      if (currentThreadId() !== tid || isUnmounting) return;
      showToast("Session stop requested.");
      // A stop during a browser handoff ends it with no stream left to report that.
      if (acpAgentSelected()) void refreshThread(tid);
    } catch (err) {
      if (currentThreadId() === tid && !isUnmounting) {
        showToast(err instanceof Error ? err.message : "Failed to stop session", "error");
      }
    } finally {
      if (currentThreadId() === tid && !isUnmounting) void queue.refresh(tid);
    }
  };
  const [browserRequest, setBrowserRequest] = createSignal(0);
  const [browserSessionThreadId, setBrowserSessionThreadId] = createSignal<string | null>(null);
  const showBrowserWorkspace = () => {
    if (!explorer.open()) explorer.toggle();
  };
  const [browserActive, setBrowserActive] = createSignal(false);
  // Discover handoffs even before the workspace UI has been loaded.
  const browserSession = useBrowserSession({
    threadId: () => currentThreadId() || null,
    visible: explorer.open,
    active: browserActive,
    busy: conversationBusy,
    onOpen: () => {
      showBrowserWorkspace();
      setBrowserRequest((value) => value + 1);
    },
    onHandoffChange: updateBrowserHandoff,
    onSessionChange: (active, threadId) => setBrowserSessionThreadId(active ? threadId : null),
  });
  const openBrowserWorkspace = () => {
    showBrowserWorkspace();
    setBrowserRequest((value) => value + 1);
  };
  const handleResume = () => {
    if (!recoveryAction() || composerDisabled() || prompt().trim() || attachments().length) {
      return;
    }
    void sendMessage(true);
  };
  const handlePasteAsAttachment = (text: string) => {
    addTextContent(text);
    showToast("Long content attached as a file.", "success");
  };
  const handleApprovePlanReview = (payload: {
    toolCallId?: string | null;
    interruptId?: string | null;
    plan: string;
    targetAgent: string;
  }) => {
    if (!chatOptionsReady()) return;
    const targetAgent = payload.targetAgent.trim();
    if (!targetAgent) {
      showToast("Select a target agent.", "warning");
      return;
    }
    if (conversationBusy() || compacting()) {
      showToast("Wait for the current response to finish.", "warning");
      return;
    }
    updatePlanReview(payload.toolCallId, {
      status: "approved",
      targetAgent,
    });
    updateCurrentThreadAgent(targetAgent);
    setAgentName(targetAgent);
    // Sync provider/model to the target agent's defaults before resuming.
    // Otherwise the stale planner provider/model would override the target
    // and the resume could use the wrong model, appearing as stopped.
    const targetCard = validCards().find((card) => card.name === targetAgent);
    if (targetCard) {
      const selection = fallbackModelSelection(targetCard);
      // Only update if the current selection is not already the target's
      // fallback; this avoids clobbering an explicit user choice when the
      // provider/model are already compatible, but ensures a stale planner
      // selection does not poison the act agent's run.
      if (selection.provider !== provider() || selection.model !== model()) {
        setProvider(selection.provider);
        setModel(selection.model);
        setCustomModel(selectedModelIsCustom());
      }
    }
    rememberSelection();
    void sendMessage(
      true,
      {
        action: "approve",
        target_agent: targetAgent,
      },
      targetAgent,
    );
  };
  const handleRevisePlanReview = (payload: {
    toolCallId?: string | null;
    interruptId?: string | null;
    plan: string;
    feedback: string;
  }) => {
    if (!chatOptionsReady()) return;
    const feedback = payload.feedback.trim();
    if (!feedback) {
      showToast("Enter feedback before sending.", "warning");
      return;
    }
    if (conversationBusy() || compacting()) {
      showToast("Wait for the current response to finish.", "warning");
      return;
    }
    updatePlanReview(payload.toolCallId, {
      status: "revision_requested",
      feedback,
    });
    void sendMessage(
      true,
      {
        action: "revise",
        feedback,
      },
    );
  };

  const handleSubmitUserInputRequest = (payload: UserInputRequestSubmitPayload) => {
    if (!chatOptionsReady()) return;
    if (conversationBusy() || compacting()) {
      showToast("Wait for the current response to finish.", "warning");
      return;
    }
    const request = pendingUserInputRequest();
    if (!request || request.tool_call_id !== payload.toolCallId) {
      showToast("The input request is no longer active.", "warning");
      return;
    }
    const permissionQuestion = request.questions.find((question) => (
      question.id.startsWith(TOOL_PERMISSION_QUESTION_PREFIX) || acpPermissionRequestId(question.id) !== null
    ));
    if (permissionQuestion) {
      const optionId = payload.answers.find((answer) => answer.question_id === permissionQuestion.id)?.selected_option_ids[0];
      const option = permissionQuestion.options.find((item) => item.id === optionId);
      const acpRequestId = acpPermissionRequestId(permissionQuestion.id);
      let reply: ChatResumePayload;
      if (option && acpRequestId) {
        reply = { action: "acp_permission", request_id: acpRequestId, option_id: option.id };
      } else if (option && isPermissionDecision(option.id)) {
        reply = { action: "permission", request_id: permissionQuestion.id.slice(TOOL_PERMISSION_QUESTION_PREFIX.length),
          decision: option.id };
      } else {
        showToast("Choose a permission decision.", "warning");
        return;
      }
      const summary = option.label;
      void sendMessage(true, reply, undefined, undefined, {
        interruptId: request.interrupt_id,
        onAccepted: (threadId) => {
          updateUserInputRequest(payload.toolCallId, { status: "answered", answers: payload.answers, summary }, threadId);
          appendItem({ type: "message", role: "user", text: summary }, "turn-start", threadId);
        },
      });
      return;
    }
    updateUserInputRequest(payload.toolCallId, {
      status: "answered",
      answers: payload.answers,
      summary: payload.summary,
    });
    appendItem(
      {
        type: "message",
        role: "user",
        text: payload.summary,
      },
      "turn-start",
    );
    void sendMessage(true, { action: "answer", answers: payload.answers, summary: payload.summary });
  };

  const handleForkMessage = async (payload: ForkMessagePayload) => {
    const threadId = currentThreadId();
    if (!chatOptionsReady() || !threadId || forkRequest() || conversationBusy() || compacting() || workspaceRuntime.busy()) return;
    const loadRevision = threadLoadRequestId;
    setForkRequest({ threadId, itemId: payload.itemId });
    try {
      const fork = await postJson<ThreadMessagesPayload>(`${threadApiPath(threadId)}/fork`, {
        source_checkpoint_id: payload.sourceCheckpointId,
        message_index: payload.messageIndex,
      });
      window.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.THREADS_CHANGED));
      if (!isUnmounting && currentThreadId() === threadId && threadLoadRequestId === loadRevision) {
        navigate(chatThreadHref(fork.thread_id));
      }
    } catch (err) {
      if (!isUnmounting) showToast(err instanceof Error ? err.message : "Failed to branch conversation.", "error");
    } finally {
      setForkRequest(null);
    }
  };

  const handleBranchSelect = (checkpointId: string) => {
    const threadId = currentThreadId();
    if (!threadId || !checkpointId || checkpointId === activeCheckpointId() || conversationBusy() || compacting()) {
      return;
    }
    void loadThread(threadId, checkpointId);
  };

  const handleEditMessage = async (payload: {
    itemId?: number;
    messageIndex: number;
    sourceCheckpointId: string;
    text: string;
  }) => {
    if (!chatOptionsReady()) return;
    const threadId = currentThreadId();
    const nextText = payload.text.trim();
    if (!threadId || !nextText) {
      return;
    }
    if (conversationBusy() || compacting()) {
      showToast("Wait for the current response to finish.", "warning");
      return;
    }
    if (!agentName()) {
      showToast("No valid agent is available.", "error");
      return;
    }

    isUnmounting = false;
    cleanupStaleStreams();
    clearRunError();

    const currentItems = items();
    const itemIndex = currentItems.findIndex((item) => item.id === payload.itemId);
    const nextItems = itemIndex === -1
      ? currentItems
      : [
          ...currentItems.slice(0, itemIndex),
          {
            ...currentItems[itemIndex],
            text: nextText,
          },
        ];
    setItems(nextItems);

    const streamThreadIdRef: StreamThreadIdRef = { id: threadId, message: nextText };
    threadLoadRequestId += 1;
    threadLoadController?.abort();
    const stream = getOrCreateStreamSignals(streamThreadIdRef.id, nextItems);
    stream.selection = rememberSelection();
    stream.acceptsQueuedMessages = true;
    queue.start(streamThreadIdRef.id);
    setCurrentStreamThreadId(streamThreadIdRef.id);

    const abortController = new AbortController();
    setController(abortController, streamThreadIdRef.id);
    setStreaming(true, streamThreadIdRef.id);

    window.dispatchEvent(
      new CustomEvent(CUSTOM_DOM_EVENTS.THREAD_START_RUNNING, {
        detail: {
          threadId,
          title: nextText,
          workspace: workspaceRef() || localWorkspaceRef(workingDir()),
          agent_name: agentName(),
        },
      }),
    );

    const assistantIdRef: AssistantIdRef = { id: null };
    const streamedRef: StreamedRef = { received: false };

    try {
      stream.request = fetchWithCsrf(API_PATHS.chatEventsEdit, {
        method: "POST",
        headers: TOOL_OUTPUT_PREVIEW_HEADERS,
        credentials: "same-origin",
        body: JSON.stringify({
          message: nextText,
          user_id: "dashboard",
          enable_message_queue: true,
          thread_id: threadId,
          message_index: payload.messageIndex,
          source_checkpoint_id: payload.sourceCheckpointId,
          agent_name: agentName(),
          provider: provider(),
          model: model(),
          reasoning_effort: requestEffort(),
          permission_mode: permissionMode(),
          workspace: workspaceRef() || localWorkspaceRef(workingDir()),
        }),
        signal: abortController.signal,
      });
      const response = await stream.request;
      if (!response.ok) {
        throw new Error(await readError(response));
      }
      if (!response.body) {
        throw new Error("Streaming response is not available.");
      }
      bindQueueResponse(response, streamThreadIdRef);

      await readNDJSONStream(
        response.body,
        makeEventHandler(assistantIdRef, streamedRef, streamThreadIdRef),
      );
    } catch (err) {
      if (!(err instanceof DOMException && err.name === "AbortError")) {
        appendItem({
          type: "message",
          role: "error",
          text: err instanceof Error ? err.message : "Chat edit failed",
        }, "bottom", streamThreadIdRef.id);
      }
    } finally {
      clearProtocolRetries(assistantIdRef, streamThreadIdRef.id);
      settleStreamThinking(assistantIdRef, streamThreadIdRef, streamCallbacks);
      const finishedTid = streamThreadIdRef.id;
      queue.holdUnboundDrafts(finishedTid, finishedTid);
      await finishLocalStream(finishedTid, stream);
    }
  };

  const handleRegenerateMessage = async (payload?: {
    itemId?: number;
    messageIndex?: number;
    sourceCheckpointId?: string;
    text?: string;
  }) => {
    if (!chatOptionsReady()) return;
    if (conversationBusy() || compacting()) {
      showToast("Wait for the current response to finish.", "warning");
      return;
    }

    if (payload?.sourceCheckpointId && payload.messageIndex !== undefined && typeof payload.text === "string") {
      void handleEditMessage({
        itemId: payload.itemId,
        messageIndex: payload.messageIndex,
        sourceCheckpointId: payload.sourceCheckpointId,
        text: payload.text,
      });
      return;
    }

    const findPrompt = () => {
      const currentItems = items();
      let targetIndex = payload?.itemId === undefined
        ? -1 : currentItems.findIndex((item) => item.id === payload.itemId);
      if (targetIndex < 0 && payload?.messageIndex !== undefined) {
        targetIndex = currentItems.findIndex(
          (item) => item.type === "message" && item.role === "assistant"
            && (historyActionsFor(item.key)?.messageIndex ?? item.messageIndex) === payload.messageIndex,
        );
      }
      const searchSlice = targetIndex >= 0 ? currentItems.slice(0, targetIndex) : currentItems;
      for (let index = searchSlice.length - 1; index >= 0; index--) {
        const item = searchSlice[index];
        if (item.type !== "message" || item.role !== "user") continue;
        const action = historyActionsFor(item.key) ?? item;
        if (action.messageIndex !== undefined && action.sourceCheckpointId) return { ...item, ...action };
      }
      return undefined;
    };

    let prompt = findPrompt();
    const current = threadData();
    if (!prompt && current?.has_more) {
      const requestId = threadLoadRequestId;
      const requestController = threadLoadController;
      setEarlierMessagesLoad("regenerate");
      try {
        const expanded = await fetchThreadForRegeneration(current, payload?.messageIndex, requestController?.signal);
        if (isUnmounting || requestId !== threadLoadRequestId || current !== threadData() || stopActive() || compacting()) return;
        applyThreadPayload(expanded, true, true);
        prompt = findPrompt();
      } catch (err) {
        if (!isUnmounting && requestId === threadLoadRequestId && !requestController?.signal.aborted) {
          showToast(err instanceof Error ? err.message : "Failed to load the original prompt", "error");
        }
        return;
      } finally {
        if (!isUnmounting && requestId === threadLoadRequestId) setEarlierMessagesLoad(null);
      }
    }
    if (prompt?.type === "message" && prompt.messageIndex !== undefined && prompt.sourceCheckpointId) {
      void handleEditMessage({
        itemId: prompt.id, messageIndex: prompt.messageIndex,
        sourceCheckpointId: prompt.sourceCheckpointId, text: prompt.text || "",
      });
      return;
    }
    showToast("No earlier user prompt found to regenerate from.", "warning");
  };

  let sessionEventRevision = 0;
  // Sessions that answer a reconnect with an empty stream (e.g. finished before reconnect)
  // are remembered so subsequent session updates do not loop retrying reconnect.
  const streamlessSessionIds = new Set<string>();
  const reconnectToSession = async (session: ActiveSession) => {
    if (streaming() || threadData()?.thread_id !== session.thread_id
      || searchParams.checkpoint_id || streamlessSessionIds.has(session.session_id)) {
      return;
    }
    const eventCount = await reconnectStream(session.thread_id);
    if (eventCount === 0) {
      streamlessSessionIds.add(session.session_id);
      if (isBackgroundThread() && threadData()?.thread_id === session.thread_id && !isUnmounting) {
        openBackgroundStream(session.thread_id);
      }
    }
  };

  const handleSessionStartedOrUpdated = (event: Event) => {
    const customEvent = event as CustomEvent<ActiveSession>;
    const session = customEvent.detail;
    if (session && session.thread_id === currentThreadId()) {
      sessionEventRevision += 1;
      setActiveSession(session);
      if (!threadLoading()) void reconnectToSession(session);
    }
  };

  const handleSessionStopped = (event: Event) => {
    const customEvent = event as CustomEvent<{ session_id: string; thread_id: string }>;
    const { thread_id } = customEvent.detail;
    if (thread_id === currentThreadId()) {
      sessionEventRevision += 1;
      setActiveSession(null);
      if (shouldSkipStopReload(thread_id)) {
        return;
      }
      void loadThread(thread_id);
    }
  };

  // A memo so refreshing the same thread's payload does not refetch sessions.
  const readyThreadId = createMemo(() => threadData()?.thread_id || "");
  const workspaceGit = useWorkspaceGit({
    threadId: () => {
      const workspace = workspaceRef();
      return currentThreadId() === readyThreadId() && workspace && !isNoWorkspace(workspace)
        && supportsMessageQueue() && !searchParams.checkpoint_id ? currentThreadId() : "";
    },
    workspaceKey: () => JSON.stringify([workspaceEnvironmentKey(workspaceRef()), workspaceBinding()?.runtime_generation,
      workspaceRuntime.payload().host_mirror?.generation]),
    running: stopActive,
    blocked: composerDisabled,
  });
  createEffect(on([readyThreadId, supportsMessageQueue, () => searchParams.checkpoint_id], ([threadId, supported, checkpoint]) => {
    if (!threadId || !supported || checkpoint) return;
    const controller = new AbortController();
    const refresh = () => void queue.refresh(threadId, controller.signal);
    refresh();
    window.addEventListener("focus", refresh);
    onCleanup(() => {
      controller.abort();
      window.removeEventListener("focus", refresh);
    });
  }));
  createEffect(on([currentThreadId, readyThreadId, viewedQueueRun, streaming, streamSettlement, threadLoading, () => searchParams.checkpoint_id],
    ([threadId, readyId, runId, isStreaming, settling, loading, checkpoint]) => {
      if (threadId !== readyId || !runId || isStreaming || settling || loading || checkpoint
        || connectedQueueRuns.get(threadId) === runId) return;
      connectedQueueRuns.set(threadId, runId);
      void reconnectStream(threadId, runId);
    },
  ));
  createEffect(on([currentThreadId, () => searchParams.checkpoint_id], ([threadId, checkpoint]) => {
    if (!threadId || threadId.startsWith("__pending__") || checkpoint) return;
    const tabId = globalThis.crypto?.randomUUID?.() || Math.random().toString(36).slice(2);
    const report = (visible: boolean, keepalive = false) => {
      void fetchWithCsrf("/dashboard-api/chat-presence", {
        method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify({ thread_id: threadId, tab_id: tabId, visible }), keepalive,
      }).catch(() => undefined);
    };
    const heartbeat = () => report(document.visibilityState === "visible");
    const hide = () => report(false, true);
    heartbeat();
    const timer = window.setInterval(heartbeat, 15000);
    document.addEventListener("visibilitychange", heartbeat);
    window.addEventListener("pagehide", hide);
    onCleanup(() => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", heartbeat);
      window.removeEventListener("pagehide", hide);
      hide();
    });
  }));
  createEffect(on([readyThreadId, () => searchParams.browser_thread_id], ([threadId, browserThreadId]) => {
    if (!threadId || typeof browserThreadId !== "string") return;
    const frame = requestAnimationFrame(() => window.dispatchEvent(new CustomEvent("k41-browser-handoff", {
      detail: { threadId, browserThreadId },
    })));
    onCleanup(() => cancelAnimationFrame(frame));
  }));
  createEffect(on(
    [currentThreadId, readyThreadId, threadLoading],
    ([threadId, readyThreadId, loading]) => {
      let cancelled = false;
      const revision = sessionEventRevision;
      const requestController = new AbortController();
      onCleanup(() => {
        cancelled = true;
        requestController.abort();
      });
      if (threadId && readyThreadId === threadId && !loading) {
        const fetchInitialSession = async () => {
          try {
            const payload = await apiFetch<{ sessions: ActiveSession[] }>("/dashboard-api/sessions", {
              signal: requestController.signal,
            });
            const found = payload.sessions.find((s) => s.thread_id === threadId);
            if (!cancelled && !isUnmounting && revision === sessionEventRevision && threadId === currentThreadId()) {
              setActiveSession(found || null);
              if (found) void reconnectToSession(found);
              else if (threadData()?.kind === "background") openBackgroundStream(threadId);
            }
          } catch (err) {
            if (!requestController.signal.aborted) {
              console.error("Failed to fetch initial session details", err);
              if (!cancelled && !isUnmounting && revision === sessionEventRevision
                && threadId === currentThreadId() && threadData()?.kind === "background") {
                openBackgroundStream(threadId);
              }
            }
          }
        };
        void fetchInitialSession();
      } else {
        setActiveSession(null);
      }
    },
  ));

  const handleTranscriptToolToggle = () => {
    scroll.pauseAutoScroll();
  };

  const handleExternalAbort = (event: Event) => {
    const customEvent = event as CustomEvent<{ threadId: string }>;
    if (customEvent.detail.threadId === currentStreamThreadId() || customEvent.detail.threadId === currentThreadId()) {
      stopChat();
    }
  };

  const handleThreadStopRunningExternal = (event: Event) => {
    const customEvent = event as CustomEvent<{ threadId: string }>;
    const stoppedId = customEvent.detail.threadId;
    if (stoppedId === currentThreadId() && !shouldSkipStopReload(stoppedId)) {
      void loadThread(stoppedId);
    }
  };

  const handleThreadTitleUpdated = (event: Event) => {
    const customEvent = event as CustomEvent<{ threadId: string; title: string }>;
    if (customEvent.detail?.threadId === currentThreadId()) {
      setThreadTitleOverride(customEvent.detail.title || "");
    }
  };

  onMount(() => {
    isUnmounting = false;
    cleanupStaleStreams();

    window.addEventListener(CUSTOM_DOM_EVENTS.THREAD_TITLE_UPDATED, handleThreadTitleUpdated);
    window.addEventListener(CUSTOM_DOM_EVENTS.THREAD_EXTERNAL_ABORT, handleExternalAbort);
    window.addEventListener(CUSTOM_DOM_EVENTS.THREAD_STOP_RUNNING, handleThreadStopRunningExternal);
    window.addEventListener(CUSTOM_DOM_EVENTS.SESSION_STARTED, handleSessionStartedOrUpdated);
    window.addEventListener(CUSTOM_DOM_EVENTS.SESSION_UPDATED, handleSessionStartedOrUpdated);
    window.addEventListener(CUSTOM_DOM_EVENTS.SESSION_STOPPED, handleSessionStopped);
    window.addEventListener(CUSTOM_DOM_EVENTS.TRANSCRIPT_TOOL_TOGGLE, handleTranscriptToolToggle);

    void loadChatOptions();
    void loadDefaultWorkspace();
  });
  onCleanup(() => {
    isUnmounting = true;
    historyActionsController?.abort();
    threadLoadRequestId += 1;
    threadLoadController?.abort();
    const activeTid = currentStreamThreadId();
    if (!activeTid || !persistedStreams.has(activeTid)) {
      controller()?.abort();
    }
    window.removeEventListener(CUSTOM_DOM_EVENTS.THREAD_TITLE_UPDATED, handleThreadTitleUpdated);
    window.removeEventListener(CUSTOM_DOM_EVENTS.THREAD_EXTERNAL_ABORT, handleExternalAbort);
    window.removeEventListener(CUSTOM_DOM_EVENTS.THREAD_STOP_RUNNING, handleThreadStopRunningExternal);
    window.removeEventListener(CUSTOM_DOM_EVENTS.SESSION_STARTED, handleSessionStartedOrUpdated);
    window.removeEventListener(CUSTOM_DOM_EVENTS.SESSION_UPDATED, handleSessionStartedOrUpdated);
    window.removeEventListener(CUSTOM_DOM_EVENTS.SESSION_STOPPED, handleSessionStopped);
    window.removeEventListener(CUSTOM_DOM_EVENTS.TRANSCRIPT_TOOL_TOGGLE, handleTranscriptToolToggle);
  });

  const handleCompactConversation = async () => {
    const threadId = currentThreadId();
    if (!threadId) {
      showToast("No active conversation to compact.", "warning");
      return;
    }
    if (compacting()) {
      return;
    }
    if (streaming() || conversationBusy()) {
      showToast("Cannot compact while agent is running.", "warning");
      return;
    }
    if (hasPendingInterrupt()) {
      showToast("Cannot compact while conversation is awaiting your input.", "warning");
      return;
    }
    const currentItems = items();
    if (currentItems.length < 3) {
      showToast("Conversation has too few messages to compact.", "warning");
      return;
    }

    const requestId = ++compactRequestId;
    setCompacting(true);
    scroll.setAutoScroll(true);
    scroll.scrollToBottom(true);
    try {
      const payload = await postJson<ThreadMessagesPayload & {
        compacted_count: number;
        kept_count: number;
        summary: string;
        current_context_tokens?: number;
        retained_tokens?: number;
        context_breakdown?: unknown;
        context_updated_at?: string;
        context_window?: number;
        reserved_tokens?: number;
      }>(`/dashboard-api/chat-history/${encodeURIComponent(threadId)}/compact`, {});

      if (isUnmounting || requestId !== compactRequestId || currentThreadId() !== threadId) {
        return;
      }
      if (payload && Array.isArray(payload.messages)) {
        if (payload.thread_id && payload.thread_id !== threadId) {
          showToast("Failed to compact conversation: invalid server response.", "error");
          return;
        }
        clearHistoryActions();
        setActiveCheckpointId(payload.active_checkpoint_id || "");
        setThreadData((current) => current ? {
          ...current, messages: payload.messages, active_checkpoint_id: payload.active_checkpoint_id,
          total_messages: payload.messages.length, has_more: false, next_before: null,
          total_user_messages: payload.messages.filter((message) => message.role === "user").length,
        } : current);
        const newTranscriptItems = toThreadTranscript(payload.messages, threadId).map((item) => ({
          ...item,
          id: allocItemId(),
        }));
        setItems(newTranscriptItems, threadId);
        updateCompactedContextUsage(
          payload.current_context_tokens ?? payload.retained_tokens, threadId, payload.context_breakdown,
          payload.context_window ? { context_window: payload.context_window,
            context_updated_at: payload.context_updated_at, reserved_tokens: payload.reserved_tokens } : undefined,
        );
        void refreshThreadUsage(threadId);
        showToast(
          `Conversation compacted! Summarized ${payload.compacted_count} earlier message(s).`,
          "success",
        );
      } else {
        showToast("Failed to compact conversation: invalid server response.", "error");
      }
    } catch (err) {
      if (isUnmounting || requestId !== compactRequestId) return;
      const message = err instanceof Error ? err.message : "Failed to compact conversation.";
      showToast(message, "error");
    } finally {
      if (!isUnmounting && requestId === compactRequestId) setCompacting(false);
    }
  };

  let touchStartX = 0;
  let touchStartY = 0;

  const handleShellClick = (event: MouseEvent) => {
    // Backdrop click to dismiss drawer is only for mobile viewport (<= 980px),
    // never close on desktop or while/immediately after dragging resize handle.
    if (
      isMobileViewport()
      && explorer.open()
      && !explorer.resizing()
      && !explorer.justResized()
      && event.target === chatShellRef
    ) {
      explorer.toggle();
    }
  };

  const handleTouchStart = (event: TouchEvent) => {
    if (!isMobileViewport() || !explorer.open() || explorer.resizing() || explorer.justResized()) return;
    touchStartX = event.touches[0].clientX;
    touchStartY = event.touches[0].clientY;
  };

  const handleTouchEnd = (event: TouchEvent) => {
    if (!isMobileViewport() || !explorer.open() || explorer.resizing() || explorer.justResized()) return;
    const touchEndX = event.changedTouches[0].clientX;
    const touchEndY = event.changedTouches[0].clientY;
    const deltaX = touchEndX - touchStartX;
    const deltaY = touchEndY - touchStartY;

    // Close when swiping right (finger moves from left to right on panel)
    if (deltaX > 80 && Math.abs(deltaY) < 45) {
      explorer.toggle();
    }
  };

  return (
    <>
    <AppShell
      title={currentThreadId() ? "Thread Chat" : "Agent Chat"}
      noHeader={true}
    >
      <div
        ref={chatShellRef}
        class={`chat-shell chat-shell-resizable ${explorer.open() ? "workspace-open" : "workspace-closed"} ${explorer.fullscreen() ? "workspace-fullscreen" : ""} ${explorer.resizing() ? "workspace-resizing" : ""}`}
        style={{
          "--workspace-explorer-width": `${explorer.width()}px`,
          "--chat-panel-min-width": `${CHAT_PANEL_MIN_WIDTH}px`,
          "--workspace-explorer-min-width": `${WORKSPACE_EXPLORER_MIN_WIDTH}px`,
        }}
        onClick={handleShellClick}
        onTouchStart={handleTouchStart}
        onTouchEnd={handleTouchEnd}
      >
        <section class="panel chat-panel">
          <div class="chat-header">
            <div class="chat-header-left">
              <Show when={isDrawerActive()}>
                <button
                  class="chat-header-menu-toggle"
                  type="button"
                  onClick={() => {
                    window.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.OPEN_MOBILE_NAV));
                  }}
                  aria-label="Open navigation"
                  data-shortcut-action="toggle-sidebar"
                >
                  <Menu size={16} />
                </button>
              </Show>
              <div class="chat-header-title-wrap">
                <span class="chat-header-title" title={fullThreadTitle()}>
                  {displayThreadTitle()}
                </span>
                <Show when={isBackgroundThread() || activeSession()}>
                  <ChatThreadBadges
                    isBackgroundThread={isBackgroundThread()}
                    backgroundTask={backgroundTask()}
                    backgroundLive={backgroundLive()}
                    backgroundSession={backgroundSession()}
                    activeSession={activeSession()}
                  />
                </Show>
                <Show when={asyncTasks.count() > 0}>
                  <span class="async-task-count">
                    {asyncTasks.count()} background task(s)
                    <button
                      class="btn btn-sm btn-danger async-task-stop-btn"
                      type="button"
                      aria-label="Stop background tasks"
                      onClick={() => void stopChat()}
                    >
                      Stop
                    </button>
                  </span>
                </Show>
              </div>
            </div>
            <div class="chat-header-right">
              <ComposerWorkspacePicker
                threadId={currentThreadId()}
                workingDir={workingDir()}
                defaultWorkingDir={defaultWorkingDir()}
                workspace={workspaceRef()}
                selection={workspaceSelection()}
                locked={workspaceLocked()}
                disabled={conversationBusy()}
                runtimePayload={workspaceRuntime.payload()}
                runtimeBusy={workspaceRuntime.busy()}
                runtimeError={workspaceRuntime.error()}
                draft={!currentThreadId() && Boolean(draftProjectId())}
                draftBackend={draftBackend()}
                onSwitchBackend={async (backend, token) => {
                  if (!currentThreadId()) setDraftBackend(backend);
                  else await workspaceRuntime.switchBackend(backend, token);
                }}
                onAbandonBackend={workspaceRuntime.abandon}
                onSelectionChange={setWorkspaceDraft}
              />
              <ChatActionsMenu
                threadId={currentThreadId()}
                actionsDisabled={!currentThreadId() || conversationBusy() || compacting() || threadData()?.thread_id !== currentThreadId()}
                userMessages={threadData()?.total_user_messages
                  ?? items().filter((item) => item.type === "message" && item.role === "user").length}
                contextTokens={contextWindowData().hasReportedUsage || contextWindowData().estimated ? contextWindowData().totalTokens : null}
                usage={threadUsage()}
                backend={workspaceRef()?.backend}
                browserAvailable={Boolean(currentThreadId() && browserSessionThreadId() === currentThreadId())}
                onOpen={() => { if (currentThreadId()) void refreshThreadUsage(currentThreadId()); }}
                onRename={() => setRenameTarget({ thread_id: currentThreadId(), title: threadTitleOverride() || threadData()?.title })}
                onExport={() => setExportTarget({
                  thread_id: currentThreadId(), title: threadTitleOverride() || threadData()?.title,
                  checkpoint_id: activeCheckpointId() || undefined,
                })}
                onOpenBrowser={openBrowserWorkspace}
              />
              <Show when={!explorer.open()}>
                <button
                  class="chat-header-workspace-btn"
                  type="button"
                  onClick={explorer.toggle}
                  title="Open workspace"
                  aria-label="Open workspace"
                  aria-description={workspaceGit.attention() ? "Git changes available" : undefined}
                  aria-expanded={false}
                >
                  <PanelRightOpen size={19} />
                  <Show when={workspaceGit.attention()}><span class="chat-workspace-git-indicator" aria-hidden="true" /></Show>
                </button>
              </Show>
            </div>
          </div>
          <Show when={threadError() || backgroundStreamError()}>
            <div class="thread-banner thread-banner-error chat-column">
              <Show when={threadError()}>
                <span>{threadError()}</span>
              </Show>
              <Show when={backgroundStreamError()}>
                <span>{backgroundStreamError()}</span>
              </Show>
            </div>
          </Show>
          <Show when={runtimeDecision()}>
            <div class="thread-banner chat-column" role="alert">
              <span>{runtimeRecoverMessage()}</span>
              <div class="thread-banner-actions">
                <Show when={decisionBackendEnabled()}>
                  <button class="btn btn-primary" type="button" disabled={workspaceRuntime.busy()}
                    onClick={() => void workspaceRuntime.confirmRecovery("restore")}>
                    {`Restore on ${decisionBackendLabel()}`}
                  </button>
                </Show>
                <Show when={workspaceRuntime.payload().sync_policy !== "manual_apply"}><button class="btn" type="button" disabled={workspaceRuntime.busy()}
                  onClick={() => void workspaceRuntime.confirmRecovery("local")}>
                  Move to local workspace
                </button></Show>
              </div>
              <Show when={workspaceRuntime.payload().sync_policy === "manual_apply"}>
                <ProjectLocalSync projectId={workspaceRuntime.payload().workspace?.project_id || undefined}
                  workspaceId={workspaceRuntime.payload().workspace?.project_workspace_id}
                  generation={workspaceRuntime.payload().workspace?.runtime_generation || 1}
                  localLink={workspaceRuntime.payload().local_link} disabled={workspaceRuntime.busy()}
                  onApplied={() => void workspaceRuntime.refresh()}
                  onContinue={(token) => workspaceRuntime.confirmRecovery("local", token)} />
              </Show>
            </div>
          </Show>
          <Show when={asyncTasks.error()}>
            <div class="thread-banner thread-banner-error chat-column" role="alert">{asyncTasks.error()}
              <button type="button" onClick={() => void asyncTasks.refresh()}>Retry</button>
            </div>
          </Show>
          <Show when={historyActionLoads().some(load => load.failed)}>
            <div class="thread-banner thread-banner-error chat-column" role="alert">
              <span>Could not load conversation actions.</span>
              <button type="button" onClick={() => {
                for (const load of historyActionLoads()) if (load.failed) void loadHistoryActions(load.page);
              }}>Retry</button>
            </div>
          </Show>
          <Show when={!threadLoading() && missingTasks().length > 0}>
            <section class="async-task-list chat-column" aria-label="Background tasks">
              <For each={missingTasks()}>{(task) => <SubagentDetails activity={task} />}</For>
            </section>
          </Show>
          <ChatTranscript
            setTranscriptRef={(el) => {
              transcriptRef = el;
              scroll.observeTranscript(el);
            }}
            onScroll={handleTranscriptScroll}
            onUserScroll={scroll.handleUserScroll}
            following={scroll.autoScroll()}
            onLoadEarlierMessages={preservePosition => void loadEarlierMessages(preservePosition)}
            loadingEarlierMessages={earlierMessagesLoad() === "scroll"}
            items={items()}
            layoutRevision={layoutRevision()}
            threadLoading={threadLoading()}
            currentThreadId={currentThreadId()}
            streaming={streaming()}
            backgroundLive={backgroundLive()}
            asyncTasks={asyncTasks.tasks()}
            compacting={compacting()}
            forkingItemId={forking() ? forkRequest()?.itemId : null}
            messageActions={historyActionsFor}
            onForkMessage={!chatOptionsReady() || acpAgentSelected() ? undefined : (payload) => void handleForkMessage(payload)}
            hideRegenerateAction={!chatOptionsReady() || acpAgentSelected() || historyActionLoads().length > 0}
            showScrollToBottom={showScrollToBottom()}
            turnAnchorSpacerHeight={turnAnchorSpacerHeight()}
            turnAnchorItemId={scroll.turnAnchorItemId()}
            onScrollToBottomClick={handleScrollToBottomClick}
            conversationBusy={conversationBusy()}
            turnActionsDisabled={!chatOptionsReady()}
            agents={validCards()}
            activeAgentName={agentName()}
            onSelectPrompt={handleSelectPrompt}
            onEditMessage={(payload) => void handleEditMessage(payload)}
            onRegenerateMessage={handleRegenerateMessage}
            onBranchSelect={handleBranchSelect}
            onApprovePlanReview={handleApprovePlanReview}
            onRevisePlanReview={handleRevisePlanReview}
            onMessageClick={setViewingMessage}
          />
          <ChatComposer
            workspace={workspaceRef() || localWorkspaceRef(workingDir())}
            workspaceBinding={workspaceBinding()}
            enableWorkspaceCommands={!acpAgentSelected()}
            setChatPromptRef={setChatPromptRef}
            prompt={prompt()}
            onPromptChange={setPrompt}
            onSend={submitComposer}
            onStop={stopChat}
            onResume={handleResume}
            onAddFiles={addFiles}
            onPasteAsAttachment={handlePasteAsAttachment}
            onRemoveAttachment={removeAttachment}
            stopActive={stopActive()}
            stopping={streamSettlement() === "stopping"}
            recoveryAction={recoveryAction()}
            composerDisabled={composerDisabled()}
            inputDisabled={inputDisabled()}
            submitDisabled={!chatOptionsReady() || (composerDisabled() && !queueing())}
            queueing={queueing()}
            queue={{
              messages: searchParams.checkpoint_id && !streaming() ? [] : queue.messages(),
              paused: queue.state()?.status === "paused",
              canSendNow: canSendQueuedMessage(),
              sendLabel: queueSendLabel(),
              onSendNow: (message) => { if (chatOptionsReady()) void queue.sendNow(message, permissionMode()); },
              onRemove: queue.remove,
              onEdit: queue.edit,
            }}
            backgroundTaskActive={backgroundTaskActive()}
            currentThreadId={currentThreadId()}
            attachments={attachments()}
            attachmentAccept={attachmentAccept()}
            agentName={agentName()}
            agents={selectableCards()}
            hideModelPicker={acpAgentSelected()}
            acpOptions={acpOptions.options()}
            acpOptionValues={acpOptions.values()}
            onAcpOptionChange={acpOptions.setValue}
            onAgentChange={handleAgentChange}
            provider={provider()}
            model={model()}
            permissionMode={permissionMode()}
            permissionModeDisabled={permissionModeDisabled()}
            onPermissionModeChange={changePermissionMode}
            reasoningEffort={reasoningEffort()}
            reasoningEffortLevels={effortLevels()}
            reasoningEffortDefault={selectedModelOption()?.reasoning_effort_default}
            onReasoningEffortChange={setReasoningEffort}
            onProviderModelChange={handleProviderModelChange}
            payload={data()}
            optionsError={chatOptionsError()}
            onRetryOptions={loadChatOptions}
            currentTodos={currentTodos()}
            todoProgress={todoProgress()}
            todosExpanded={todosExpanded()}
            onTodosToggle={() => setTodosExpanded(!todosExpanded())}
            contextWindowData={contextWindowData()}
            compacting={compacting()}
            onCompactClick={!chatOptionsReady() || acpAgentSelected() ? undefined : handleCompactConversation}
            userInputRequest={pendingUserInputRequest()}
            userInputRequestDisabled={userInputRequestDisabled()}
            onSubmitUserInputRequest={handleSubmitUserInputRequest}
          />
        </section>
        <div class={`workspace-drawer ${explorer.fullscreen() ? "workspace-drawer-fullscreen" : ""}`} aria-hidden={!explorer.open()}>
          <Show when={!explorer.fullscreen()}>
            <button
              class="workspace-resize-handle"
              type="button"
              onPointerDown={explorer.startResize}
              onClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
              }}
              title="Resize workspace explorer"
              aria-label="Resize workspace explorer"
            />
          </Show>
          <Show when={explorerMounted()}>
            <Suspense fallback={<div class="workspace-empty-view hint">Loading workspace...</div>}>
              <WorkspaceExplorer
                git={supportsMessageQueue() && !searchParams.checkpoint_id ? workspaceGit : undefined}
                browserSession={browserSession}
                onBrowserActiveChange={setBrowserActive}
                browserRequest={browserRequest()}
                onBrowserOpen={showBrowserWorkspace}
                onBrowserHandoffChange={updateBrowserHandoff}
                onBrowserResume={(payload) => { if (!conversationBusy()) void sendMessage(true, payload); }}
                binding={workspaceBinding()}
                visible={explorer.open()}
                fullscreen={explorer.fullscreen()}
                splitView={true}
                onToggleFullscreen={isDrawerActive() ? undefined : explorer.toggleFullscreen}
                running={conversationBusy()}
                threadId={currentThreadId()}
                workingDir={workingDir()}
                workspace={workspaceRef()}
                disabled={
                  conversationBusy()
                  || !workspaceRef()
                  || !(workspaceRef()?.locator || workingDir()).trim()
                  || !currentThreadId()
                  || (workspaceLocked() && workspaceRef()?.backend !== "modal")
                }
                onWorkingDirChange={setWorkspace}
                onCollapse={explorer.toggle}
              />
            </Suspense>
          </Show>
        </div>
      </div>
    </AppShell>
    <ExportChatDialog target={exportTarget()} onClose={() => setExportTarget(null)} />
    <RenameChatDialog target={renameTarget()} onClose={() => setRenameTarget(null)} />
    <Dialog
      open={viewingMessage() !== null}
      title={`${viewingMessage()?.role || "Message"} Message`}
      subtitle={`Raw inspect view for ${viewingMessage()?.role || "message"}`}
      size="xl"
      onClose={() => setViewingMessage(null)}
    >
      <div class="chat-inspect-body">
        <Show
          when={viewingMessage()?.role === "assistant"}
          fallback={
            <div class="chat-inspect-content">
              <pre class="chat-inspect-pre">
                {viewingMessage()?.text}
              </pre>
            </div>
          }
        >
          <div class="chat-inspect-content">
            <Markdown
              text={viewingMessage()?.text || ""}
              class="message-markdown"
              threadId={currentThreadId()}
            />
          </div>
        </Show>
        <Show when={viewingMessage()?.attachments?.length}>
          <div class="chat-inspect-attachments">
            <For each={viewingMessage()?.attachments || []}>
              {(attachment) => (
                <div class="chat-inspect-attachment-item">
                  <div class="chat-inspect-attachment-name">
                    {attachment.name}
                  </div>
                  <Show
                    when={attachment.kind === "image" && attachment.preview_url}
                    fallback={
                      <Show when={attachment.content}>
                        <pre class="chat-inspect-attachment-pre">
                          {attachment.content}
                        </pre>
                      </Show>
                    }
                  >
                    <img
                      src={attachment.preview_url}
                      alt={attachment.name}
                      class="chat-inspect-attachment-img"
                    />
                  </Show>
                </div>
              )}
            </For>
          </div>
        </Show>
      </div>
    </Dialog>
    </>
  );
}
