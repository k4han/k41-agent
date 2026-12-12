import "@/styles/routes/workspace.css";

import {
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Clipboard,
  File,
  FileCode,
  FilePlus,
  Folder,
  FolderPlus,
  GitCompare,
  Globe,
  Maximize2,
  Minimize2,
  Monitor,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Pencil,
  Plus,
  RefreshCw,
  Settings,
  Terminal,
  Trash2,
  X,
  Zap,
} from "lucide-solid";
import { batch, createEffect, createMemo, createResource, createSelector, createSignal, createUniqueId, For, lazy, Match, on, onCleanup, onMount, Show, Suspense, Switch, untrack } from "solid-js";
import { createStore, reconcile } from "solid-js/store";
import { Portal } from "solid-js/web";

import { Dialog } from "@/components/Dialog";
import { WorkspaceFilePreview } from "@/components/WorkspaceFilePreview";
import { WorkspaceGitControls } from "@/components/WorkspaceGitControls";
import { WorkspaceVirtualList } from "@/components/WorkspaceVirtualList";
import { useToast } from "@/components/Toast";
import { apiFetch, postJson } from "@/lib/api";
import type { BrowserHandoffResume } from "@/lib/browserViewer";
import { getBackends } from "@/lib/catalogStore";
import { highlightCode, languageFromPath } from "@/lib/codeHighlight";
import { useBrowserSession, type BrowserSession } from "@/lib/useBrowserSession";
import { useComputerSession } from "@/lib/useComputerSession";
import { useWorkspaceTerminals } from "@/lib/terminals";
import type { WorkspaceGit } from "@/lib/useWorkspaceGit";
import { matchesWorkspaceEvent, singleFlight, visibleWorkspaceDirectories, WORKSPACE_IDLE_POLL_MS, WORKSPACE_RUNNING_POLL_MS, WORKSPACE_REFRESH_DELAY_MS, type WorkspaceEventIdentity } from "@/lib/workspaceRefresh";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { createDarkMode } from "@/lib/theme";
import { localWorkspaceRef } from "@/lib/workspace";
import { flattenWorkspaceTree, type WorkspaceTreeEntry } from "@/lib/workspaceTree";
import type { WorkspaceBinding, WorkspaceRef, WorkspaceUsagePayload, WorkspaceBackendKey } from "@/types";
import { isSandboxBackend } from "@/types";

type WorkspaceTreePayload = {
  root: string;
  path: string;
  entries: WorkspaceTreeEntry[];
  truncated: boolean;
};

type WorkspaceChange = {
  path: string;
  git_path?: string;
  status: string;
  additions?: number;
  deletions?: number;
  old_path?: string;
  index_status?: string;
  working_tree_status?: string;
};

type WorkspaceChangesPayload = {
  root: string;
  is_git_repo: boolean;
  changes: WorkspaceChange[];
  message: string;
};

type WorkspaceDiffPayload = {
  root: string;
  path: string;
  is_git_repo: boolean;
  status: string;
  diff: string;
  truncated: boolean;
  message: string;
};

type WorkspaceFilePayload = {
  data_source?: "live" | "saved";
  stale?: boolean;
  last_saved_at?: string | null;
  root: string;
  path: string;
  mime_type: string;
  size: number;
  modified_at: number;
  content: string;
  truncated: boolean;
  binary: boolean;
  message: string;
};

type WorkspaceResolvePayload = {
  kind: string;
  label: string;
  workspace: WorkspaceRef;
};

type WorkspacePrimaryTab = "git" | "files" | "browser" | "desktop" | "terminal" | "settings";
type WorkspaceTab = WorkspacePrimaryTab | `file:${string}`;

const MAX_SELECTED_GIT_PATHS = 500;
const workspaceTabLabels: Record<WorkspacePrimaryTab, string> = {
  files: "Files", git: "Git", settings: "Settings", desktop: "Desktop", browser: "Browser", terminal: "Terminal",
};
const gitChangeLabels: Record<string, string> = {
  A: "added", C: "copied", D: "deleted", M: "modified", R: "renamed", T: "modified", U: "conflicted", "?": "untracked",
};
const BrowserPanel = lazy(() => import("@/components/BrowserPanel").then(module => ({ default: module.BrowserPanel })));
const WorkspaceDesktop = lazy(() => import("@/components/WorkspaceDesktop").then(module => ({ default: module.WorkspaceDesktop })));
const WorkspaceTerminal = lazy(() => import("@/components/WorkspaceTerminal"));
const WorkspaceProjectSettings = lazy(() => import("@/components/WorkspaceProjectSettings").then(module => ({ default: module.WorkspaceProjectSettings })));
const DiffView = lazy(() => import("@/components/WorkspaceDiffView"));

function buildWorkspaceQuery(threadId: string, workspace: WorkspaceRef | null, extra?: Record<string, string>, binding?: WorkspaceBinding | null) {
  const params = new URLSearchParams();
  if (threadId) {
    params.set("thread_id", threadId);
  }
  if (binding?.project_id) params.set("project_id", String(binding.project_id));
  if (binding?.project_workspace_id) params.set("project_workspace_id", String(binding.project_workspace_id));
  if (workspace?.locator.trim()) {
    params.set("backend", workspace.backend);
    params.set("locator", workspace.locator.trim());
    const root = workspace.metadata?.root;
    if (
      isSandboxBackend(workspace.backend)
      && typeof root === "string"
      && root.trim()
    ) {
      params.set("root", root.trim());
    }
  }
  Object.entries(extra || {}).forEach(([key, value]) => {
    params.set(key, value);
  });
  return params.toString();
}

