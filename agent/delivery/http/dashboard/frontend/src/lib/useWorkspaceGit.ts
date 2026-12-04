import { batch, createEffect, createMemo, createSignal, on, onCleanup } from "solid-js";

import { apiFetch } from "@/lib/api";
import { WORKSPACE_REFRESH_DELAY_MS } from "@/lib/workspaceRefresh";

type GitSnapshot = {
  data_source?: "live" | "saved";
  read_only_reason: string;
  work_pending: boolean;
};

export type GitCommitAttribution = "user_only" | "user_and_bot";

export type WorkspaceGitStatus = GitSnapshot & {
  is_git_repo: true;
  revision: string;
  branch: string;
  head: string;
  upstream: string;
  ahead: number | null;
  behind: number | null;
  staged_count: number;
  unstaged_count: number;
  remote_names: string[];
  remote: string;
  can_commit: boolean;
  can_push: boolean;
  can_fetch: boolean;
  can_pull: boolean;
  local_branches: string[];
  tracking_branches: string[];
  github_app_available: boolean;
  remote_branches: string[];
  default_branch: string;
  author_configured: boolean;
  commit_attribution: GitCommitAttribution;
  bot_coauthor: string;
  pr_mode: "app" | "browser" | "";
  repository: string;
  published: boolean;
  compare_url?: string;
};

type WorkspaceGitSnapshot = WorkspaceGitStatus | (GitSnapshot & {
  is_git_repo: false;
  can_init?: boolean;
  revision?: string;
});

export type GitHubOwner = { installation_id: number; login: string; account_type: "User" | "Organization" };
export type GitHubOwners = { owners: GitHubOwner[]; reason: string };

export type WorkspaceGitAction =
  | { action: "stage" | "unstage"; paths: string[] }
  | { action: "init" | "stage_all" | "unstage_all" | "fetch" | "pull" | "push" }
  | { action: "branch"; branch: string }
  | { action: "switch_branch"; branch: string; track: boolean }
  | { action: "add_remote"; url: string }
  | { action: "create_repo"; installation_id: number; name: string; visibility: "private" | "public" }
  | { action: "commit"; message: string; author_name?: string; author_email?: string; attribution?: GitCommitAttribution }
  | { action: "create_pr"; base?: string; title?: string; body?: string };

type GitActionResult = {
  head?: string;
  branch?: string;
  published?: boolean;
  url?: string;
  number?: number;
  remote?: string;
  warning?: string;
  repository_created?: boolean;
  repository?: string;
  default_branch?: string;
  remote_branches?: string[];
  persistence?: { saved: boolean } | null;
};

export type WorkspaceGit = ReturnType<typeof useWorkspaceGit>;

const gitApi = "/dashboard-api/workspace/git";

