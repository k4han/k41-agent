import { RefreshCw, Search } from "lucide-solid";
import { createEffect, createMemo, createSignal, For, on, onCleanup, Show } from "solid-js";
import { Dialog } from "@/components/Dialog";
import { Markdown } from "@/components/Markdown";
import { apiFetch, putJson } from "@/lib/api";
import { API_PATHS } from "@/lib/endpoints";
import { skillPackageUrl, skillResourcePath } from "@/lib/skillPackages";
import type { ProjectSkillMode, ProjectSkillPackage, SkillEntry, SkillFileDetail, SkillPackageDetail, SkillPackageSummary } from "@/lib/skillPackages";
import type { WorkspaceRef } from "@/types";

const errorMessage = (error: unknown) => error instanceof Error ? error.message : "Failed to load skills.";

export function ProjectSkills(props: { projectId: number; compact?: boolean; active?: boolean }) {
  const [packages, setPackages] = createSignal<ProjectSkillPackage[]>([]);
  const [search, setSearch] = createSignal("");
  const [loading, setLoading] = createSignal(false);
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal("");
  const [scanError, setScanError] = createSignal<string | null>(null);
  const [notice, setNotice] = createSignal("");
  const [selected, setSelected] = createSignal<SkillPackageSummary | null>(null);
  const busy = () => loading() || saving();
  const url = () => `${API_PATHS.projects}/${props.projectId}/skills`;
  let revision = 0;
  const load = async () => {
    const version = ++revision;
    setLoading(true);
    setError("");
    try {
      const result = await apiFetch<{ packages: ProjectSkillPackage[]; project_scan_error: string | null }>(url(), { cache: "no-store" });
      if (version === revision) {
        setPackages(result.packages);
        setScanError(result.project_scan_error);
      }
    } catch (error) {
      if (version === revision) setError(errorMessage(error));
    } finally { if (version === revision) setLoading(false); }
  };
  const save = async (item: ProjectSkillPackage, mode: ProjectSkillMode) => {
    if (busy() || mode === item.mode) return;
    const version = revision;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      await putJson<void>(`${url()}/${encodeURIComponent(item.id)}`, { mode });
    } catch (cause) {
      if (version === revision) {
        setSaving(false);
        setError(cause instanceof Error ? cause.message : "Failed to save skill availability.");
      }
      return;
    }
    if (version !== revision) return;
    setSaving(false);
    setNotice("Skill availability saved.");
    await load();
  };
  createEffect(on(() => props.projectId, () => {
    setPackages([]);
    setScanError(null);
    setSelected(null);
    setSaving(false);
    setNotice("");
    void load();
  }));
  createEffect(() => { if (props.active === false) setSelected(null); });
  onCleanup(() => { revision += 1; });
  const shown = createMemo(() => {
    const needle = search().trim().toLowerCase();
    return packages().filter((item) => `${item.name} ${item.description} ${item.source.root}/${item.source.directory}`.toLowerCase().includes(needle));
  });

  return <section class="project-skills" classList={{ "project-skills-compact": props.compact }} aria-label="Project skills">
    <div class="projects-toolbar project-skills-toolbar">
      <div class="project-skill-search">
        <Show when={props.compact}><Search size={15} aria-hidden="true" /></Show>
        <input class="input" aria-label="Search skills" placeholder={props.compact ? "Search skills" : "Search skills by name, description, or path"}
          value={search()} onInput={(event) => setSearch(event.currentTarget.value)} />
      </div>
      <button class="btn" type="button" title="Refresh skills" aria-label="Refresh skills" disabled={busy()} onClick={() => void load()}>
        <Show when={props.compact} fallback="Refresh skills"><RefreshCw size={15} /></Show>
      </button>
    </div>
    <Show when={error()}><div class="project-error" role="alert">{error()} <button class="btn" disabled={busy()} onClick={() => void load()}>Retry skills</button></div></Show>
    <Show when={scanError()}><p class="project-error" role="alert">Could not scan project skills. {scanError()}</p></Show>
    <Show when={busy()} fallback={<Show when={notice()}><p role="status">{notice()}</p></Show>}>
      <p role="status">{saving() ? "Saving skill availability..." : "Loading skills..."}</p>
    </Show>
    <div class="projects-list" aria-busy={busy()}>
      <For each={shown()}>{(item) => {
        const invalid = item.diagnostics.some((diagnostic) => diagnostic.severity === "error");
        const status = () => invalid ? "Invalid" : props.compact && item.shadowed ? "Shadowed" : item.enabled ? "Enabled" : "Disabled";
        const path = `${item.source.root}/${item.source.directory}`;
        const availabilityLabel = `Project availability for ${item.name} at ${path}`;
        return <article class="panel project-resource-panel project-skill-card">
          <div class="project-skill-details">
            <div class="project-skill-heading">
              <div class="row-wrap">
                <h2>
                  <Show when={props.compact} fallback={item.name}>
                    <button class="project-skill-name" type="button" aria-haspopup="dialog" onClick={() => setSelected(item)}>{item.name}</button>
                  </Show>
                </h2>
                <span class="badge">{item.source.scope === "project" ? "Project" : "Global"}</span>
                <span class="badge project-skill-status" data-status={status()}>{status()}</span>
                <Show when={!props.compact && item.shadowed}><span class="badge">Shadowed</span></Show>
              </div>
              <Show when={props.compact}>
                <button class="toggle-control" data-state={item.enabled ? "checked" : "unchecked"} type="button" role="switch"
                  aria-checked={item.enabled} aria-label={availabilityLabel} disabled={busy() || invalid}
                  onClick={() => void save(item, item.enabled ? "disabled" : "enabled")}>
                  <span class="toggle-track" aria-hidden="true"><span class="toggle-thumb" /></span>
                </button>
              </Show>
            </div>
            <p>{item.description}</p>
            <p class="project-resource-path mono" title={path}>{path}</p>
            <For each={item.diagnostics}>{(diagnostic) => <p class="hint">{diagnostic.message}</p>}</For>
          </div>
          <Show when={!props.compact}>
            <div class="row-wrap">
              <select class="input project-skill-mode" aria-label={availabilityLabel} disabled={busy()} onChange={(event) => {
                const select = event.currentTarget;
                const mode = select.value as ProjectSkillMode;
                select.value = item.mode;
                void save(item, mode);
              }}>
                <option value="inherit" selected={item.mode === "inherit"}>Inherit ({item.default_enabled ? "enabled" : "disabled"})</option>
                <option value="enabled" selected={item.mode === "enabled"} disabled={invalid}>Enable in project</option>
                <option value="disabled" selected={item.mode === "disabled"}>Disable in project</option>
              </select>
              <button class="btn" type="button" onClick={() => setSelected(item)}>View skill</button>
            </div>
          </Show>
          <Show when={props.compact && item.mode !== "inherit"}>
            <div class="row-wrap">
              <button class="btn" type="button" disabled={busy()}
                title={`Default availability is ${item.default_enabled ? "enabled" : "disabled"}`}
                onClick={() => void save(item, "inherit")}>Use default</button>
            </div>
          </Show>
        </article>;
      }}</For>
    </div>
    <Show when={!loading() && !error() && !shown().length}><p class="empty">{search().trim() ? "No matching skills." : "No project or shared skills found."}</p></Show>
    <Show when={props.active !== false && selected()} keyed>{(item) => <SkillPackageViewer workspace={item.source.workspace} item={item} onClose={() => setSelected(null)} />}</Show>
  </section>;
}