function formatFileSize(size: number | null): string {
  if (!size || size <= 0) {
    return "";
  }
  if (size < 1024) {
    return `${size} B`;
  }
  if (size < 1024 * 1024) {
    return `${(size / 1024).toFixed(1)} KB`;
  }
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function statusLabel(status: string): string {
  if (!status) {
    return "diff";
  }
  return status.replace("_", " ");
}

function fileTabId(path: string): WorkspaceTab {
  return `file:${path}`;
}

function fileTabPath(tab: WorkspaceTab): string {
  return tab.startsWith("file:") ? tab.slice("file:".length) : "";
}

function fileName(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop() || path;
}

function FileCodeView(props: { content: string; path: string; dark: boolean }) {
  const [cachedHtml, setCachedHtml] = createSignal("");
  const [highlighted] = createResource(
    () => ({ content: props.content, path: props.path, dark: props.dark }),
    async ({ content, path, dark }) => {
      const lang = languageFromPath(path);
      const html = await highlightCode(content, lang, dark);
      setCachedHtml(html);
      return html;
    },
  );
  const displayHtml = () => highlighted() || cachedHtml();

  return (
    <div class="workspace-file-view">
      {/* Keep highlighting loads from suspending the page and resetting chat scroll. */}
      <Suspense fallback={<pre class="workspace-file-view-plain">{props.content}</pre>}>
        <Show
          when={displayHtml()}
          fallback={<pre class="workspace-file-view-plain">{props.content}</pre>}
        >
          <div class="workspace-file-view-shiki" innerHTML={displayHtml()} />
        </Show>
      </Suspense>
    </div>
  );
}

async function writeToClipboard(text: string): Promise<void> {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "absolute";
  textarea.style.left = "-9999px";
  document.body.appendChild(textarea);
  textarea.select();
  try {
    document.execCommand("copy");
  } finally {
    document.body.removeChild(textarea);
  }
}

export function WorkspaceExplorer(props: {
  threadId: string;
  workingDir: string;
  workspace?: WorkspaceRef | null;
  binding?: WorkspaceBinding | null;
  disabled?: boolean;
  visible?: boolean;
  running?: boolean;
  fullscreen?: boolean;
  splitView?: boolean;
  onToggleFullscreen?: () => void;
  onWorkingDirChange: (value: WorkspaceRef | string | null) => void;
  onCollapse?: () => void;
  browserRequest?: number;
  git?: WorkspaceGit;
  browserSession?: BrowserSession;
  onBrowserActiveChange?: (active: boolean) => void;
  onBrowserOpen?: () => void;
  onBrowserResume?: (payload: BrowserHandoffResume) => void;
  onBrowserHandoffChange?: (pending: boolean, threadId: string) => void;
  onBrowserSessionChange?: (active: boolean, threadId: string | null) => void;
}) {
  const workspaceQuery = (thread: string, workspace: WorkspaceRef | null, extra?: Record<string, string>) =>
    buildWorkspaceQuery(thread, workspace, extra, props.binding);
  const dark = createDarkMode();
  const { showToast } = useToast();
  const [entriesByPath, setEntriesByPath] = createStore<Record<string, WorkspaceTreeEntry[]>>({});
  const [expandedByPath, setExpandedByPath] = createStore<Record<string, boolean>>({ "": true });
  const [treeLoadingByPath, setTreeLoadingByPath] = createStore<Record<string, boolean>>({});
  const [treeError, setTreeError] = createSignal("");
  const [treeTruncatedByPath, setTreeTruncatedByPath] = createStore<Record<string, boolean>>({});
  const [changeState, setChangeState] = createStore<{ items: WorkspaceChange[] }>({ items: [] });
  const changes = () => changeState.items;
  const [changesLoading, setChangesLoading] = createSignal(false);
  const [changesLoaded, setChangesLoaded] = createSignal(false);
  const [manualRefreshing, setManualRefreshing] = createSignal(false);
  const [changesError, setChangesError] = createSignal("");
  const [gitMessage, setGitMessage] = createSignal("");
  const [isGitRepo, setIsGitRepo] = createSignal(true);
  const [changeMode, setChangeMode] = createSignal<"staged" | "unstaged">("unstaged");
  const [selectedChanges, setSelectedChanges] = createSignal<ReadonlySet<string>>(new Set());
  const gitStatus = () => props.git?.status();
  const visibleChanges = createMemo(() => !gitStatus() ? changes() : changes().filter(change => changeMode() === "staged"
    ? Boolean(change.index_status && ![" ", "?"].includes(change.index_status))
    : Boolean(change.working_tree_status && change.working_tree_status !== " ")));
  const changePaths = createMemo(() => Array.from(new Set(visibleChanges().flatMap(change => change.git_path ? [change.git_path] : []))));
  const selectedPaths = createMemo(() => changePaths().filter(path => selectedChanges().has(path)));
  const allSelected = () => changePaths().length > 0 && selectedPaths().length === changePaths().length;
  const selectionReady = () => {
    const status = gitStatus();
    const count = changeMode() === "staged" ? status?.staged_count : status?.unstaged_count;
    return changesLoaded() && !changesLoading() && !changesError() && count === changePaths().length;
  };
  const selectionLabel = () => {
    const action = changeMode() === "staged" ? "Unstage" : "Stage";
    const scope = allSelected() ? "all" : "selected";
    const count = selectedPaths().length;
    return `${action} ${scope}${count ? ` (${count})` : ""}`;
  };
  const tooManyPaths = () => !allSelected() && selectedPaths().length > MAX_SELECTED_GIT_PATHS;
  const changeStatus = (change: WorkspaceChange) => {
    const code = changeMode() === "staged" ? change.index_status : change.working_tree_status;
    return gitStatus() && code ? gitChangeLabels[code] || change.status : change.status;
  };
  const [expandedChangePath, setExpandedChangePath] = createSignal("");
  const [diffPayload, setDiffPayload] = createSignal<WorkspaceDiffPayload | null>(null);
  const [diffLoading, setDiffLoading] = createSignal(false);
  const [diffError, setDiffError] = createSignal("");
  const defaultTabs = (): WorkspaceTab[] => ["files"];
  const [openTabs, setOpenTabs] = createSignal<WorkspaceTab[]>(defaultTabs());
  const [activeTab, setActiveTab] = createSignal<WorkspaceTab>("files");
  const [lastPrimaryTab, setLastPrimaryTab] = createSignal<WorkspaceTab>("files");
  const projectId = () => props.binding?.project_id;
  const [settingsProject, setSettingsProject] = createSignal<number>();
  const [settingsDirty, setSettingsDirty] = createSignal(false);
  const settingsOwner = () => settingsProject() === projectId() ? settingsProject() : undefined;
  const settingsTabId = `workspace-settings-tab-${createUniqueId()}`;
  const settingsPanelId = `${settingsTabId}-panel`;
  let settingsTrigger: HTMLButtonElement | undefined;
  const primaryTabs = createMemo(() => openTabs().filter(
    (tab): tab is WorkspacePrimaryTab => !tab.startsWith("file:") && (tab !== "settings" || Boolean(settingsOwner())),
  ));
  const fileTabs = createMemo(() => openTabs().filter((tab) => tab.startsWith("file:")));
  const browserActive = () => lastPrimaryTab() === "browser" && openTabs().includes("browser");
  const desktopActive = () => lastPrimaryTab() === "desktop" && openTabs().includes("desktop");
  const terminalActive = () => lastPrimaryTab() === "terminal" && openTabs().includes("terminal");
  const settingsActive = () => Boolean(settingsOwner()) && lastPrimaryTab() === "settings";
  // These views occupy the explorer body while file tabs remain open.
  const panelActive = () => browserActive() || desktopActive() || terminalActive() || settingsActive();
  // Any backend whose catalog entry has the "desktop" capability gets the Desktop tab.
  const desktopBackend = () => {
    const backend = props.workspace?.backend || "";
    return getBackends().find((item) => item.name === backend)?.capabilities?.includes("desktop") ? backend : "";
  };
  const desktopLocator = () => desktopBackend() ? (props.workspace?.locator || "").trim() : "";
  const [browserMounted, setBrowserMounted] = createSignal(false);
  const [desktopMounted, setDesktopMounted] = createSignal(false);
  const [terminalMounted, setTerminalMounted] = createSignal(false);
  createEffect(() => {
    if (browserActive()) setBrowserMounted(true);
    if (desktopActive()) setDesktopMounted(true);
    if (terminalActive()) setTerminalMounted(true);
  });
  let explorerRef: HTMLElement | undefined;
  const [containerWidth, setContainerWidth] = createSignal(
    typeof window !== "undefined" ? window.innerWidth : 640
  );
  const [treeCollapsed, setTreeCollapsed] = createSignal(false);
  const [fileView, setFileView] = createSignal<"split" | "expanded" | "collapsed">("split");
  const fileExpanded = () => fileView() === "expanded";
  const fileCollapsed = () => fileView() === "collapsed";
  const toggleFileExpanded = () => setFileView(fileExpanded() ? "split" : "expanded");
  const showCollapsedFile = () => { if (fileCollapsed()) setFileView("split"); };
  const WORKSPACE_SIDEBAR_WIDTH_KEY = "k41-workspace-sidebar-width";
  const WORKSPACE_TREE_HEIGHT_KEY = "k41-workspace-tree-height";
  const [sidebarWidth, setSidebarWidth] = createSignal(220);
  const [treeHeight, setTreeHeight] = createSignal(220);
  const [innerResizing, setInnerResizing] = createSignal(false);
  const isCompact = () => !props.fullscreen && containerWidth() < 640;
  const isSplit = createMemo(() => {
    if (panelActive()) return false;
    if (isCompact()) return false;
    if (props.fullscreen) return true;
    if (!props.splitView) return false;
    return fileTabs().length > 0 || activeTab().startsWith("file:");
  });
  const splitLayout = () => isSplit() && !isCompact();

  const startInnerResize = (event: PointerEvent) => {
    if (!explorerRef) return;
    event.preventDefault();
    event.stopPropagation();
    const handleEl = event.currentTarget as HTMLElement | null;
    try {
      handleEl?.setPointerCapture?.(event.pointerId);
    } catch {}

    const compactMode = isCompact();
    setInnerResizing(true);
    document.body.classList.add(compactMode ? "workspace-row-resizing" : "workspace-col-resizing");

    const move = (moveEvent: PointerEvent) => {
      if (!explorerRef) return;
      const bodyEl = explorerRef.querySelector(".workspace-explorer-body") as HTMLElement | null;
      if (!bodyEl) return;
      const bodyRect = bodyEl.getBoundingClientRect();

      if (compactMode) {
        const newHeight = bodyRect.bottom - moveEvent.clientY;
        const minH = 80;
        const maxH = Math.max(minH, Math.round(bodyRect.height - 100));
        const clamped = Math.round(Math.min(maxH, Math.max(minH, newHeight)));
        setTreeHeight(clamped);
      } else {
        const newWidth = moveEvent.clientX - bodyRect.left;
        const minW = 160;
        const maxW = Math.max(minW, Math.round(bodyRect.width - 180));
        const clamped = Math.round(Math.min(maxW, Math.max(minW, newWidth)));
        setSidebarWidth(clamped);
      }
    };

    const stop = () => {
      try {
        handleEl?.releasePointerCapture?.(event.pointerId);
      } catch {}
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
      setInnerResizing(false);
      document.body.classList.remove("workspace-row-resizing", "workspace-col-resizing");

      if (compactMode) {
        window.localStorage.setItem(WORKSPACE_TREE_HEIGHT_KEY, String(treeHeight()));
      } else {
        window.localStorage.setItem(WORKSPACE_SIDEBAR_WIDTH_KEY, String(sidebarWidth()));
      }
    };

    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
  };

  onMount(() => {
    const savedSidebarWidth = Number(window.localStorage.getItem(WORKSPACE_SIDEBAR_WIDTH_KEY));
    if (Number.isFinite(savedSidebarWidth) && savedSidebarWidth >= 160 && savedSidebarWidth <= 800) {
      setSidebarWidth(savedSidebarWidth);
    }
    const savedTreeHeight = Number(window.localStorage.getItem(WORKSPACE_TREE_HEIGHT_KEY));
    if (Number.isFinite(savedTreeHeight) && savedTreeHeight >= 80 && savedTreeHeight <= 1000) {
      setTreeHeight(savedTreeHeight);
    }

    if (typeof ResizeObserver !== "undefined" && explorerRef) {
      const updateBounds = () => {
        if (!explorerRef) return;
        const rect = explorerRef.getBoundingClientRect();
        const w = rect.width;
        const h = rect.height;
        if (w > 0) {
          setContainerWidth(w);
          const maxW = Math.max(160, Math.round(w - 180));
          if (sidebarWidth() > maxW) {
            setSidebarWidth(maxW);
          }
        }
        if (h > 0) {
          const maxH = Math.max(80, Math.round(h - 100));
          if (treeHeight() > maxH) {
            setTreeHeight(maxH);
          }
        }
      };
      updateBounds();
      const ro = new ResizeObserver((entries) => {
        for (const entry of entries) {
          const w = entry.contentRect.width;
          const h = entry.contentRect.height;
          if (w > 0) {
            setContainerWidth(w);
            const maxW = Math.max(160, Math.round(w - 180));
            if (sidebarWidth() > maxW) {
              setSidebarWidth(maxW);
            }
          }
          if (h > 0) {
            const maxH = Math.max(80, Math.round(h - 100));
            if (treeHeight() > maxH) {
              setTreeHeight(maxH);
            }
          }
        }
      });
      ro.observe(explorerRef);
      onCleanup(() => ro.disconnect());
    }

    onCleanup(() => {
      document.body.classList.remove("workspace-row-resizing", "workspace-col-resizing");
    });
  });
  const [plusMenuOpen, setPlusMenuOpen] = createSignal(false);
  let plusBtnRef: HTMLButtonElement | undefined;
  let plusMenuRef: HTMLDivElement | undefined;
  const [plusMenuPos, setPlusMenuPos] = createSignal({ top: 0, left: 0 });
  const [filePayloads, setFilePayloads] = createStore<Partial<Record<string, WorkspaceFilePayload>>>({});
  const [fileLoadingByPath, setFileLoadingByPath] = createStore<Record<string, boolean>>({});
  const [fileErrorByPath, setFileErrorByPath] = createStore<Record<string, string>>({});
  const [actionMenuPath, setActionMenuPath] = createSignal<string | null>(null);
  const [renameTarget, setRenameTarget] = createSignal<WorkspaceTreeEntry | null>(null);
  const [renameDraft, setRenameDraft] = createSignal("");
  const [renaming, setRenaming] = createSignal(false);
  const [deleteTarget, setDeleteTarget] = createSignal<WorkspaceTreeEntry | null>(null);
  const [deleting, setDeleting] = createSignal(false);
  const [createTarget, setCreateTarget] = createSignal<{
    kind: "file" | "directory";
    parentPath: string;
  } | null>(null);
  const [createName, setCreateName] = createSignal("");
  const [creating, setCreating] = createSignal(false);
  const [workspaceRoot, setWorkspaceRoot] = createSignal("");
  const [reconnectingModal, setReconnectingModal] = createSignal(false);
  let generation = 0;
  let requestController = new AbortController();
  let diffController = new AbortController();
  const treeRequestIds = new Map<string, number>();
  const fileRequestIds = new Map<string, number>();
  // Retain inactive previews until a workspace refresh invalidates them.
  const fileVersions = new Map<string, number>();
  const treeVersions = new Map<string, number>();
  const treeReadAt = new Map<string, number>();
  const fileReadAt = new Map<string, number>();
  const treeRequests = new Map<string, Promise<void>>();
  const changesRequests = new Map<string, Promise<void>>();
  let changesVersion = -1;
  let changesReadAt = 0;
  let diffReadAt = 0;
  let workspaceVersion = 0;
  let diffVersion = -1;
  let lastRefreshAt = 0;
  let changesRequestId = 0;
  let diffRequestId = 0;
  let disposed = false;
  let refreshTimer: number | undefined;
  let pollTimer: number | undefined;
  let refreshRunning = false;
  let refreshPending = false;
  type RefreshReason = "activate" | "poll" | "event" | "manual";
  let queuedReason: RefreshReason = "activate";
  const [documentVisible, setDocumentVisible] = createSignal(
    typeof document !== "undefined" && document.visibilityState !== "hidden",
  );
  const canAutoRefresh = () => props.visible !== false && documentVisible();
  const pollInterval = () => props.running ? WORKSPACE_RUNNING_POLL_MS : WORKSPACE_IDLE_POLL_MS;
  const treeVisible = () => openTabs().includes("files") && lastPrimaryTab() === "files"
    && !(splitLayout() && fileExpanded()) && !(isCompact() && activeTab().startsWith("file:") && treeCollapsed());
  const changesVisible = () => openTabs().includes("git") && lastPrimaryTab() === "git" && !(splitLayout() && fileExpanded());
  const fileVisible = () => activeTab().startsWith("file:") && !panelActive() && !(splitLayout() && fileCollapsed());
  const browserSession = props.browserSession ?? useBrowserSession({
    threadId: () => props.onBrowserResume ? props.threadId || null : null,
    visible: canAutoRefresh, active: browserActive, busy: () => Boolean(props.running),
    onOpen: () => openBrowser(),
    onHandoffChange: (pending, thread) => props.onBrowserHandoffChange?.(pending, thread),
    onSessionChange: (active, thread) => props.onBrowserSessionChange?.(active, thread),
  });
  createEffect(() => props.onBrowserActiveChange?.(browserActive()));
  onCleanup(() => props.onBrowserActiveChange?.(false));
  const computerSession = useComputerSession(desktopBackend, desktopLocator, canAutoRefresh);
  const dismissedBrowsers = new Map<string, string>();
  let changesDismissed = false;
  let desktopDismissed = false;
  const addBackgroundTab = (tab: WorkspaceTab) => setOpenTabs(current => current.includes(tab) ? current : [...current, tab]);
  const syncBrowserTab = () => {
    const key = browserSession.sessionKey();
    if (browserSession.hasOpenSession() && dismissedBrowsers.get(props.threadId) !== key) addBackgroundTab("browser");
  };
  createEffect(on(() => [props.threadId, browserSession.sessionKey()] as const, () => syncBrowserTab()));
  const syncGitTab = () => { if (props.git?.attention() || props.git?.canInit()) addBackgroundTab("git"); };
  createEffect(on(() => [props.git?.attention(), props.git?.canInit()] as const, syncGitTab));
  createEffect(on(() => changes().length > 0, (changed) => {
    if (props.git) return;
    if (!changed) changesDismissed = false;
    else if (!changesDismissed) addBackgroundTab("git");
  }));
  createEffect(on(() => [desktopBackend(), desktopLocator(), computerSession.state()?.running] as const, ([backend, locator, running], previous) => {
    if (!previous || previous[0] !== backend || previous[1] !== locator || running === false) desktopDismissed = false;
    if (running && !desktopDismissed) addBackgroundTab("desktop");
  }));
  const isActiveTab = createSelector(activeTab);
  const isActionMenuOpen = createSelector(actionMenuPath);
  const isChangeExpanded = createSelector(expandedChangePath);

  const effectiveWorkspace = createMemo(() => props.workspace || localWorkspaceRef(props.workingDir));
  // Network queries must use a *real* workspace ref, never the local fallback
  // synthesised from `workingDir`. The fallback exists purely for display and
  // would otherwise turn a GitHub repo name (e.g. "facebook/react") or a
  // not-yet-attached sandbox id into a bogus local locator, which the backend
  // resolves as a missing directory and answers with HTTP 404. When only a
  // draft is selected (no resolved workspace), we leave the locator empty and
  // let the backend resolve the workspace from `thread_id` alone.
  const queryWorkspace = createMemo(() => props.workspace ?? null);
  const terminalQuery = createMemo(() => {
    const workspace = queryWorkspace();
    if (!workspace?.locator.trim()) return "";
    const runtime = props.binding?.runtime_generation;
    return buildWorkspaceQuery(
      props.threadId,
      workspace,
      runtime == null ? undefined : { runtime_generation: String(runtime) },
      props.binding,
    );
  });
  const terminals = useWorkspaceTerminals(terminalQuery, canAutoRefresh);
  const dismissedAgentTerminals = new Set<string>();
  createEffect(on(() => [terminalQuery(), terminals.data()?.sessions] as const, ([scope, sessions], previous) => {
    if (scope !== previous?.[0]) dismissedAgentTerminals.clear();
    const running = new Set(sessions?.filter((item) => item.source === "agent" && item.status === "running").map((item) => item.id));
    for (const id of dismissedAgentTerminals) if (!running.has(id)) dismissedAgentTerminals.delete(id);
    if (Array.from(running).some((id) => !dismissedAgentTerminals.has(id))) addBackgroundTab("terminal");
  }));
  const isLocalWorkspace = () => (effectiveWorkspace()?.backend || "local") === "local";
  const effectiveBackend = (): WorkspaceBackendKey => {
    const backend = effectiveWorkspace()?.backend;
    if (backend && isSandboxBackend(backend)) {
      return backend as WorkspaceBackendKey;
    }
    return "local";
  };
  const rootPath = () => workspaceRoot() || "";
  const rootEntries = () => entriesByPath[rootPath()] || entriesByPath[""] || [];
  const visibleDirectories = createMemo(() => visibleWorkspaceDirectories(rootEntries(), entriesByPath, expandedByPath));
  const rootLoaded = () => entriesByPath[rootPath()] !== undefined || entriesByPath[""] !== undefined;
  const treeRows = createMemo(() => flattenWorkspaceTree(
    entriesByPath, expandedByPath, treeLoadingByPath, treeTruncatedByPath,
    entriesByPath[rootPath()] ? rootPath() : "",
  ));
  const canQuery = () => Boolean(queryWorkspace()?.locator.trim() || props.threadId);
  const isRefreshing = () =>
    Boolean(
      treeLoadingByPath[rootPath()]
      || treeLoadingByPath[""]
      || changesLoading(),
    );
  const activeFilePath = () => fileTabPath(activeTab());
  const activeFilePayload = () => filePayloads[activeFilePath()];
  const activeFileRevision = () => `${activeFilePayload()?.modified_at || 0}:${activeFilePayload()?.size || 0}`;

  const loadTree = (path = "", targetGeneration = generation) => singleFlight(treeRequests, `${targetGeneration}:${path}`, async () => {
    if (disposed || !canQuery()) {
      return;
    }
    if (treeVersions.get(path) === workspaceVersion && Date.now() - (treeReadAt.get(path) || 0) < pollInterval()) return;
    const targetVersion = workspaceVersion;
    const requestId = (treeRequestIds.get(path) || 0) + 1;
    treeRequestIds.set(path, requestId);
    const isCurrent = () => targetGeneration === generation && treeRequestIds.get(path) === requestId;
    setTreeLoadingByPath(path, true);
    if (!path) {
      setTreeError("");
    }
    try {
      const query = workspaceQuery(props.threadId, queryWorkspace(), { path });
      const payload = await apiFetch<WorkspaceTreePayload>(
        `/dashboard-api/workspace/tree?${query}`,
        { signal: requestController.signal },
      );
      if (!isCurrent()) {
        return;
      }
      batch(() => {
        treeVersions.set(path, targetVersion);
        treeReadAt.set(path, Date.now());
        setEntriesByPath(payload.path, reconcile(payload.entries, { key: "path" }));
        setTreeTruncatedByPath(payload.path, payload.truncated);
        if (payload.root) setWorkspaceRoot(payload.root);
      });
    } catch (err) {
      if (isCurrent()) {
        setTreeError(err instanceof Error ? err.message : "Failed to load workspace tree");
      }
    } finally {
      if (isCurrent()) {
        setTreeLoadingByPath(path, false);
        if (targetVersion !== workspaceVersion && treeVisible()) scheduleRefresh();
      }
    }
  });

  const reloadPath = async (path: string) => {
    const targetGeneration = generation;
    workspaceVersion++;
    await loadTree(path, targetGeneration);
    if (targetGeneration === generation) {
      await loadChanges(targetGeneration);
    }
  };

  const loadChanges = (targetGeneration = generation) => singleFlight(changesRequests, String(targetGeneration), async () => {
    if (disposed || !canQuery()) {
      return;
    }
    const requestId = ++changesRequestId;
    const targetVersion = workspaceVersion;
    const isCurrent = () => targetGeneration === generation && requestId === changesRequestId;
    setChangesLoading(true);
    setChangesError("");
    try {
      const query = workspaceQuery(props.threadId, queryWorkspace());
      const payload = await apiFetch<WorkspaceChangesPayload>(
        `/dashboard-api/workspace/changes?${query}`,
        { signal: requestController.signal },
      );
      if (!isCurrent()) {
        return;
      }
      batch(() => {
        changesVersion = targetVersion;
        changesReadAt = Date.now();
        setChangeState("items", reconcile(payload.changes || [], { key: "path" }));
        setGitMessage(payload.message || "");
        setIsGitRepo(payload.is_git_repo);
        setChangesLoaded(true);
      });
    } catch (err) {
      if (isCurrent()) {
        setChangesError(err instanceof Error ? err.message : "Failed to load changes");
      }
    } finally {
      if (isCurrent()) {
        setChangesLoading(false);
        if (targetVersion !== workspaceVersion) scheduleRefresh();
      }
    }
  });

  const loadDiff = async (path: string, targetGeneration = generation) => {
    if (disposed || !path || !canQuery()) {
      return;
    }
    if (expandedChangePath() === path && (
      diffLoading() || (diffPayload()?.path === path && diffVersion === workspaceVersion && Date.now() - diffReadAt < pollInterval())
    )) return;
    diffController.abort();
    diffController = new AbortController();
    const targetVersion = workspaceVersion;
    const requestId = ++diffRequestId;
    const isCurrent = () => targetGeneration === generation && requestId === diffRequestId;
    batch(() => {
      setExpandedChangePath(path);
      if (diffPayload()?.path !== path) setDiffPayload(null);
      setDiffError("");
      setDiffLoading(true);
    });
    try {
      const query = workspaceQuery(props.threadId, queryWorkspace(), gitStatus() ? { path, mode: changeMode() } : { path });
      const payload = await apiFetch<WorkspaceDiffPayload>(
        `/dashboard-api/workspace/diff?${query}`,
        { signal: AbortSignal.any([requestController.signal, diffController.signal]) },
      );
      if (isCurrent() && expandedChangePath() === path) {
        diffVersion = targetVersion;
        diffReadAt = Date.now();
        const current = diffPayload();
        if (
          !current
          || current.diff !== payload.diff
          || current.status !== payload.status
          || current.truncated !== payload.truncated
          || current.message !== payload.message
        ) {
          setDiffPayload(payload);
        }
      }
    } catch (err) {
      if (isCurrent() && expandedChangePath() === path) {
        setDiffError(err instanceof Error ? err.message : "Failed to load diff");
      }
    } finally {
      if (isCurrent() && expandedChangePath() === path) {
        setDiffLoading(false);
        if (targetVersion !== workspaceVersion) scheduleRefresh();
      }
    }
  };

  const loadFile = async (path: string, targetGeneration = generation) => {
    if (disposed || !path || !canQuery()) {
      return;
    }
    if (fileLoadingByPath[path] || (filePayloads[path] && fileVersions.get(path) === workspaceVersion && Date.now() - (fileReadAt.get(path) || 0) < pollInterval())) return;
    const targetVersion = workspaceVersion;
    const requestId = (fileRequestIds.get(path) || 0) + 1;
    fileRequestIds.set(path, requestId);
    const isCurrent = () => targetGeneration === generation && fileRequestIds.get(path) === requestId;
    setFileLoadingByPath(path, true);
    setFileErrorByPath(path, "");
    try {
      const query = workspaceQuery(props.threadId, queryWorkspace(), { path });
      const payload = await apiFetch<WorkspaceFilePayload>(
        `/dashboard-api/workspace/file?${query}`,
        { signal: requestController.signal },
      );
      if (!isCurrent()) {
        return;
      }
      fileVersions.set(path, targetVersion);
      fileReadAt.set(path, Date.now());
      const current = filePayloads[path];
      if (
        !current
        || current.content !== payload.content
        || current.size !== payload.size
        || current.modified_at !== payload.modified_at
        || current.truncated !== payload.truncated
        || current.binary !== payload.binary
        || current.mime_type !== payload.mime_type
        || current.message !== payload.message
        || current.stale !== payload.stale
        || current.data_source !== payload.data_source
        || current.last_saved_at !== payload.last_saved_at
      ) {
        setFilePayloads(path, reconcile(payload));
      }
    } catch (err) {
      if (isCurrent()) {
        setFileErrorByPath(path, err instanceof Error ? err.message : "Failed to load file");
      }
    } finally {
      if (isCurrent()) {
        setFileLoadingByPath(path, false);
        if (fileVisible() && activeFilePath() === path && targetVersion !== workspaceVersion) scheduleRefresh();
      }
    }
  };

  const hardRefresh = () => {
    const keepSettings = Boolean(settingsOwner());
    const currentView = settingsActive() ? "settings" : "files";
    generation += 1;
    requestController.abort();
    requestController = new AbortController();
    treeRequestIds.clear();
    fileRequestIds.clear();
    fileVersions.clear();
    fileReadAt.clear();
    treeVersions.clear();
    treeReadAt.clear();
    changesVersion = -1;
    changesReadAt = 0;
    changesDismissed = false;
    desktopDismissed = false;
    workspaceVersion += 1;
    diffVersion = -1;
    lastRefreshAt = 0;
    window.clearTimeout(refreshTimer);
    refreshTimer = undefined;
    refreshRunning = false;
    refreshPending = false;
    batch(() => {
      setEntriesByPath(reconcile({}));
      setExpandedByPath(reconcile({ "": true }));
      setTreeLoadingByPath(reconcile({}));
      setTreeTruncatedByPath(reconcile({}));
      setTreeError("");
      setWorkspaceRoot("");
      setChangeState("items", []);
      setChangesLoading(false);
      setChangesLoaded(false);
      setManualRefreshing(false);
      setChangesError("");
      setGitMessage("");
      setIsGitRepo(true);
      setChangeMode("unstaged");
      setSelectedChanges(new Set<string>());
      setExpandedChangePath("");
      setDiffPayload(null);
      setDiffLoading(false);
      setDiffError("");
      setOpenTabs(keepSettings ? ["files", "settings"] : defaultTabs());
      setActiveTab(currentView);
      setLastPrimaryTab(currentView);
      syncBrowserTab();
      syncGitTab();
      if (computerSession.state()?.running) addBackgroundTab("desktop");
      if (terminals.data()?.sessions.some((entry) => entry.source === "agent" && entry.status === "running"
        && !dismissedAgentTerminals.has(entry.id))) addBackgroundTab("terminal");
      setActionMenuPath(null);
      setPlusMenuOpen(false);
      setFilePayloads(reconcile({}));
      setFileLoadingByPath(reconcile({}));
      setFileErrorByPath(reconcile({}));
    });
    void softRefresh("event");
  };

  const schedulePoll = () => {
    window.clearTimeout(pollTimer);
    pollTimer = undefined;
    if (disposed || !canQuery() || !canAutoRefresh()) return;
    pollTimer = window.setTimeout(() => {
      pollTimer = undefined;
      void softRefresh("poll");
    }, treeVisible() || fileVisible() || changesVisible() ? pollInterval() : WORKSPACE_IDLE_POLL_MS);
  };

  const scheduleRefresh = (reason: RefreshReason = "event") => {
    if (reason !== "activate" || queuedReason === "activate") queuedReason = reason;
    if (disposed || !canQuery() || !canAutoRefresh()) return;
    if (refreshRunning) {
      refreshPending = true;
      return;
    }
    // Keep a bounded delay even when tool results arrive continuously.
    if (refreshTimer !== undefined) return;
    refreshTimer = window.setTimeout(() => {
      refreshTimer = undefined;
      const nextReason = queuedReason;
      queuedReason = "activate";
      void softRefresh(nextReason);
    }, WORKSPACE_REFRESH_DELAY_MS);
  };

  const softRefresh = async (reason: RefreshReason = "event") => {
    if (!canQuery() || disposed || !canAutoRefresh()) return;
    if (refreshRunning) {
      refreshPending = true;
      if (reason !== "activate" || queuedReason === "activate") queuedReason = reason;
      return;
    }
    window.clearTimeout(refreshTimer);
    refreshTimer = undefined;
    window.clearTimeout(pollTimer);
    pollTimer = undefined;
    refreshRunning = true;
    if (reason === "poll" || reason === "manual") workspaceVersion += 1;
    const targetGeneration = generation;
    const paths = untrack(visibleDirectories);
    // Expansion remains user-owned, including changes made during the request.
    const reloadWithExpansion = async () => {
      if (!treeVisible()) return;
      await loadTree("", targetGeneration);
      for (const path of paths) {
        if (disposed || targetGeneration !== generation || !canAutoRefresh()) return;
        if (!treeVisible()) return;
        if (untrack(visibleDirectories).includes(path)) await loadTree(path, targetGeneration);
      }
    };
    const filePath = fileVisible() ? activeFilePath() : "";
    const diffPath = changesVisible() ? expandedChangePath() : "";
    const discover = reason === "event" || reason === "manual" || !changesLoaded()
      || Date.now() - changesReadAt >= WORKSPACE_IDLE_POLL_MS
      || changesVisible() && (changesVersion !== workspaceVersion || Date.now() - changesReadAt >= pollInterval());
    try {
      await Promise.all([
        reloadWithExpansion(),
        discover ? loadChanges(targetGeneration) : undefined,
        filePath ? loadFile(filePath, targetGeneration) : undefined,
        diffPath ? loadDiff(diffPath, targetGeneration) : undefined,
        changesVisible() && reason !== "activate" ? props.git?.refresh() : undefined,
      ]);
    } finally {
      if (!disposed && targetGeneration === generation) {
        refreshRunning = false;
        lastRefreshAt = Date.now();
        if (refreshPending) {
          refreshPending = false;
          scheduleRefresh(queuedReason);
        }
        schedulePoll();
      }
    }
  };

  const refresh = async () => {
    if (refreshRunning) {
      refreshPending = true;
      queuedReason = "manual";
      return;
    }
    const targetGeneration = generation;
    setManualRefreshing(true);
    try {
      await softRefresh("manual");
    } finally {
      if (targetGeneration === generation) setManualRefreshing(false);
    }
  };

  const reconnectSandboxWorkspace = async () => {
    const ws = effectiveWorkspace();
    if (props.disabled || reconnectingModal() || !ws || !isSandboxBackend(ws.backend)) {
      return;
    }
    setReconnectingModal(true);
    try {
      const payload = await postJson<WorkspaceResolvePayload>(
        "/dashboard-api/workspace/resolve",
        {
          kind: ws.backend,
          thread_id: props.threadId || null,
        },
      );
      props.onWorkingDirChange(payload.workspace);
      const targetGeneration = generation;
      queueMicrotask(() => {
        if (!disposed && targetGeneration === generation) hardRefresh();
      });
      showToast(`${ws.backend} workspace reconnected.`, "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : `Failed to reconnect ${ws.backend} workspace`, "error");
    } finally {
      setReconnectingModal(false);
    }
  };

  const toggleDirectory = (path: string) => {
    const isOpen = Boolean(expandedByPath[path]);
    setExpandedByPath(path, !isOpen);
    if (isOpen || treeLoadingByPath[path]) {
      return;
    }
    void loadTree(path);
  };

  const toggleChangeDiff = (path: string) => {
    if (expandedChangePath() === path) {
      closeChangeDiff();
      return;
    }
    void loadDiff(path);
  };

  const closeChangeDiff = () => {
    diffController.abort();
    diffRequestId += 1;
    diffVersion = -1;
    setExpandedChangePath("");
    setDiffLoading(false);
    setDiffPayload(null);
    setDiffError("");
  };

  const selectChangeMode = (mode: "staged" | "unstaged") => {
    if (changeMode() === mode) return;
    closeChangeDiff();
    setSelectedChanges(new Set<string>());
    setChangeMode(mode);
  };

  const selectChange = (path: string, selected: boolean) => setSelectedChanges(current => {
    const next = new Set(current);
    if (selected) next.add(path);
    else next.delete(path);
    return next;
  });

  const gitChanged = () => {
    workspaceVersion += 1;
    scheduleRefresh("event");
  };

  const stageSelected = async () => {
    const paths = selectedPaths();
    if (!selectionReady() || !paths.length || tooManyPaths()) return;
    const unstage = changeMode() === "staged";
    const result = allSelected()
      ? await props.git?.perform({ action: unstage ? "unstage_all" : "stage_all" })
      : await props.git?.perform({ action: unstage ? "unstage" : "stage", paths });
    if (!result) return;
    setSelectedChanges(new Set<string>());
    closeChangeDiff();
    gitChanged();
  };

  createEffect(on(() => gitStatus()?.revision, () => setSelectedChanges(new Set<string>()), { defer: true }));
  createEffect(on(() => [gitStatus()?.head, gitStatus()?.branch] as const, closeChangeDiff, { defer: true }));

  const openTab = (tab: WorkspaceTab) => {
    setOpenTabs((current) => (current.includes(tab) ? current : [...current, tab]));
    const fullWidth = tab === "browser" || tab === "desktop" || tab === "terminal" || tab === "settings";
    if (!fullWidth || !activeTab().startsWith("file:")) setActiveTab(tab);
    if (!tab.startsWith("file:")) {
      setLastPrimaryTab(tab);
    } else {
      showCollapsedFile();
      if (panelActive()) {
        setOpenTabs((current) => current.includes("files") ? current : ["files", ...current]);
        setLastPrimaryTab("files");
      }
    }
  };

  const openSettings = () => {
    const project = projectId();
    if (!project) return;
    setSettingsProject(project);
    openTab("settings");
    queueMicrotask(() => {
      const tab = document.getElementById(settingsTabId);
      tab?.focus({ preventScroll: true });
      tab?.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
  };

  const selectPrimaryTab = (tab: WorkspaceTab) => {
    if (tab === "settings") {
      openSettings();
      return;
    }
    setLastPrimaryTab(tab);
    if (fileExpanded()) setFileView("split");
    if (!activeTab().startsWith("file:")) setActiveTab(tab);
  };

  const closeTab = (tab: WorkspaceTab, event?: MouseEvent) => {
    event?.stopPropagation();
    if (tab === "settings") {
      if (settingsOwner() && settingsDirty() && !window.confirm("Discard unsaved changes and close project settings?")) return;
      setSettingsProject(undefined);
      setSettingsDirty(false);
      if (event) queueMicrotask(() => settingsTrigger?.focus({ preventScroll: true }));
    }
    if (tab === "browser") dismissedBrowsers.set(props.threadId, browserSession.sessionKey());
    if (tab === "desktop") desktopDismissed = true;
    if (tab === "terminal") {
      for (const entry of terminals.data()?.sessions ?? []) {
        if (entry.source === "agent" && entry.status === "running") dismissedAgentTerminals.add(entry.id);
      }
    }
    if (tab === "git") {
      changesDismissed = true;
      props.git?.dismiss();
    }
    const current = openTabs();
    const nextTabs = current.filter((t) => t !== tab);
    setOpenTabs(nextTabs);

    const remainingFileTabs = nextTabs.filter((t) => t.startsWith("file:"));
    if (remainingFileTabs.length === 0) setFileView("split");

    if (lastPrimaryTab() === tab) {
      setLastPrimaryTab(nextTabs.find((value) => !value.startsWith("file:")) || "files");
    }

    if (activeTab() === tab) {
      if (nextTabs.length > 0) {
        const closedIdx = current.indexOf(tab);
        const nextIdx = Math.max(0, closedIdx - 1);
        const nextTab = nextTabs[nextIdx] || nextTabs[0];
        setActiveTab(nextTab);
        if (!nextTab.startsWith("file:")) {
          setLastPrimaryTab(nextTab);
        }
      } else {
        setActiveTab("" as WorkspaceTab);
      }
    }
  };

  createEffect(on(projectId, (current) => {
    if (settingsProject() && settingsProject() !== current) closeTab("settings");
  }, { defer: true }));

  const openBrowser = () => {
    openTab("browser");
    props.onBrowserOpen?.();
  };

  const openFile = (path: string) => {
    showCollapsedFile();
    const tab = fileTabId(path);
    openTab(tab);
  };

  createEffect(on(() => [treeVisible(), changesVisible(), fileVisible() ? activeFilePath() : "", browserActive(), desktopActive()] as const,
    () => {
      if (canAutoRefresh()) {
        if (fileVisible()) void loadFile(activeFilePath());
        if (changesVisible()) {
          if (expandedChangePath()) void loadDiff(expandedChangePath());
          if (!gitStatus()) void props.git?.refresh();
        }
      }
      scheduleRefresh("activate");
      schedulePoll();
    }, { defer: true }));

  const toggleActionMenu = (path: string, event: MouseEvent) => {
    event.stopPropagation();
    event.preventDefault();
    setActionMenuPath(actionMenuPath() === path ? null : path);
  };

  const closeActionMenu = () => setActionMenuPath(null);

  const requestRename = (entry: WorkspaceTreeEntry, event: MouseEvent) => {
    event.stopPropagation();
    closeActionMenu();
    setRenameTarget(entry);
    setRenameDraft(entry.name);
  };

  const cancelRename = () => {
    setRenameTarget(null);
    setRenameDraft("");
  };
  const confirmRename = async () => {
    const entry = renameTarget();
    if (!entry) {
      return;
    }
    const nextName = renameDraft().trim();
    if (!nextName || nextName === entry.name) {
      cancelRename();
      return;
    }
    setRenaming(true);
    try {
      await postJson("/dashboard-api/workspace/rename", {
        thread_id: props.threadId || null,
        workspace: props.binding || queryWorkspace(),
        path: entry.path,
        new_name: nextName,
      });
      showToast(`Renamed to ${nextName}`, "success");
      const openedPath = entry.path;
      closeTab(fileTabId(openedPath));
      setFilePayloads(openedPath, undefined);
      cancelRename();
      const parentPath = entry.path.split("/").slice(0, -1).join("/") || "";
      await reloadPath(parentPath);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Rename failed", "error");
    } finally {
      setRenaming(false);
    }
  };

  const requestDelete = (entry: WorkspaceTreeEntry, event: MouseEvent) => {
    event.stopPropagation();
    closeActionMenu();
    setDeleteTarget(entry);
  };

  const cancelDelete = () => setDeleteTarget(null);

  const confirmDelete = async () => {
    const entry = deleteTarget();
    if (!entry) {
      return;
    }
    setDeleting(true);
    try {
      await postJson("/dashboard-api/workspace/delete", {
        thread_id: props.threadId || null,
        workspace: props.binding || queryWorkspace(),
        path: entry.path,
      });
      showToast(`Deleted ${entry.name}`, "success");
      const removedPath = entry.path;
      closeTab(fileTabId(removedPath));
      setFilePayloads(removedPath, undefined);
      setDeleteTarget(null);
      const parentPath = entry.path.split("/").slice(0, -1).join("/") || "";
      await reloadPath(parentPath);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Delete failed", "error");
    } finally {
      setDeleting(false);
    }
  };

  const requestCreate = (
    kind: "file" | "directory",
    parentPath: string = "",
    event?: MouseEvent,
  ) => {
    event?.stopPropagation();
    closeActionMenu();
    setCreateTarget({ kind, parentPath });
    setCreateName("");
  };

  const cancelCreate = () => {
    setCreateTarget(null);
    setCreateName("");
  };

  const confirmCreate = async () => {
    const target = createTarget();
    if (!target) {
      return;
    }
    const cleanName = createName().trim();
    if (!cleanName) {
      cancelCreate();
      return;
    }
    setCreating(true);
    try {
      const parent = target.parentPath.replace(/\\/g, "/").replace(/\/+$/, "");
      const fullPath = parent ? `${parent}/${cleanName}` : cleanName;
      await postJson("/dashboard-api/workspace/create-entry", {
        thread_id: props.threadId || null,
        workspace: props.binding || queryWorkspace(),
        path: fullPath,
        kind: target.kind,
      });
      showToast(
        `Created ${target.kind === "directory" ? "folder" : "file"} ${cleanName}`,
        "success",
      );
      cancelCreate();
      if (target.parentPath) {
        setExpandedByPath(target.parentPath, true);
      }
      await reloadPath(target.parentPath);
      if (target.kind === "file") {
        openFile(fullPath);
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Creation failed", "error");
    } finally {
      setCreating(false);
    }
  };

  const copyPath = async (entry: WorkspaceTreeEntry, event: MouseEvent) => {
    event.stopPropagation();
    closeActionMenu();
    try {
      await writeToClipboard(entry.path);
      showToast("Copied path", "success");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Copy failed", "error");
    }
  };

  const updatePlusMenuPosition = () => {
    if (!plusBtnRef) return;
    const rect = plusBtnRef.getBoundingClientRect();
    const menuWidth = 195;
    let left = rect.left;
    if (left + menuWidth > window.innerWidth - 8) {
      left = Math.max(8, window.innerWidth - menuWidth - 8);
    }
    const spaceBelow = window.innerHeight - rect.bottom;
    let top = rect.bottom + 4;
    if (spaceBelow < 150 && rect.top > spaceBelow) {
      top = Math.max(8, rect.top - 140);
    }
    setPlusMenuPos({ top, left });
  };

  createEffect(() => {
    if (!plusMenuOpen()) return;
    updatePlusMenuPosition();
    const handler = () => updatePlusMenuPosition();
    window.addEventListener("scroll", handler, true);
    window.addEventListener("resize", handler);
    onCleanup(() => {
      window.removeEventListener("scroll", handler, true);
      window.removeEventListener("resize", handler);
    });
  });

  const handleDocumentClick = (event: MouseEvent) => {
    const target = event.target as HTMLElement | null;
    if (actionMenuPath() && !target?.closest(".workspace-tree-actions")) {
      closeActionMenu();
    }
    if (plusMenuOpen()) {
      if (plusBtnRef?.contains(target as Node) || plusMenuRef?.contains(target as Node)) {
        return;
      }
      setPlusMenuOpen(false);
    }
  };

  if (typeof document !== "undefined") {
    document.addEventListener("click", handleDocumentClick);
    onCleanup(() => document.removeEventListener("click", handleDocumentClick));
  }

  // Tool completion is the primary signal; polling covers external writes.
  if (typeof window !== "undefined") {
    const handleWorkspaceRefreshEvent = (event: Event) => {
      const custom = event as CustomEvent<WorkspaceEventIdentity>;
      if (!matchesWorkspaceEvent(custom.detail, { thread_id: props.threadId,
        project_id: props.binding?.project_id ?? undefined, project_workspace_id: props.binding?.project_workspace_id ?? undefined,
        backend: queryWorkspace()?.backend, locator: queryWorkspace()?.locator })) return;
      workspaceVersion += 1;
      scheduleRefresh();
    };
    window.addEventListener(CUSTOM_DOM_EVENTS.THREAD_STOP_RUNNING, handleWorkspaceRefreshEvent);
    window.addEventListener(CUSTOM_DOM_EVENTS.WORKSPACE_CHANGED, handleWorkspaceRefreshEvent);
    window.addEventListener(CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED, handleWorkspaceRefreshEvent);
    const handleVisibilityChange = () => setDocumentVisible(document.visibilityState !== "hidden");
    const handleFocus = () => {
      if (Date.now() - lastRefreshAt >= pollInterval()) scheduleRefresh("activate");
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("focus", handleFocus);
    onCleanup(() => {
      window.removeEventListener(CUSTOM_DOM_EVENTS.THREAD_STOP_RUNNING, handleWorkspaceRefreshEvent);
      window.removeEventListener(CUSTOM_DOM_EVENTS.WORKSPACE_CHANGED, handleWorkspaceRefreshEvent);
      window.removeEventListener(CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED, handleWorkspaceRefreshEvent);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("focus", handleFocus);
    });
  }

  createEffect(on(canAutoRefresh, (visible) => {
    if (visible) {
      scheduleRefresh();
    } else {
      window.clearTimeout(refreshTimer);
      refreshTimer = undefined;
      window.clearTimeout(pollTimer);
      pollTimer = undefined;
    }
  }, { defer: true }));

  createEffect(on(() => props.running, () => schedulePoll(), { defer: true }));

  const normalizeWorkspacePath = (p: string | null | undefined): string => {
    if (!p) return "";
    return p.trim().replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
  };

  const workspaceRefreshKey = createMemo(() => {
    const ws = effectiveWorkspace();
    if (!ws) return "";
    const backend = ws.backend || "local";
    const locator = normalizeWorkspacePath(ws.locator);
    const root = typeof ws.metadata?.root === "string" ? normalizeWorkspacePath(ws.metadata.root) : "";
    return `${backend}:${locator}:${root}`;
  });
  createEffect(on(workspaceRefreshKey, hardRefresh));
  createEffect(on(() => [props.git?.context(), props.threadId, props.binding?.runtime_generation] as const, () => {
    setOpenTabs(current => current.filter(tab => tab !== "git"));
    if (lastPrimaryTab() === "git") {
      addBackgroundTab("files");
      setLastPrimaryTab("files");
      if (!activeTab().startsWith("file:")) setActiveTab("files");
    }
    setChangeMode("unstaged");
    setSelectedChanges(new Set<string>());
    closeChangeDiff();
    syncGitTab();
  }, { defer: true }));
  // Apply browser requests queued before lazy loading after the initial reset.
  createEffect(on(() => props.browserRequest, (request) => {
    if (request) openTab("browser");
  }));

  createEffect(on(() => [props.threadId, props.binding?.runtime_generation] as const, ([newTid], previous) => {
    // Keep workspace-owned views while rejecting reads from the previous conversation or runtime.
    generation++;
    requestController.abort();
    requestController = new AbortController();
    treeRequestIds.clear();
    fileRequestIds.clear();
    changesRequestId++;
    diffRequestId++;
    workspaceVersion++;
    refreshRunning = false;
    refreshPending = false;
    batch(() => {
      setTreeLoadingByPath(reconcile({}));
      setFileLoadingByPath(reconcile({}));
      setChangesLoading(false);
      setDiffLoading(false);
      if (previous && newTid !== previous[0]) {
        setOpenTabs(current => current.filter(tab => tab !== "browser"));
        if (lastPrimaryTab() === "browser") {
          addBackgroundTab("files");
          setLastPrimaryTab("files");
          if (!activeTab().startsWith("file:")) setActiveTab("files");
        }
        syncBrowserTab();
      }
    });
    scheduleRefresh();
  }, { defer: true }));

  onCleanup(() => {
    disposed = true;
    generation += 1;
    requestController.abort();
    window.clearTimeout(refreshTimer);
    window.clearTimeout(pollTimer);
  });

  const TreeEntry = (entryProps: { entry: WorkspaceTreeEntry; depth: number }) => {
    const entry = () => entryProps.entry;
    const isOpen = () => Boolean(expandedByPath[entry().path]);
    const isDirectory = () => entry().kind === "directory";
    const isSelected = () => isActiveTab(fileTabId(entry().path));
    const isMenuOpen = () => isActionMenuOpen(entry().path);

    return (
      <>
        <div
          class={`workspace-tree-item ${isMenuOpen() ? "menu-open" : ""}`}
          style={`--depth: ${entryProps.depth};`}
        >
          <button
            class={`workspace-tree-row ${isSelected() ? "active" : ""}`}
            type="button"
            title={entry().path}
            onClick={() => {
              if (isDirectory()) {
                toggleDirectory(entry().path);
              } else {
                openFile(entry().path);
              }
            }}
          >
            <span class="workspace-tree-caret">
              <Show when={isDirectory()}>
                <Show when={isOpen()} fallback={<ChevronRight size={14} />}>
                  <ChevronDown size={14} />
                </Show>
              </Show>
            </span>
            <span class="workspace-tree-icon">
              <Show when={isDirectory()} fallback={<File size={15} />}>
                <Folder size={15} />
              </Show>
            </span>
            <span class="workspace-tree-name">{entry().name}</span>
            <span class="workspace-tree-meta">{formatFileSize(entry().size)}</span>
          </button>
          <div class="workspace-tree-actions">
            <button
              class={`workspace-tree-action ${isMenuOpen() ? "active" : ""}`}
              type="button"
              title="File actions"
              aria-label="File actions"
              aria-haspopup="menu"
              aria-expanded={isMenuOpen()}
              onClick={(event) => toggleActionMenu(entry().path, event)}
            >
              <MoreHorizontal size={14} />
            </button>
            <Show when={isMenuOpen()}>
              <div class="workspace-tree-menu" role="menu">
                <Show when={isDirectory()}>
                  <button
                    class="workspace-tree-menu-item"
                    type="button"
                    role="menuitem"
                    onClick={(event) => requestCreate("file", entry().path, event)}
                  >
                    <FilePlus size={14} />
                    <span>New file</span>
                  </button>
                  <button
                    class="workspace-tree-menu-item"
                    type="button"
                    role="menuitem"
                    onClick={(event) => requestCreate("directory", entry().path, event)}
                  >
                    <FolderPlus size={14} />
                    <span>New folder</span>
                  </button>
                  <div class="workspace-menu-divider" />
                </Show>
                <button
                  class="workspace-tree-menu-item"
                  type="button"
                  role="menuitem"
                  onClick={(event) => requestRename(entry(), event)}
                >
                  <Pencil size={14} />
                  <span>Rename</span>
                </button>
                <button
                  class="workspace-tree-menu-item"
                  type="button"
                  role="menuitem"
                  onClick={(event) => void copyPath(entry(), event)}
                >
                  <Clipboard size={14} />
                  <span>Copy path</span>
                </button>
                <button
                  class="workspace-tree-menu-item workspace-tree-menu-danger"
                  type="button"
                  role="menuitem"
                  onClick={(event) => requestDelete(entry(), event)}
                >
                  <Trash2 size={14} />
                  <span>Delete</span>
                </button>
              </div>
            </Show>
          </div>
        </div>
      </>
    );
  };

  return (
    <aside
      ref={explorerRef}
      class={`workspace-explorer ${isCompact() ? "is-compact" : ""} ${isSplit() ? "is-split" : ""} ${props.fullscreen ? "is-fullscreen" : ""} ${activeTab().startsWith("file:") && !panelActive() ? "has-file-open" : ""} ${splitLayout() && fileExpanded() ? "file-expanded" : ""} ${splitLayout() && fileCollapsed() ? "file-collapsed" : ""}`}
      style={`--workspace-split-sidebar-width: ${sidebarWidth()}px; --workspace-compact-tree-height: ${treeHeight()}px;`}
    >
      <div class="workspace-tabs-bar workspace-primary-tabs-bar">
        <div
          class="workspace-tabs workspace-primary-tabs"
          role="tablist"
          aria-label="Workspace views"
          onWheel={(event: WheelEvent) => {
            if (event.deltaY !== 0) {
              event.preventDefault();
              const container = event.currentTarget as HTMLElement;
              if (container) {
                container.scrollLeft += event.deltaY;
              }
            }
          }}
        >
          <For each={primaryTabs()}>
            {(tab) => {
              const isFiles = tab === "files";
              const isChanges = tab === "git";
              const isSettings = tab === "settings";
              const label = workspaceTabLabels[tab];

              return (
                <div
                  class="workspace-tab"
                  classList={{ active: lastPrimaryTab() === tab, "workspace-settings-tab": isSettings }}
                  id={isSettings ? settingsTabId : undefined}
                  role="tab"
                  tabIndex={0}
                  aria-label={isSettings ? label : undefined}
                  aria-controls={isSettings ? settingsPanelId : undefined}
                  aria-selected={lastPrimaryTab() === tab}
                  onKeyDown={(event) => {
                    if (event.target !== event.currentTarget) return;
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      selectPrimaryTab(tab);
                    }
                  }}
                  onClick={() => selectPrimaryTab(tab)}
                  onAuxClick={(event) => {
                    if (event.button === 1) {
                      event.preventDefault();
                      closeTab(tab, event);
                    }
                  }}
                  title={isFiles ? "Files Explorer" : label}
                >
                  <div class="workspace-tab-icon-slot">
                    <span class="workspace-tab-icon" aria-hidden="true">
                      <Show when={isFiles}>
                        <Folder size={14} />
                      </Show>
                      <Show when={isChanges}>
                        <GitCompare size={14} />
                      </Show>
                      <Show when={tab === "browser"}><Globe size={14} /></Show>
                      <Show when={tab === "desktop"}><Monitor size={14} /></Show>
                      <Show when={tab === "terminal"}><Terminal size={14} /></Show>
                      <Show when={isSettings}><Settings size={14} /></Show>
                    </span>
                    <button
                      class="workspace-tab-close"
                      type="button"
                      title={`Close ${label}`}
                      aria-label={`Close ${label}`}
                      onClick={(event) => closeTab(tab, event)}
                    >
                      <X size={13} />
                    </button>
                  </div>

                  <span class="workspace-tab-label">
                    {label}
                  </span>

                  <Show when={isChanges && changes().length > 0}>
                    <span class="workspace-tab-count">{changes().length}</span>
                  </Show>
                </div>
              );
            }}
          </For>

          <div class="workspace-plus-control">
            <button
              ref={plusBtnRef}
              class={`workspace-tab-plus ${plusMenuOpen() ? "active" : ""}`}
              type="button"
              title="New tab / Add tool"
              aria-label="New tab"
              aria-haspopup="menu"
              aria-expanded={plusMenuOpen()}
              onClick={(event) => {
                event.stopPropagation();
                if (!plusMenuOpen()) {
                  updatePlusMenuPosition();
                  setPlusMenuOpen(true);
                } else {
                  setPlusMenuOpen(false);
                }
              }}
            >
              <Plus size={15} />
            </button>

            <Show when={plusMenuOpen()}>
              <Portal>
                <div
                  ref={plusMenuRef}
                  class="workspace-plus-menu"
                  style={{
                    position: "fixed",
                    top: `${plusMenuPos().top}px`,
                    left: `${plusMenuPos().left}px`,
                  }}
                  role="menu"
                  onClick={(e) => e.stopPropagation()}
                >
                  <button
                    class={`workspace-plus-menu-item ${openTabs().includes("files") ? "is-open" : ""}`}
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      openTab("files");
                      setPlusMenuOpen(false);
                    }}
                  >
                    <Folder size={15} />
                    <span>Files Explorer</span>
                    <Show when={openTabs().includes("files")}>
                      <span class="workspace-menu-pill">Open</span>
                    </Show>
                  </button>
                  <button
                    class={`workspace-plus-menu-item ${openTabs().includes("git") ? "is-open" : ""}`}
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      openTab("git");
                      setPlusMenuOpen(false);
                    }}
                  >
                    <GitCompare size={15} />
                    <span>Git</span>
                    <Show when={changes().length > 0}>
                      <span class="workspace-tab-count">{changes().length}</span>
                    </Show>
                    <Show when={openTabs().includes("git")}>
                      <span class="workspace-menu-pill">Open</span>
                    </Show>
                  </button>
                  <Show when={props.onBrowserResume}>
                    <button class={`workspace-plus-menu-item ${openTabs().includes("browser") ? "is-open" : ""}`}
                      type="button" role="menuitem" onClick={() => { openBrowser(); setPlusMenuOpen(false); }}>
                      <Globe size={15} /><span>Browser</span>
                      <Show when={openTabs().includes("browser")}><span class="workspace-menu-pill">Open</span></Show>
                    </button>
                  </Show>
                  <Show when={desktopLocator()}>
                    <button class={`workspace-plus-menu-item ${openTabs().includes("desktop") ? "is-open" : ""}`}
                      type="button" role="menuitem" onClick={() => { openTab("desktop"); setPlusMenuOpen(false); }}>
                      <Monitor size={15} /><span>Desktop</span>
                      <Show when={openTabs().includes("desktop")}><span class="workspace-menu-pill">Open</span></Show>
                    </button>
                  </Show>
                  <button class={`workspace-plus-menu-item ${openTabs().includes("terminal") ? "is-open" : ""}`}
                    type="button" role="menuitem" onClick={() => { openTab("terminal"); setPlusMenuOpen(false); }}>
                    <Terminal size={15} />
                    <span>Terminal</span>
                    <Show when={openTabs().includes("terminal")}><span class="workspace-menu-pill">Open</span></Show>
                  </button>
                </div>
              </Portal>
            </Show>
          </div>
        </div>

        <div class="workspace-header-actions">
          <Show when={projectId()}>
            <button ref={settingsTrigger} class="workspace-icon-btn workspace-settings-trigger" type="button"
              title="Project settings" aria-label="Project settings" aria-pressed={settingsActive()}
              aria-controls={settingsOwner() ? settingsPanelId : undefined} onClick={openSettings}>
              <Settings size={16} />
            </button>
          </Show>
          <button
            class={`workspace-icon-btn ${manualRefreshing() ? "is-refreshing" : ""}`}
            type="button"
            onClick={refresh}
            disabled={!canQuery() || manualRefreshing()}
            title={manualRefreshing() ? "Refreshing workspace..." : "Refresh workspace"}
            aria-label="Refresh workspace"
          >
            <RefreshCw size={16} />
          </button>
          <Show when={props.onToggleFullscreen}>
            <button
              class="workspace-icon-btn workspace-fullscreen-btn"
              type="button"
              onClick={props.onToggleFullscreen}
              title={props.fullscreen ? "Restore split view (Esc)" : "Expand workspace (hide chat)"}
              aria-label={props.fullscreen ? "Restore split view" : "Expand workspace"}
            >
              <Show when={props.fullscreen} fallback={<Maximize2 size={16} />}>
                <Minimize2 size={16} />
              </Show>
            </button>
          </Show>
          <Show when={props.onCollapse}>
            <button
              class="workspace-icon-btn workspace-collapse-btn workspace-explorer-close-btn"
              type="button"
              onClick={props.onCollapse}
              title="Collapse workspace"
              aria-label="Collapse workspace"
            >
              <PanelRightClose size={19} />
            </button>
          </Show>
        </div>
      </div>

      <Show when={fileTabs().length > 0 && !panelActive()}>
        <div class="workspace-file-tabs-bar">
          <Show when={splitLayout() && fileExpanded()}>
            <button
              class="workspace-icon-btn workspace-file-tab-action-btn workspace-sidebar-toggle-btn"
              type="button"
              title="Show file tree (restore split view)"
              aria-label="Show file tree"
              onClick={() => setFileView("split")}
            >
              <PanelLeftOpen size={14} />
            </button>
          </Show>

          <div
            class="workspace-tabs workspace-file-tabs"
            role="tablist"
            aria-label="Open files"
            onWheel={(event: WheelEvent) => {
              if (event.deltaY !== 0) {
                event.preventDefault();
                const container = event.currentTarget as HTMLElement;
                if (container) {
                  container.scrollLeft += event.deltaY;
                }
              }
            }}
          >
            <For each={fileTabs()}>
              {(tab) => {
                const filePath = fileTabPath(tab);
                return (
                  <div
                    class={`workspace-tab workspace-file-tab ${isActiveTab(tab) ? "active" : ""}`}
                    role="tab"
                    aria-selected={isActiveTab(tab)}
                    onClick={() => {
                      setActiveTab(tab);
                      showCollapsedFile();
                    }}
                    onDblClick={(event) => {
                      event.stopPropagation();
                      if (splitLayout()) toggleFileExpanded();
                    }}
                    onAuxClick={(event) => {
                      if (event.button === 1) {
                        event.preventDefault();
                        closeTab(tab, event);
                      }
                    }}
                    title={filePath}
                  >
                    <div class="workspace-tab-icon-slot">
                      <span class="workspace-tab-icon" aria-hidden="true">
                        <File size={13} />
                      </span>
                      <button
                        class="workspace-tab-close"
                        type="button"
                        title={`Close ${fileName(filePath)}`}
                        aria-label={`Close ${fileName(filePath)}`}
                        onClick={(event) => closeTab(tab, event)}
                      >
                        <X size={12} />
                      </button>
                    </div>

                    <span class="workspace-tab-label">
                      {fileName(filePath)}
                    </span>
                  </div>
                );
              }}
            </For>
          </div>

          <Show when={splitLayout()}>
            <div class="workspace-file-tabs-actions">
              <Switch>
                <Match when={fileExpanded()}>
                  <button
                    class="workspace-icon-btn workspace-file-tab-action-btn"
                    type="button"
                    title="Restore split view"
                    aria-label="Restore split view"
                    onClick={() => setFileView("split")}
                  >
                    <Minimize2 size={13} />
                  </button>
                </Match>
                <Match when={fileCollapsed()}>
                  <button
                    class="workspace-icon-btn workspace-file-tab-action-btn"
                    type="button"
                    title="Expand file view"
                    aria-label="Expand file view"
                    onClick={() => setFileView("split")}
                  >
                    <PanelRightOpen size={13} />
                  </button>
                </Match>
                <Match when={fileView() === "split"}>
                  <button
                    class="workspace-icon-btn workspace-file-tab-action-btn"
                    type="button"
                    title="Expand file view (hide tree)"
                    aria-label="Expand file view"
                    onClick={() => setFileView("expanded")}
                  >
                    <Maximize2 size={13} />
                  </button>
                  <button
                    class="workspace-icon-btn workspace-file-tab-action-btn"
                    type="button"
                    title="Collapse file view (hide preview)"
                    aria-label="Collapse file view"
                    onClick={() => setFileView("collapsed")}
                  >
                    <PanelRightClose size={13} />
                  </button>
                </Match>
              </Switch>
            </div>
          </Show>
        </div>
      </Show>

      <div class="workspace-explorer-body">
        <Show when={openTabs().length === 0}>
          <div class="workspace-empty-view">
            <div class="workspace-empty-icon">
              <Folder size={32} />
            </div>
            <div class="workspace-empty-title">No open tabs</div>
            <div class="workspace-empty-desc">
              Open a workspace tab to get started.
            </div>
            <div class="workspace-empty-actions">
              <button
                class="btn"
                data-variant="primary"
                data-size="sm"
                type="button"
                onClick={() => openTab("files")}
              >
                <Folder size={14} />
                <span>Files Explorer</span>
              </button>
              <button
                class="btn"
                data-size="sm"
                type="button"
                onClick={() => openTab("git")}
              >
                <GitCompare size={14} />
                <span>Git</span>
                <Show when={changes().length > 0}>
                  <span class="workspace-tab-count">{changes().length}</span>
                </Show>
              </button>
              <Show when={props.onBrowserResume}>
                <button class="btn" data-size="sm" type="button" onClick={openBrowser}><Globe size={14} /><span>Browser</span></button>
              </Show>
            </div>
          </div>
        </Show>

        <Show when={props.onBrowserResume && browserMounted() && openTabs().includes("browser")}>
          <section class="workspace-browser-panel workspace-tab-panel" role="tabpanel" aria-label="Browser" hidden={!browserActive()}>
            <Suspense><BrowserPanel session={browserSession} threadId={props.threadId || null} open={props.visible !== false && browserActive()} busy={Boolean(props.running)}
              onOpen={openBrowser} onResume={(payload) => props.onBrowserResume?.(payload)}
              onHandoffChange={(pending, threadId) => props.onBrowserHandoffChange?.(pending, threadId)} /></Suspense>
          </section>
        </Show>
        <Show when={desktopLocator() && desktopMounted() && openTabs().includes("desktop")}>
          <section class="workspace-desktop-panel workspace-tab-panel" role="tabpanel" aria-label="Desktop" hidden={!desktopActive()}>
            <Suspense><WorkspaceDesktop backend={desktopBackend()} locator={desktopLocator()} active={canAutoRefresh() && desktopActive()} compact={isCompact()} /></Suspense>
          </section>
        </Show>
        <Show when={terminalMounted() && openTabs().includes("terminal")}>
          <section class="workspace-terminal-panel workspace-tab-panel" role="tabpanel" aria-label="Terminal" hidden={!terminalActive()}>
            <Show when={terminalQuery()} keyed fallback={<p class="empty compact">Choose a workspace to open a terminal.</p>}>
              {(scope) => <Suspense fallback={<p class="empty compact" role="status">Loading terminal…</p>}>
                <WorkspaceTerminal scope={scope} active={canAutoRefresh() && terminalActive()} terminals={terminals} />
              </Suspense>}
            </Show>
          </section>
        </Show>
        <Show when={settingsOwner()} keyed>{(project) => (
          <section class="workspace-project-settings workspace-tab-panel" id={settingsPanelId} role="tabpanel"
            aria-labelledby={settingsTabId} hidden={!settingsActive()}>
            <Suspense fallback={<div class="empty compact" role="status">Loading project settings...</div>}>
              <WorkspaceProjectSettings projectId={project} projectLabel={props.binding?.scope?.label}
                active={settingsActive() && props.visible !== false} wide={containerWidth() >= 640}
                dirty={settingsDirty()} onDirtyChange={setSettingsDirty} />
            </Suspense>
          </section>
        )}</Show>
        <Show when={openTabs().includes("git")}>
          <section
            class="workspace-section workspace-tab-panel workspace-git-panel"
            role="tabpanel"
            aria-label="Git"
            hidden={lastPrimaryTab() !== "git"}
          >
            <Show when={props.git?.context()} keyed>
              <Show when={props.git}>
                {git => <WorkspaceGitControls git={git()} threadId={props.threadId} onChanged={gitChanged} />}
              </Show>
            </Show>
            <Show when={props.git && gitStatus()}>
              <div class="workspace-git-change-controls">
                <div class="workspace-git-change-modes" role="group" aria-label="Change groups">
                  <button type="button" aria-label="Unstaged changes" aria-pressed={changeMode() === "unstaged"}
                    onClick={() => selectChangeMode("unstaged")}>Unstaged <span>{gitStatus()?.unstaged_count}</span></button>
                  <button type="button" aria-label="Staged changes" aria-pressed={changeMode() === "staged"}
                    onClick={() => selectChangeMode("staged")}>Staged <span>{gitStatus()?.staged_count}</span></button>
                </div>
                <Show when={!props.git?.readOnlyReason()}>
                  <div class="workspace-git-selection">
                    <label>
                      <input type="checkbox" aria-label={changeMode() === "staged" ? "Select all staged files" : "Select all unstaged files"}
                        checked={allSelected()} disabled={props.git?.disabled() || !selectionReady() || !changePaths().length}
                        ref={input => createEffect(() => { input.indeterminate = selectedPaths().length > 0 && !allSelected(); })}
                        onChange={event => setSelectedChanges(event.currentTarget.checked ? new Set(changePaths()) : new Set<string>())} />
                      Select all
                    </label>
                    <button type="button" class="btn" data-size="sm" disabled={props.git?.disabled() || !selectionReady() || !selectedPaths().length || tooManyPaths()}
                      onClick={() => void stageSelected()}>{selectionLabel()}</button>
                  </div>
                  <Show when={tooManyPaths()}>
                    <p class="hint workspace-git-note">Select up to {MAX_SELECTED_GIT_PATHS} files at once or choose Select all.</p>
                  </Show>
                </Show>
              </div>
            </Show>
            <Show when={!props.git?.context() || gitStatus() || (changesLoaded() && isGitRepo())}>
            <Show
              when={!changesLoading() || changesLoaded()}
              fallback={<div class="empty compact">Loading changes...</div>}
            >
              <Show
                when={!changesError()}
                fallback={<div class="empty compact">{changesError()}</div>}
              >
                <Show
                  when={visibleChanges().length > 0}
                  fallback={<div class="empty compact workspace-git-change-empty">{gitStatus()
                    ? changeMode() === "staged" ? "No staged files." : "No unstaged files."
                    : gitMessage() || "No changed files."}</div>}
                >
                  <WorkspaceVirtualList
                    class="workspace-change-list"
                    items={visibleChanges()}
                    itemKey={change => change.path}
                    estimateSize={34}
                    gap={5}
                  >
                      {(change) => (
                        <div
                          class={`workspace-change-item ${isChangeExpanded(change().path) ? "expanded" : ""}`}
                        >
                          <div class="workspace-git-change-row">
                          <Show when={gitStatus() && !props.git?.readOnlyReason() && change().git_path}>
                            {path => <input type="checkbox" aria-label={`Select ${path()}`} checked={selectedChanges().has(path())}
                              disabled={props.git?.disabled()} onChange={event => selectChange(path(), event.currentTarget.checked)} />}
                          </Show>
                          <button
                            class={`workspace-change-row ${isChangeExpanded(change().path) ? "active" : ""}`}
                            type="button"
                            title={change().path}
                            aria-expanded={isChangeExpanded(change().path)}
                            onClick={() => toggleChangeDiff(change().path)}
                          >
                            <span class="workspace-change-caret">
                              <Show
                                when={isChangeExpanded(change().path)}
                                fallback={<ChevronRight size={14} />}
                              >
                                <ChevronDown size={14} />
                              </Show>
                            </span>
                            <span class="workspace-change-path">{change().git_path || change().path}</span>
                            <Show when={!gitStatus() || !(change().index_status?.trim() && change().working_tree_status?.trim())}>
                            <span class="workspace-change-stats">
                              <Show when={change().additions !== undefined}>
                                <span class="workspace-change-additions">
                                  +{change().additions}
                                </span>
                              </Show>
                              <Show when={change().deletions !== undefined}>
                                <span class="workspace-change-deletions">
                                  -{change().deletions}
                                </span>
                              </Show>
                            </span>
                            </Show>
                            <span class={`workspace-change-status ${changeStatus(change())}`}>
                              {statusLabel(changeStatus(change()))}
                            </span>
                          </button>
                          </div>
                          <Show when={isChangeExpanded(change().path)}>
                            <div class="workspace-change-diff">
                              <Show
                                when={!diffLoading() || Boolean(diffPayload())}
                                fallback={<div class="empty compact">Loading diff...</div>}
                              >
                                <Show
                                  when={!diffError()}
                                  fallback={<div class="empty compact">{diffError()}</div>}
                                >
                                  <Show
                                    when={diffPayload()?.diff}
                                    fallback={
                                      <div class="empty compact">
                                        {diffPayload()?.message || "No diff available."}
                                      </div>
                                    }
                                  >
                                    <Suspense><DiffView
                                      diff={diffPayload()?.diff || ""}
                                      path={diffPayload()?.path || change().path}
                                    /></Suspense>
                                    <Show when={diffPayload()?.truncated}>
                                      <div class="hint workspace-hint">Diff truncated.</div>
                                    </Show>
                                  </Show>
                                </Show>
                              </Show>
                            </div>
                          </Show>
                        </div>
                      )}
                  </WorkspaceVirtualList>
                </Show>
              </Show>
            </Show>
            </Show>
            <Show when={!isGitRepo() && !props.git?.context()}>
              <div class="hint workspace-hint">Diff requires a Git workspace.</div>
            </Show>
          </section>
        </Show>

        <Show when={openTabs().includes("files")}>
          <section
            class={`workspace-section workspace-tree-section workspace-tab-panel ${isCompact() && activeTab().startsWith("file:") && treeCollapsed() ? "is-collapsed" : ""}`}
            role="tabpanel"
            hidden={lastPrimaryTab() !== "files"}
          >
            <div class="workspace-tree-toolbar">
              <div
                class="workspace-tree-toolbar-left"
                style={{
                  display: "flex",
                  "align-items": "center",
                  gap: "4px",
                  cursor: activeTab().startsWith("file:") && (isCompact() || isSplit()) ? "pointer" : "default",
                  "user-select": "none",
                }}
                onClick={() => {
                  if (isCompact() && activeTab().startsWith("file:")) {
                    setTreeCollapsed(!treeCollapsed());
                  } else if (splitLayout() && activeTab().startsWith("file:")) {
                    toggleFileExpanded();
                  }
                }}
              >
                <Show when={isCompact() && activeTab().startsWith("file:")}>
                  <button
                    class="workspace-icon-btn workspace-tree-toolbar-btn"
                    type="button"
                    title={treeCollapsed() ? "Expand file tree" : "Collapse file tree"}
                    aria-label={treeCollapsed() ? "Expand file tree" : "Collapse file tree"}
                    onClick={(e) => {
                      e.stopPropagation();
                      setTreeCollapsed(!treeCollapsed());
                    }}
                  >
                    <Show when={treeCollapsed()} fallback={<ChevronDown size={14} />}>
                      <ChevronUp size={14} />
                    </Show>
                  </button>
                </Show>
                <Show when={splitLayout() && activeTab().startsWith("file:")}>
                  <button
                    class="workspace-icon-btn workspace-tree-toolbar-btn"
                    type="button"
                    title={fileExpanded() ? "Expand file tree" : "Collapse file tree (expand file)"}
                    aria-label={fileExpanded() ? "Expand file tree" : "Collapse file tree"}
                    onClick={(e) => {
                      e.stopPropagation();
                      toggleFileExpanded();
                    }}
                  >
                    <Show when={fileExpanded()} fallback={<PanelLeftClose size={14} />}>
                      <PanelLeftOpen size={14} />
                    </Show>
                  </button>
                </Show>
                <span class="workspace-tree-toolbar-title">
                  Files{isCompact() && activeTab().startsWith("file:") && treeCollapsed() ? " (collapsed)" : ""}
                </span>
              </div>
              <div class="workspace-tree-toolbar-actions">
                <button
                  class="workspace-icon-btn workspace-tree-toolbar-btn"
                  type="button"
                  title="New file in workspace root"
                  aria-label="New file"
                  onClick={(event) => requestCreate("file", "", event)}
                >
                  <FilePlus size={15} />
                </button>
                <button
                  class="workspace-icon-btn workspace-tree-toolbar-btn"
                  type="button"
                  title="New folder in workspace root"
                  aria-label="New folder"
                  onClick={(event) => requestCreate("directory", "", event)}
                >
                  <FolderPlus size={15} />
                </button>
              </div>
            </div>
            <Show when={!treeError()} fallback={<div class="empty compact">{treeError()}</div>}>
              <Show
                when={rootEntries().length > 0}
                fallback={
                  <Show
                    when={rootLoaded() || (!treeLoadingByPath[rootPath()] && !treeLoadingByPath[""])}
                    fallback={<div class="empty compact">Loading files...</div>}
                  >
                    <div class="empty compact">
                      <span>No files in workspace.</span>
                      <div class="workspace-empty-tree-actions">
                        <button
                          class="btn"
                          data-variant="primary"
                          data-size="sm"
                          type="button"
                          onClick={(event) => requestCreate("file", "", event)}
                        >
                          <FilePlus size={14} />
                          <span>New file</span>
                        </button>
                        <button
                          class="btn"
                          data-size="sm"
                          type="button"
                          onClick={(event) => requestCreate("directory", "", event)}
                        >
                          <FolderPlus size={14} />
                          <span>New folder</span>
                        </button>
                      </div>
                    </div>
                  </Show>
                }
              >
                <WorkspaceVirtualList
                  class="workspace-tree"
                  items={treeRows()}
                  itemKey={row => row.key}
                  estimateSize={28}
                  busy={isRefreshing()}
                >
                  {row => {
                    const entry = () => {
                      const current = row();
                      return current.kind === "entry" ? current.entry : undefined;
                    };
                    const text = () => {
                      const current = row();
                      return current.kind === "status" ? current.text : "";
                    };
                    return (
                      <Show when={entry()} fallback={<div class="workspace-tree-status" style={`--depth: ${row().depth};`}>{text()}</div>}>
                        {entry => <TreeEntry entry={entry()} depth={row().depth} />}
                      </Show>
                    );
                  }}
                </WorkspaceVirtualList>
              </Show>
            </Show>
          </section>
        </Show>

        <Show when={activeTab().startsWith("file:")}>
          <section class="workspace-section workspace-file-panel workspace-tab-panel" role="tabpanel" hidden={panelActive()}>
            <Show
              when={!fileLoadingByPath[activeFilePath()] || Boolean(activeFilePayload())}
              fallback={<div class="empty compact">Loading file...</div>}
            >
              <Show
                when={!fileErrorByPath[activeFilePath()]}
                fallback={<div class="empty compact">{fileErrorByPath[activeFilePath()]}</div>}
              >
                <Show when={activeFilePayload()}>
                  <Show when={activeFilePayload()?.stale}><p class="hint" role="status">
                    Showing a saved copy. The sandbox is stopped or unavailable.
                    <Show when={activeFilePayload()?.last_saved_at}> Last saved: {new Date(activeFilePayload()!.last_saved_at!).toLocaleString()}.</Show>
                  </p></Show>
                  <WorkspaceFilePreview
                    path={activeFilePath()}
                    content={activeFilePayload()?.content || ""}
                    binary={activeFilePayload()?.binary || false}
                    truncated={activeFilePayload()?.truncated || false}
                    previewUrl={`/dashboard-api/workspace/preview?${workspaceQuery(props.threadId, queryWorkspace(), {
                      path: activeFilePath(), revision: activeFileRevision(),
                    })}`}
                    downloadUrl={`/dashboard-api/workspace/download?${workspaceQuery(props.threadId, queryWorkspace(), { path: activeFilePath() })}`}
                    renderSource={() => <FileCodeView content={activeFilePayload()?.content || ""} path={activeFilePath()} dark={dark()} />}
                    isExpanded={fileExpanded()}
                    onToggleExpand={splitLayout() ? toggleFileExpanded : undefined}
                  />
                </Show>
              </Show>
            </Show>
          </section>
        </Show>

        <Show when={isSplit() && !activeTab().startsWith("file:")}>
          <section class="workspace-section workspace-file-empty-panel workspace-tab-panel" role="tabpanel">
            <div class="workspace-empty-view">
              <div class="workspace-empty-icon">
                <FileCode size={36} />
              </div>
              <div class="workspace-empty-title">No file selected</div>
              <div class="workspace-empty-desc">
                Select a file from the explorer on the left to preview its content and code.
              </div>
            </div>
          </section>
        </Show>

        <Show when={!panelActive() && !fileExpanded() && !fileCollapsed() && ((splitLayout()) || (isCompact() && activeTab().startsWith("file:") && !treeCollapsed()))}>
          <div
            class="workspace-inner-resizer"
            onPointerDown={startInnerResize}
            onDblClick={() => { if (splitLayout()) toggleFileExpanded(); }}
            title={isCompact() ? "Drag to resize tree height" : "Drag to resize / double-click to toggle expand"}
            aria-label={isCompact() ? "Drag to resize tree height" : "Drag to resize / double-click to toggle expand"}
          />
        </Show>
      </div>

      <Dialog
        open={renameTarget() !== null}
        size="sm"
        title="Rename"
        onClose={() => {
          if (!renaming()) {
            cancelRename();
          }
        }}
        footer={
          <div class="row-wrap">
            <button
              class="btn"
              type="button"
              onClick={cancelRename}
              disabled={renaming()}
            >
              Cancel
            </button>
            <button
              class="btn"
              data-variant="primary"
              type="button"
              onClick={() => void confirmRename()}
              disabled={renaming() || !renameDraft().trim()}
            >
              {renaming() ? "Renaming..." : "Rename"}
            </button>
          </div>
        }
      >
        <p class="muted" style="margin-bottom: 8px;" title={renameTarget()?.path}>
          {renameTarget()?.path}
        </p>
        <input
          class="input"
          value={renameDraft()}
          placeholder="New name"
          disabled={renaming()}
          onInput={(event) => setRenameDraft(event.currentTarget.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              void confirmRename();
            }
            if (event.key === "Escape") {
              event.preventDefault();
              cancelRename();
            }
          }}
        />
      </Dialog>

      <Dialog
        open={deleteTarget() !== null}
        size="sm"
        icon={<Trash2 size={17} />}
        variant="danger"
        title={deleteTarget()?.kind === "directory" ? "Delete folder" : "Delete file"}
        onClose={() => {
          if (!deleting()) {
            cancelDelete();
          }
        }}
        footer={
          <div class="row-wrap">
            <button
              class="btn"
              type="button"
              onClick={cancelDelete}
              disabled={deleting()}
            >
              Cancel
            </button>
            <button
              class="btn"
              data-variant="danger"
              type="button"
              onClick={() => void confirmDelete()}
              disabled={deleting()}
            >
              <Trash2 size={15} />
              {deleting() ? "Deleting..." : "Delete"}
            </button>
          </div>
        }
      >
        <p>
          Are you sure you want to delete{" "}
          <span class="mono">{deleteTarget()?.path}</span>?
        </p>
        <Show when={deleteTarget()?.kind === "directory"}>
          <p class="muted" style="margin-top: 8px;">
            All contents inside this folder will be removed.
          </p>
        </Show>
        <p class="muted" style="margin-top: 8px;">This action cannot be undone.</p>
      </Dialog>

      <Dialog
        open={createTarget() !== null}
        size="sm"
        title={createTarget()?.kind === "directory" ? "New folder" : "New file"}
        onClose={() => {
          if (!creating()) {
            cancelCreate();
          }
        }}
        footer={
          <div class="row-wrap">
            <button
              class="btn"
              type="button"
              onClick={cancelCreate}
              disabled={creating()}
            >
              Cancel
            </button>
            <button
              class="btn"
              data-variant="primary"
              type="button"
              onClick={() => void confirmCreate()}
              disabled={creating() || !createName().trim()}
            >
              {creating()
                ? "Creating..."
                : createTarget()?.kind === "directory"
                ? "Create folder"
                : "Create file"}
            </button>
          </div>
        }
      >
        <p class="muted" style="margin-bottom: 8px;">
          Location: <span class="mono">/{createTarget()?.parentPath ? `${createTarget()?.parentPath}/` : ""}</span>
        </p>
        <input
          class="input"
          value={createName()}
          placeholder={
            createTarget()?.kind === "directory"
              ? "Folder name"
              : "File name (e.g. main.py, index.ts)"
          }
          disabled={creating()}
          autofocus
          onInput={(event) => setCreateName(event.currentTarget.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              void confirmCreate();
            }
            if (event.key === "Escape") {
              event.preventDefault();
              cancelCreate();
            }
          }}
        />
      </Dialog>
    </aside>
  );
}
