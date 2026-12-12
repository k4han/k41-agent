import {
  ArrowDown, ArrowDownToLine, ArrowUp, Check, ChevronDown, ExternalLink, GitBranch, GitCommitHorizontal,
  GitPullRequest, Globe, Link2, LockKeyhole, Plus, RefreshCw, Upload,
} from "lucide-solid";
import { createEffect, createSignal, createUniqueId, For, Match, on, onCleanup, Show, Switch } from "solid-js";

import { Dialog } from "@/components/Dialog";
import type { GitCommitAttribution, GitHubOwners, WorkspaceGit, WorkspaceGitAction } from "@/lib/useWorkspaceGit";

const dialogTitles = {
  branch: "Create branch",
  switch_branch: "Switch branch",
  commit: "Commit staged files",
  create_pr: "Create pull request",
  add_remote: "Connect repository",
  create_repo: "Create GitHub repository",
};

type GitDialog = keyof typeof dialogTitles;

export function WorkspaceGitControls(props: { git: WorkspaceGit; threadId: string; onChanged: () => void }) {
  const [dialog, setDialog] = createSignal<GitDialog | null>(null);
  const [branch, setBranch] = createSignal("");
  const [branchChoice, setBranchChoice] = createSignal("");
  const [message, setMessage] = createSignal("");
  const [authorName, setAuthorName] = createSignal("");
  const [authorEmail, setAuthorEmail] = createSignal("");
  const [attribution, setAttribution] = createSignal<GitCommitAttribution>();
  const [base, setBase] = createSignal<string>();
  const [title, setTitle] = createSignal("");
  const [description, setDescription] = createSignal("");
  const [remoteUrl, setRemoteUrl] = createSignal("");
  const [repoName, setRepoName] = createSignal("");
  const [visibility, setVisibility] = createSignal<"private" | "public">("private");
  const [ownerId, setOwnerId] = createSignal("");
  const [owners, setOwners] = createSignal<GitHubOwners>();
  const [ownersError, setOwnersError] = createSignal("");
  const [notice, setNotice] = createSignal<{ text: string; url?: string }>();
  const branchesId = createUniqueId();
  const visibilityId = createUniqueId();
  const status = () => props.git.status();
  const commitAttribution = () => attribution() ?? status()?.commit_attribution ?? "user_only";
  const defaultBranch = () => props.git.receipt()?.default_branch || status()?.default_branch;
  const disabled = () => props.git.disabled();
  const canCommit = () => Boolean(status()?.can_commit && status()?.staged_count);
  const published = () => props.git.receipt()?.published || status()?.published;
  const pullRequestLink = () => props.git.receipt()?.url || status()?.compare_url;
  const hasPullRequestBase = () => {
    const current = status();
    return Boolean(current && (current.default_branch && current.default_branch !== current.branch
      || current.remote_branches.some(name => name !== current.branch)));
  };
  const localBranches = () => (status()?.local_branches ?? []).filter(name => name !== status()?.branch);
  const remoteBranches = () => (status()?.tracking_branches ?? []).filter(name => !status()?.local_branches.includes(name));
  const repoWebUrl = () => status()?.repository ? "https://github.com/" + status()?.repository : "";
  const caption = () => {
    const current = dialog();
    return current ? dialogTitles[current] : "";
  };
  const close = () => { if (!props.git.writing()) setDialog(null); };

  createEffect(on(() => dialog() === "create_repo", open => {
    if (!open) return;
    const controller = new AbortController();
    setOwners(undefined);
    setOwnerId("");
    setOwnersError("");
    void props.git.loadGithubOwners(controller.signal).then(payload => {
      if (controller.signal.aborted) return;
      setOwners(payload);
      if (payload.owners.length === 1) setOwnerId(String(payload.owners[0].installation_id));
    }).catch(err => {
      if (!controller.signal.aborted) setOwnersError(err instanceof Error ? err.message : "Could not load GitHub owners.");
    });
    onCleanup(() => controller.abort());
  }));

  const openDialog = (kind: GitDialog) => {
    props.git.clearError();
    if (kind === "commit") setAttribution(undefined);
    if (kind === "create_repo") setVisibility("private");
    setDialog(kind);
  };

  const openBranch = () => {
    if (!branch()) {
      const suffix = props.threadId.replace(/[^a-z0-9]/gi, "").slice(-10).toLowerCase();
      setBranch("kai/session-" + suffix);
    }
    openDialog("branch");
  };

  const openSwitcher = () => {
    setBranchChoice("");
    openDialog("switch_branch");
  };

  const openPullRequest = () => {
    openDialog("create_pr");
    void props.git.refresh(undefined, true);
  };

  const connectRepository = (url = "") => {
    setRemoteUrl(url);
    openDialog("add_remote");
  };

  const apply = async (action: WorkspaceGitAction) => {
    const oldHead = status()?.head;
    setNotice(undefined);
    const result = await props.git.perform(action);
    if (!result) return false;
    if (result.repository_created) {
      setNotice({ text: "Created " + result.repository, url: result.url });
      setRepoName("");
      setVisibility("private");
    } else if (!result.warning) {
      if (action.action === "fetch") setNotice({ text: "Remote branches fetched." });
      if (action.action === "pull") setNotice({ text: oldHead === result.head ? "Branch is up to date." : "Branch updated." });
      if (action.action === "add_remote") setNotice({ text: "Connected origin." });
    }
    props.onChanged();
    return true;
  };

  const submitDisabled = () => {
    if (disabled()) return true;
    switch (dialog()) {
      case "switch_branch": return !branchChoice();
      case "commit": return !canCommit() || !message().trim();
      case "create_pr": return !status()?.can_push || !title().trim();
      case "add_remote": return !remoteUrl().trim();
      case "create_repo": return !ownerId() || !/^[A-Za-z0-9_.-]{1,100}$/.test(repoName().trim());
      default: return !branch().trim();
    }
  };

  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    if (submitDisabled()) return;
    let action: WorkspaceGitAction;
    switch (dialog()) {
      case "branch":
        action = { action: "branch", branch: branch().trim() };
        break;
      case "switch_branch": {
        const [source, name] = branchChoice().split(":", 2);
        action = { action: "switch_branch", branch: name, track: source === "remote" };
        break;
      }
      case "commit":
        action = {
          action: "commit", message: message().trim(), author_name: authorName().trim(), author_email: authorEmail().trim(),
          attribution: commitAttribution(),
        };
        break;
      case "create_pr":
        action = { action: "create_pr", base: base()?.trim() || defaultBranch(), title: title().trim(), body: description().trim() };
        break;
      case "add_remote":
        action = { action: "add_remote", url: remoteUrl().trim() };
        break;
      case "create_repo":
        action = { action: "create_repo", name: repoName().trim(), installation_id: Number(ownerId()), visibility: visibility() };
        break;
      default:
        return;
    }
    if (!await apply(action)) return;
    if (action.action === "branch") setBranch("");
    if (action.action === "commit") setMessage("");
    if (action.action === "create_pr") {
      setTitle("");
      setDescription("");
      setBase(undefined);
    }
    setDialog(null);
  };

  const refreshButton = () => (
    <button class="btn workspace-git-refresh" data-size="sm" type="button" title="Refresh Git status" aria-label="Refresh Git status"
      disabled={props.git.loading() || props.git.writing() || props.git.blocked()}
      onClick={() => { props.git.clearError(); void props.git.refresh(); props.onChanged(); }}>
      <RefreshCw size={14} />
    </button>
  );

  return (
    <div class="workspace-git-controls">
      <Show when={status()} fallback={
        <div class="workspace-git-empty">
          <span class="workspace-git-empty-icon"><GitBranch size={19} /></span>
          <div class="workspace-git-empty-copy">
            <Switch>
              <Match when={props.git.canInit()}>
                <strong>Start tracking your workspace</strong>
                <p class="hint">Initialize a Git repository to review and commit changes.</p>
                <button class="btn" data-variant="primary" data-size="sm" type="button" disabled={disabled()} onClick={() => void apply({ action: "init" })}>
                  <Plus size={14} /> Initialize Git
                </button>
              </Match>
              <Match when={props.git.readOnlyReason()}><strong>Git is read-only</strong></Match>
              <Match when={props.git.error()}><strong>Git status unavailable</strong></Match>
              <Match when={props.git.blocked()}><strong>Waiting for the workspace to be idle</strong></Match>
              <Match when={props.git.snapshot()}><strong>No Git workspace</strong></Match>
              <Match when={true}><strong role="status">Loading Git status…</strong></Match>
            </Switch>
          </div>
          {refreshButton()}
        </div>
      }>{current => (
        <>
          <div class="workspace-git-header">
            <button class="workspace-git-branch" type="button" title={current().branch || "Detached HEAD"}
              aria-label="Switch branch" disabled={disabled()} onClick={openSwitcher}>
              <GitBranch size={16} /><span>{current().branch || "Detached HEAD"}</span><ChevronDown size={13} />
            </button>
            <Show when={current().head} fallback={<span class="hint">No commits yet</span>}>
              {head => <code class="workspace-git-head" title={head()}>{head().slice(0, 7)}</code>}
            </Show>
            {refreshButton()}
          </div>

          <Show when={current().remote_names.length}>
            <div class="workspace-git-remote">
              <Link2 size={14} class="workspace-git-remote-icon" />
              <select aria-label="Git remote" value={current().remote} disabled={disabled()}
                onChange={event => void props.git.refresh(event.currentTarget.value)}>
                <Show when={!current().remote}><option value="" disabled>Select remote</option></Show>
                <For each={current().remote_names}>{remote => <option value={remote}>{remote}</option>}</For>
              </select>
              <Show when={repoWebUrl()}>
                <a class="workspace-git-repository" title={current().repository} href={repoWebUrl()} target="_blank" rel="noopener noreferrer">
                  <span>{current().repository}</span><ExternalLink size={12} />
                </a>
              </Show>
              <Show when={current().ahead !== null && current().behind !== null && (current().ahead || current().behind)}>
                <span class="workspace-git-sync-status" title={current().upstream || undefined}>
                  <span aria-label={current().ahead + " ahead"}><ArrowUp size={12} />{current().ahead}</span>
                  <span aria-label={current().behind + " behind"}><ArrowDown size={12} />{current().behind}</span>
                </span>
              </Show>
              <Show when={published() && !(current().ahead || current().behind)}>
                <span class="workspace-git-published" role="status"><Check size={13} /> Pushed</span>
              </Show>
            </div>
          </Show>

          <Show when={!props.git.readOnlyReason()}>
            <div class="workspace-git-toolbar">
              <Show when={current().can_commit} fallback={
                <button class="btn" data-variant="primary" data-size="sm" type="button" disabled={disabled()} onClick={openBranch}>
                  <Plus size={14} /> Create branch
                </button>
              }>
                <button class="btn" data-variant={canCommit() ? "primary" : "default"} data-size="sm" type="button"
                  disabled={disabled() || !canCommit()} title="Commit staged files" onClick={() => openDialog("commit")}>
                  <GitCommitHorizontal size={14} /> Commit
                </button>
              </Show>
              <Show when={current().remote_names.length} fallback={
                <>
                  <button class="btn" data-variant={!canCommit() && current().can_commit ? "primary" : "default"} data-size="sm" type="button"
                    disabled={disabled()} onClick={() => openDialog("create_repo")}>
                    <Upload size={14} /> Create GitHub repository
                  </button>
                  <button class="btn" data-size="sm" type="button" disabled={disabled()} onClick={() => connectRepository()}>
                    <Link2 size={14} /> Connect repository
                  </button>
                </>
              }>
                <button class="btn" data-size="sm" type="button" disabled={disabled() || !current().can_fetch}
                  onClick={() => void apply({ action: "fetch" })}><ArrowDownToLine size={14} /> Fetch</button>
                <button class="btn" data-size="sm" type="button" disabled={disabled() || !current().can_pull || !!(current().staged_count || current().unstaged_count)}
                  title={current().can_pull ? "Pull with fast-forward only. Requires a clean working tree." : "Pull requires an upstream branch on this remote."}
                  onClick={() => void apply({ action: "pull" })}><ArrowDown size={14} /> Pull</button>
                <button class="btn" data-variant={current().can_push && !canCommit() && !published() ? "primary" : "default"} data-size="sm" type="button"
                  disabled={disabled() || !current().can_push} onClick={() => void apply({ action: "push" })}>
                  <ArrowUp size={14} /> Push
                </button>
              </Show>
            </div>
            <Show when={current().repository}>
              <div class="workspace-git-links">
                <Show when={current().pr_mode === "app" && !props.git.receipt()?.number && hasPullRequestBase()}>
                  <button class="btn" data-size="sm" type="button" disabled={disabled() || !current().can_push} onClick={openPullRequest}>
                    <GitPullRequest size={14} /> Create pull request
                  </button>
                </Show>
                <Show when={current().pr_mode === "browser" && current().can_push && !pullRequestLink()}>
                  <button class="btn" data-size="sm" type="button" disabled={disabled()} onClick={() => void props.git.refresh(undefined, true)}>
                    Check remote
                  </button>
                </Show>
                <Show when={pullRequestLink()}>{url => (
                  <a class="btn" data-size="sm" href={url()} target="_blank" rel="noopener noreferrer"><ExternalLink size={13} />
                    {props.git.receipt()?.number ? "View pull request #" + props.git.receipt()?.number : "Open on GitHub"}
                  </a>
                )}</Show>
                <Show when={current().github_app_available && current().pr_mode === "browser"
                    && current().remote === "origin" && current().remote_names.length === 1}>
                  <button class="btn" data-size="sm" type="button" disabled={disabled()} onClick={() => connectRepository(repoWebUrl() + ".git")}>
                    Connect GitHub App
                  </button>
                </Show>
              </div>
            </Show>
          </Show>
        </>
      )}</Show>

      <Show when={props.git.readOnlyReason()}>
        {reason => <p class="hint workspace-git-note">{reason()}</p>}
      </Show>
      <Show when={props.git.writing()}><p class="hint workspace-git-note" role="status">Applying Git changes…</p></Show>
      <Show when={notice()}>{update => (
        <p class="workspace-git-note workspace-git-notice" role="status">
          <Check size={14} />
          <Show when={update().url} fallback={update().text}>{url => (
            <a href={url()} target="_blank" rel="noopener noreferrer">{update().text}<ExternalLink size={12} /></a>
          )}</Show>
        </p>
      )}</Show>
      <Show when={props.git.warning()}>{warning => <p class="workspace-git-note workspace-git-warning" role="status">{warning()}</p>}</Show>
      <Show when={!dialog() && props.git.error()}><p class="workspace-git-note workspace-git-error" role="alert">{props.git.error()}</p></Show>

      <Dialog open={!!dialog()} onClose={close} title={caption()} size="sm">
        <form class="workspace-git-form" onSubmit={submit}>
          <fieldset disabled={disabled()}>
            <Switch>
              <Match when={dialog() === "branch"}>
                <label>Branch name<input required value={branch()} maxLength={255} onInput={event => setBranch(event.currentTarget.value)} /></label>
              </Match>
              <Match when={dialog() === "switch_branch"}>
                <label>Branch
                  <select required value={branchChoice()} onChange={event => setBranchChoice(event.currentTarget.value)}>
                    <option value="">Select a branch</option>
                    <Show when={localBranches().length}>
                      <optgroup label="Local">
                        <For each={localBranches()}>{name => <option value={"local:" + name}>{name}</option>}</For>
                      </optgroup>
                    </Show>
                    <Show when={remoteBranches().length}>
                      <optgroup label="Remote tracking">
                        <For each={remoteBranches()}>{name => <option value={"remote:" + name}>{status()?.remote}/{name}</option>}</For>
                      </optgroup>
                    </Show>
                  </select>
                </label>
                <Show when={!localBranches().length && !remoteBranches().length}>
                  <p class="hint workspace-git-note">Create a branch or fetch an existing remote branch.</p>
                </Show>
              </Match>
              <Match when={dialog() === "commit"}>
                <label>Commit message<textarea required rows={3} maxLength={4096} value={message()}
                  onInput={event => setMessage(event.currentTarget.value)} /></label>
                <Show when={!status()?.author_configured}>
                  <label>Author name<input required value={authorName()} onInput={event => setAuthorName(event.currentTarget.value)} /></label>
                  <label>Author email<input type="email" required value={authorEmail()} onInput={event => setAuthorEmail(event.currentTarget.value)} /></label>
                </Show>
                <label>Commit attribution
                  <select value={commitAttribution()} onChange={event =>
                    setAttribution(event.currentTarget.value === "user_and_bot" ? "user_and_bot" : "user_only")}>
                    <option value="user_only">User only</option>
                    <option value="user_and_bot">User + bot</option>
                  </select>
                </label>
                <Show when={commitAttribution() === "user_and_bot" && status()?.bot_coauthor}>
                  {coauthor => <p class="hint workspace-git-note">Co-author · {coauthor()}</p>}
                </Show>
                <p class="hint workspace-git-note"><a href="/settings/config" target="_blank" rel="noopener noreferrer">Default Git settings</a></p>
              </Match>
              <Match when={dialog() === "create_pr"}>
                <p class="hint workspace-git-note">{status()?.repository} · {status()?.branch}</p>
                <label>Base branch<input list={branchesId} value={base() ?? defaultBranch() ?? ""}
                  onInput={event => setBase(event.currentTarget.value)} /></label>
                <datalist id={branchesId}>
                  <For each={status()?.remote_branches}>{name => <Show when={name !== status()?.branch}><option value={name} /></Show>}</For>
                </datalist>
                <label>Title<input required maxLength={256} value={title()} onInput={event => setTitle(event.currentTarget.value)} /></label>
                <label>Description<textarea rows={4} maxLength={4096} value={description()} onInput={event => setDescription(event.currentTarget.value)} /></label>
              </Match>
              <Match when={dialog() === "add_remote"}>
                <label>Repository URL
                  <input required value={remoteUrl()} placeholder="https://github.com/owner/repository.git"
                    onInput={event => setRemoteUrl(event.currentTarget.value)} />
                </label>
                <p class="hint workspace-git-note">Use an HTTPS or SSH URL. The remote will be named origin.</p>
              </Match>
              <Match when={dialog() === "create_repo"}>
                <Switch>
                  <Match when={ownersError()}>{error => <p class="workspace-git-note workspace-git-error" role="alert">{error()}</p>}</Match>
                  <Match when={!owners()}><p class="hint workspace-git-note" role="status">Loading GitHub owners…</p></Match>
                  <Match when={owners()?.reason}>{reason => (
                    <p class="hint workspace-git-note">{reason()} <a href="/settings/connections/github">GitHub settings</a></p>
                  )}</Match>
                </Switch>
                <label>Owner
                  <select required value={ownerId()} disabled={!owners()?.owners.length}
                    onChange={event => setOwnerId(event.currentTarget.value)}>
                    <option value="">Select a GitHub owner</option>
                    <For each={owners()?.owners}>{owner => (
                      <option value={String(owner.installation_id)}>{owner.login}</option>
                    )}</For>
                  </select>
                </label>
                <label>Repository name
                  <input required maxLength={100} value={repoName()} placeholder="my-project"
                    onInput={event => setRepoName(event.currentTarget.value)} />
                </label>
                <fieldset class="workspace-git-visibility">
                  <legend>Visibility</legend>
                  <label>
                    <input type="radio" name={visibilityId} value="private" checked={visibility() === "private"}
                      onChange={() => setVisibility("private")} />
                    <LockKeyhole size={15} /> Private
                  </label>
                  <label>
                    <input type="radio" name={visibilityId} value="public" checked={visibility() === "public"}
                      onChange={() => setVisibility("public")} />
                    <Globe size={15} /> Public
                  </label>
                </fieldset>
              </Match>
            </Switch>
          </fieldset>
          <Show when={props.git.error()}><p class="workspace-git-note workspace-git-error" role="alert">{props.git.error()}</p></Show>
          <div class="workspace-git-form-actions">
            <Show when={dialog() === "switch_branch"}>
              <button class="btn workspace-git-create-branch" type="button" disabled={disabled()} onClick={openBranch}>
                <Plus size={14} /> Create branch
              </button>
            </Show>
            <button type="button" class="btn" disabled={props.git.writing()} onClick={close}>Cancel</button>
            <button type="submit" class="btn" data-variant="primary" disabled={submitDisabled()}>{caption()}</button>
          </div>
        </form>
      </Dialog>
    </div>
  );
}
