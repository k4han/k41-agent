import { SelectControl } from "@/components/SelectControl";
import { ChevronDown, ClipboardList, FileDiff, Undo2 } from "lucide-solid";
import { createEffect, createMemo, createSignal, createUniqueId, For, onCleanup, Show } from "solid-js";

import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { ToolCallDiff } from "@/components/ToolCallDiff";
import { apiFetch } from "@/lib/api";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { parseToolDiff } from "@/lib/toolDiff";
import { toolOutputUrl } from "@/lib/toolOutput";
import { sumChangeCounts, type ChangeCounts, type WorkspaceFileEdit, type WorkspaceRunEvidence as Evidence } from "@/lib/workspaceRunEvidence";

const FILE_PREVIEW_LIMIT = 3;

function LineCounts(props: { counts?: ChangeCounts }) {
  return (
    <Show when={props.counts}>
      {(counts) => (
        <span class="workspace-run-counts" aria-label={`${counts().additions} additions, ${counts().deletions} deletions`}>
          <span class="workspace-run-added">+{counts().additions}</span>
          <span class="workspace-run-deleted">-{counts().deletions}</span>
        </span>
      )}
    </Show>
  );
}

function WorkspaceEditDiff(props: { edit: WorkspaceFileEdit; path: string; threadId: string }) {
  const outputUrl = createMemo(() => props.edit.reference && props.threadId
    ? toolOutputUrl(props.threadId, props.edit.reference) : undefined);
  const [loaded, setLoaded] = createSignal<string>();
  const [loadFailed, setLoadFailed] = createSignal(false);

  createEffect(() => {
    const url = outputUrl();
    setLoaded(undefined);
    setLoadFailed(false);
    if (!url) return;
    const controller = new AbortController();
    onCleanup(() => controller.abort());
    void apiFetch<{ content: string }>(url, { signal: controller.signal }).then(({ content }) => {
      if (!controller.signal.aborted) setLoaded(content);
    }).catch(() => {
      if (!controller.signal.aborted) setLoadFailed(true);
    });
  });

  const pending = () => !!outputUrl() && loaded() === undefined && !loadFailed();
  const diff = createMemo(() => pending() ? null : parseToolDiff(loaded() ?? props.edit.content));

  return (
    <Show when={!pending()} fallback={<p class="muted" role="status">Loading diff…</p>}>
      <Show when={loadFailed()}>
        <p class="muted" role="status">Could not load the full diff.</p>
      </Show>
      <Show when={diff()} fallback={<Show when={!loadFailed()}><p class="muted">Diff unavailable.</p></Show>}>
        {(parsed) => <ToolCallDiff diff={parsed()} path={props.path} />}
      </Show>
    </Show>
  );
}

function pauseTranscriptFollowing(element: HTMLElement) {
  element.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.TRANSCRIPT_TOOL_TOGGLE, { bubbles: true }));
}

export function WorkspaceRunEvidence(props: { evidence: Evidence; threadId: string }) {
  const [expanded, setExpanded] = createSignal(false);
  const [selectedPath, setSelectedPath] = createSignal<string>();
  const files = () => props.evidence.files;
  const visibleFiles = createMemo(() => expanded() ? files() : files().slice(0, FILE_PREVIEW_LIMIT));
  const extraFiles = () => files().length - FILE_PREVIEW_LIMIT;
  const total = createMemo(() => sumChangeCounts(files()));
  const selectedFile = createMemo(() => files().find(file => file.path === selectedPath()));
  const fileListId = createUniqueId();
  const fileSelectId = createUniqueId();
  const otherResultsLabel = () => [
    props.evidence.commands.length
      ? `${props.evidence.commands.length} ${props.evidence.commands.length === 1 ? "command" : "commands"}` : "",
    props.evidence.remaining.length ? `${props.evidence.remaining.length} remaining` : "",
  ].filter(Boolean).join(" · ");

  return (
    <section class="workspace-run-evidence" aria-label="Workspace results">
      <Show when={files().length}>
        <div class="workspace-run-header">
          <div class="workspace-run-heading">
            <span class="workspace-run-icon"><FileDiff size={23} aria-hidden="true" /></span>
            <div>
              <div class="workspace-run-title">Edited {files().length} {files().length === 1 ? "file" : "files"}</div>
              <LineCounts counts={total()} />
            </div>
          </div>
          <div class="workspace-run-actions">
            <Button type="button"  variant="ghost" size="sm" disabled title="Undo is unavailable for workspace results">
              Undo <Undo2 size={14} aria-hidden="true" />
            </Button>
            <Button type="button"  size="sm" onClick={(event) => {
              pauseTranscriptFollowing(event.currentTarget);
              setSelectedPath(files()[0].path);
            }}>
              View changes
            </Button>
          </div>
        </div>
        <ul id={fileListId} class="workspace-run-files" aria-label="Changed files">
          <For each={visibleFiles()}>
            {(file) => {
              const filenameStart = file.path.lastIndexOf("/") + 1;
              return (
                <li>
                  <button type="button" class="workspace-run-file" title={file.path} onClick={(event) => {
                    pauseTranscriptFollowing(event.currentTarget);
                    setSelectedPath(file.path);
                  }}>
                    <span class="workspace-run-path">
                      <span class="workspace-run-directory">{file.path.slice(0, filenameStart)}</span>
                      <span class="workspace-run-filename">{file.path.slice(filenameStart)}</span>
                    </span>
                    <LineCounts counts={file.counts} />
                  </button>
                </li>
              );
            }}
          </For>
        </ul>
        <Show when={extraFiles() > 0}>
          <button type="button" class="workspace-run-more" aria-expanded={expanded()} aria-controls={fileListId} onClick={(event) => {
            pauseTranscriptFollowing(event.currentTarget);
            setExpanded(!expanded());
          }}>
            {expanded() ? "Show fewer files" : `Show ${extraFiles()} more ${extraFiles() === 1 ? "file" : "files"}`}
            <ChevronDown size={15} aria-hidden="true" />
          </button>
        </Show>
      </Show>
      <Show when={otherResultsLabel()}>
        <details class="workspace-run-other" onToggle={(event) => {
          if (event.currentTarget.open) pauseTranscriptFollowing(event.currentTarget);
        }}>
          <summary>
            <ClipboardList size={16} aria-hidden="true" />
            {otherResultsLabel()}
            <ChevronDown size={15} aria-hidden="true" />
          </summary>
          <Show when={props.evidence.remaining.length}>
            <ul aria-label="Remaining tasks">
              <For each={props.evidence.remaining}>{(task) => <li>{task}</li>}</For>
            </ul>
          </Show>
          <Show when={props.evidence.commands.length}>
            <ul aria-label="Command results">
              <For each={props.evidence.commands}>{(entry) => (
                <li><code>{entry.command}</code><span>{entry.outcome}</span></li>
              )}</For>
            </ul>
          </Show>
        </details>
      </Show>
      <Dialog open={!!selectedFile()} title="Workspace changes" size="xl" onClose={() => setSelectedPath(undefined)}>
        <Show when={selectedFile()}>
          {(file) => (
            <div class="workspace-run-review">
              <label for={fileSelectId}>Changed file</label>
              <SelectControl id={fileSelectId} ariaLabel="Changed file" value={file().path} onChange={setSelectedPath}
                options={files().map((option) => ({ value: option.path, label: option.path }))} />
              <For each={file().edits}>
                {(edit) => <WorkspaceEditDiff edit={edit} path={file().path} threadId={props.threadId} />}
              </For>
            </div>
          )}
        </Show>
      </Dialog>
    </section>
  );
}