function SkillPackageViewer(props: { workspace?: WorkspaceRef | null; item: SkillPackageSummary; onClose: () => void }) {
  const [detail, setDetail] = createSignal<SkillPackageDetail | null>(null);
  const [source, setSource] = createSignal(false);
  const [loading, setLoading] = createSignal(false);
  const [error, setError] = createSignal("");
  const [directory, setDirectory] = createSignal("");
  const [entries, setEntries] = createSignal<SkillEntry[]>([]);
  const [nextOffset, setNextOffset] = createSignal<number | null>(null);
  const [treeLoading, setTreeLoading] = createSignal(false);
  const [treeError, setTreeError] = createSignal("");
  const [file, setFile] = createSignal<SkillFileDetail | null>(null);
  const [fileLoading, setFileLoading] = createSignal(false);
  const [fileError, setFileError] = createSignal("");
  const [filePath, setFilePath] = createSignal("");
  let alive = true;
  let treeRevision = 0;
  let fileRevision = 0;
  const url = (path: string, options: Record<string, string> = {}) => skillPackageUrl(props.workspace, `/${props.item.id}${path}`, options);
  const loadDetail = async () => {
    setLoading(true); setError("");
    try {
      const result = await apiFetch<{ package: SkillPackageDetail }>(url(""));
      if (alive) setDetail(result.package);
    } catch (error) { if (alive) setError(errorMessage(error)); }
    finally { if (alive) setLoading(false); }
  };
  const browse = async (path: string, offset = 0) => {
    const version = ++treeRevision;
    if (offset === 0) {
      setDirectory(path); setEntries([]); setNextOffset(null); setFile(null); setFilePath(""); setFileError("");
      fileRevision += 1; setFileLoading(false);
    }
    setTreeLoading(true); setTreeError("");
    try {
      const result = await apiFetch<{ entries: SkillEntry[]; next_offset: number | null }>(url("/files", { path, offset: String(offset) }));
      if (!alive || version !== treeRevision) return;
      setEntries((previous) => offset ? [...previous, ...result.entries] : result.entries);
      setNextOffset(result.next_offset);
    } catch (error) { if (alive && version === treeRevision) setTreeError(errorMessage(error)); }
    finally { if (alive && version === treeRevision) setTreeLoading(false); }
  };
  const openFile = async (path: string) => {
    const version = ++fileRevision;
    setFilePath(path); setFile(null); setFileLoading(true); setFileError("");
    try {
      const result = await apiFetch<SkillFileDetail>(skillPackageUrl(props.workspace, skillResourcePath(props.item.id, path)));
      if (alive && version === fileRevision) setFile(result);
    } catch (error) { if (alive && version === fileRevision) setFileError(errorMessage(error)); }
    finally { if (alive && version === fileRevision) setFileLoading(false); }
  };
  const downloadUrl = (path: string) => skillPackageUrl(props.workspace, skillResourcePath(props.item.id, path), { download: "true" });
  createEffect(() => { void loadDetail(); void browse(""); });
  onCleanup(() => { alive = false; });

  return <Dialog open title={props.item.name} subtitle="Read-only skill package" size="xl" onClose={props.onClose}>
    <div class="project-skills">
      <Show when={loading()}><p role="status">Loading skill...</p></Show>
      <Show when={error()}><div class="project-error" role="alert">{error()} <button class="btn" onClick={() => void loadDetail()}>Retry document</button></div></Show>
      <Show when={detail()}>{(current) => <section aria-label="Skill instructions">
        <div class="project-resource-toolbar"><h3>SKILL.md</h3><div class="row-wrap">
          <button class="btn" aria-pressed={source()} onClick={() => setSource(!source())}>{source() ? "Preview skill" : "Skill source"}</button>
          <a class="btn" href={downloadUrl("SKILL.md")} download="SKILL.md">Download SKILL.md</a>
        </div></div>
        <Show when={source() || !current().valid} fallback={<Markdown text={current().body} class="message-markdown" />}>
          <pre class="project-resource-source">{current().content}</pre>
        </Show>
      </section>}</Show>
      <section aria-label="Skill resources" class="project-skills">
        <div class="project-resource-toolbar"><h3>Resources</h3>
          <Show when={directory()}><button class="btn" disabled={treeLoading()} onClick={() => void browse(directory().split("/").slice(0, -1).join("/"))}>Parent directory</button></Show>
        </div>
        <p class="project-resource-path mono">/{directory()}</p>
        <Show when={treeLoading()}><p role="status">Loading resources...</p></Show>
        <Show when={treeError()}><div class="project-error" role="alert">{treeError()} <button class="btn" onClick={() => void browse(directory())}>Retry resources</button></div></Show>
        <div class="project-resource-files">
          <For each={entries()}>{(entry) => <button class="btn" onClick={() => entry.kind === "directory" ? void browse(entry.path) : void openFile(entry.path)}>{entry.kind === "directory" ? "Folder: " : ""}{entry.name}</button>}</For>
          <Show when={!treeLoading() && !treeError() && !entries().length}><p class="empty compact">This directory is empty.</p></Show>
        </div>
        <Show when={nextOffset() !== null}><button class="btn" disabled={treeLoading()} onClick={() => void browse(directory(), nextOffset()!)}>Load more resources</button></Show>
        <Show when={fileLoading()}><p role="status">Loading file...</p></Show>
        <Show when={fileError()}><div class="project-error" role="alert">{fileError()} <button class="btn" onClick={() => void openFile(filePath())}>Retry file</button></div></Show>
        <Show when={file()}>{(current) => <section class="project-resource-file" aria-label="Resource preview">
          <div class="project-resource-toolbar"><h4 class="project-resource-path">{current().path}</h4><a class="btn" href={downloadUrl(current().path)} download={current().path.split("/").pop()}>Download file</a></div>
          <p class="hint">{current().mime_type} · {current().size} bytes</p>
          <Show when={current().content !== null} fallback={<p>No text preview is available. Download the file to view its complete contents.</p>}>
            <pre class="project-resource-source">{current().content}</pre>
          </Show>
        </section>}</Show>
      </section>
    </div>
  </Dialog>;
}