export function useWorkspaceGit(options: {
  threadId: () => string;
  workspaceKey: () => string;
  running: () => boolean;
  blocked: () => boolean;
}) {
  const context = createMemo(() => options.threadId() ? `${options.threadId()}\0${options.workspaceKey()}` : "");
  const [snapshot, setSnapshot] = createSignal<WorkspaceGitSnapshot | null>(null);
  const status = createMemo(() => {
    const value = snapshot();
    return value?.is_git_repo ? value : null;
  });
  const [attention, setAttention] = createSignal(false);
  const [loading, setLoading] = createSignal(false);
  const [writing, setWriting] = createSignal(false);
  const [error, setError] = createSignal("");
  const [warning, setWarning] = createSignal("");
  const [receipt, setReceipt] = createSignal<(GitActionResult & { remote: string; checkoutHead: string; checkoutBranch: string }) | null>(null);
  const currentReceipt = createMemo(() => {
    const value = receipt();
    const current = status();
    return value && current && value.remote === current.remote && value.checkoutHead === current.head
      && value.checkoutBranch === current.branch ? value : null;
  });
  let controller = new AbortController();
  let readKey = "";
  let pending: Promise<WorkspaceGitSnapshot | null> | undefined;
  let discoverWhenIdle = true;
  let contextRevision = 0;

  createEffect(on(context, () => {
    contextRevision += 1;
    controller.abort();
    controller = new AbortController();
    pending = undefined;
    discoverWhenIdle = true;
    batch(() => {
      setSnapshot(null);
      setAttention(false);
      setLoading(false);
      setWriting(false);
      setError("");
      setWarning("");
      setReceipt(null);
    });
  }));

  const read = (remote = status()?.remote || "", checkRemote = false) => {
    const scope = context();
    if (!scope) return Promise.resolve(null);
    const query = new URLSearchParams({ thread_id: options.threadId() });
    if (remote) query.set("remote", remote);
    if (checkRemote) query.set("check_remote", "true");
    const key = query.toString();
    if (pending && readKey === key) return pending;
    controller.abort();
    controller = new AbortController();
    const signal = controller.signal;
    readKey = key;
    setLoading(true);
    const request = apiFetch<WorkspaceGitSnapshot>(`${gitApi}/status?${key}`, { signal })
      .then(value => {
        if (signal.aborted || scope !== context()) return null;
        setSnapshot(value);
        if (!value.work_pending) setAttention(false);
        return value;
      })
      .finally(() => {
        if (pending === request) {
          pending = undefined;
          setLoading(false);
        }
      });
    pending = request;
    return request;
  };

  const refresh = async (remote?: string, checkRemote = false) => {
    if (!context() || options.blocked() || writing()) return;
    const scope = context();
    try {
      if (remote !== undefined || checkRemote) setError("");
      await read(remote, checkRemote);
    } catch (err) {
      if (scope === context() && !(err instanceof DOMException && err.name === "AbortError")) {
        setError(err instanceof Error ? err.message : "Could not load Git status.");
      }
    }
  };

  createEffect(on([context, options.running, options.blocked], ([scope, running, blocked]) => {
    if (running) {
      discoverWhenIdle = true;
      controller.abort();
      pending = undefined;
      setLoading(false);
    }
    if (!scope || blocked || running || !discoverWhenIdle) return;
    const timer = window.setTimeout(async () => {
      try {
        const value = await read();
        if (value && scope === context() && !options.blocked() && !options.running()) {
          discoverWhenIdle = false;
          setAttention(Boolean(value.is_git_repo && value.work_pending));
        }
      } catch {
        // Git discovery should not interrupt the conversation. The tab can refresh explicitly.
      }
    }, WORKSPACE_REFRESH_DELAY_MS);
    onCleanup(() => window.clearTimeout(timer));
  }));

  const readOnlyReason = () => snapshot()?.read_only_reason || "";
  const canInit = createMemo(() => {
    const current = snapshot();
    return Boolean(current && !current.is_git_repo && current.can_init);
  });
  const blocked = () => options.running() || options.blocked();
  const disabled = () => blocked() || loading() || writing() || !snapshot()?.revision || !!readOnlyReason();
  const loadGithubOwners = (signal: AbortSignal) => apiFetch<GitHubOwners>(
    `${gitApi}/github-owners?${new URLSearchParams({ thread_id: options.threadId() })}`, { signal },
  );

  const perform = async (action: WorkspaceGitAction): Promise<GitActionResult | null> => {
    const current = snapshot();
    if (!current?.revision || disabled()) return null;
    const allowed = action.action === "init" ? canInit() : current.is_git_repo;
    if (!allowed) return null;
    const scope = context();
    const revision = contextRevision;
    const remote = current.is_git_repo ? current.remote : "";
    let nextRemote = remote;
    const isCurrent = () => context() === scope && contextRevision === revision;
    batch(() => { setWriting(true); setError(""); setWarning(""); });
    try {
      const result = await apiFetch<GitActionResult>(`${gitApi}/actions`, {
        method: "POST", json: { ...action, thread_id: options.threadId(), remote, revision: current.revision },
      });
      if (!isCurrent()) return null;
      if (result.published && current.is_git_repo) {
        setReceipt({ ...result, remote, checkoutHead: current.head, checkoutBranch: current.branch });
      }
      nextRemote = result.remote ?? remote;
      setWarning([result.warning, result.persistence?.saved === false ? "Git changes were applied. Retry saving the workspace." : ""]
        .filter(Boolean).join(" "));
      return result;
    } catch (err) {
      if (isCurrent()) setError(err instanceof Error ? err.message : "Git could not complete the operation.");
      return null;
    } finally {
      if (isCurrent()) {
        try {
          await read(nextRemote);
        } catch {
          // The write result is independent of a failed refresh.
          if (isCurrent()) batch(() => {
            setWarning(warning() || "Refresh Git before making another change.");
            setSnapshot(current => current ? { ...current, revision: "" } : current);
          });
        }
        if (isCurrent()) setWriting(false);
      }
    }
  };

  onCleanup(() => {
    contextRevision += 1;
    controller.abort();
  });
  return { context, snapshot, status, attention, loading, writing, error, warning, readOnlyReason, canInit, disabled, blocked, receipt: currentReceipt,
    refresh, perform, loadGithubOwners, clearError: () => setError(""), dismiss: () => setAttention(false) };
}
