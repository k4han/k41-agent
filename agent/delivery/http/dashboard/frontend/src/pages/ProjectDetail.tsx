import "@/styles/routes/projects.css";

import { A, useNavigate, useParams, useSearchParams } from "@solidjs/router";
import { createEffect, createSignal, For, onCleanup, onMount, Show } from "solid-js";
import { Button } from "@/components/Button";
import { AppShell } from "@/components/AppShell";
import { ProjectGeneral } from "@/components/ProjectGeneral";
import { ProjectInstructions } from "@/components/ProjectInstructions";
import { ProjectSkills } from "@/components/ProjectSkills";
import { ProjectSecrets } from "@/components/ProjectSecrets";
import { ProjectBrowserProfiles } from "@/components/ProjectBrowserProfiles";
import { ProjectLocalSync } from "@/components/ProjectLocalSync";
import { WorkspaceHostMirror } from "@/components/WorkspaceHostMirror";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { WorkspaceStorageStatus } from "@/components/WorkspaceStorageStatus";
import { runtimeTransitionBusy } from "@/lib/useWorkspaceRuntime";
import { useToast } from "@/components/Toast";
import { apiFetch, postJson } from "@/lib/api";
import { API_PATHS } from "@/lib/endpoints";
import { projectChatState, prepareProjectChatWorkspace, renameProject } from "@/lib/projects";
import { sameJsonValue } from "@/lib/utils";
import { useVisibleInterval } from "@/lib/useVisibleInterval";
import type { ProjectSummary } from "@/types";

const RESOURCE_TABS = [
  { id: "general", label: "General" },
  { id: "instructions", label: "AGENTS.md" },
  { id: "skills", label: "Skills" },
  { id: "secrets", label: "Secrets" },
  { id: "browser", label: "Browser" },
];

export function ProjectDetailPage() {
  const params = useParams<{ projectId: string }>();
  const [query] = useSearchParams();
  const navigate = useNavigate();
  const { showToast } = useToast();
  const [project, setProject] = createSignal<ProjectSummary | null>(null);
  const [loading, setLoading] = createSignal(false);
  const [error, setError] = createSignal("");
  const [opening, setOpening] = createSignal(false);
  const [saving, setSaving] = createSignal(false);
  let revision = 0;
  const tab = () => RESOURCE_TABS.find((item) => item.id === query.tab)?.id ?? "instructions";
  const load = async (keepProject = false) => {
    const version = ++revision;
    if (!keepProject) setProject(null);
    setLoading(true); setError("");
    try {
      const result = await apiFetch<ProjectSummary>(`${API_PATHS.projects}/${encodeURIComponent(params.projectId)}`);
      if (version === revision) setProject(result);
    } catch (error) {
      if (version === revision) setError(error instanceof Error ? error.message : "Failed to load project.");
    } finally { if (version === revision) setLoading(false); }
  };
  createEffect(() => { params.projectId; void load(); });
  onCleanup(() => { revision += 1; });
  onMount(() => {
    const refreshMirror = () => { if (!saving() && !loading() && !opening()) void load(true); };
    window.addEventListener(CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED, refreshMirror);
    onCleanup(() => window.removeEventListener(CUSTOM_DOM_EVENTS.WORKSPACE_FILES_CHANGED, refreshMirror));
  });
  let polling = false;
  useVisibleInterval(async () => {
    const current = project();
    if (!current || polling || saving() || loading() || opening()) return;
    polling = true;
    const version = revision;
    try {
      const result = await apiFetch<ProjectSummary>(`${API_PATHS.projects}/${current.id}`);
      if (version === revision && document.visibilityState !== "hidden"
        && !saving() && !loading() && !opening() && !sameJsonValue(project(), result)) setProject(result);
    } catch { /* Keep the current editor and last known storage state. */ }
    finally { polling = false; }
  }, 5000);
  const openChat = async () => {
    if (opening() || !project()) return;
    const current = project()!;
    const version = revision;
    setOpening(true);
    try {
      const workspace = await prepareProjectChatWorkspace(current.workspace.execution, current.id);
      if (version === revision) navigate("/chat", { state: projectChatState(workspace) });
    } catch (error) {
      if (version === revision) {
        showToast(error instanceof Error ? error.message : "Workspace is unavailable.", "error");
        void load(true);
      }
    } finally { setOpening(false); }
  };

  const projectAction = async (action: string, body: Record<string, unknown> = {}) => {
    if (saving() || !project()) return;
    setSaving(true);
    try {
      await postJson(`${API_PATHS.projects}/${project()!.id}/${action}`, body);
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Project operation failed.", "error");
    } finally { setSaving(false); void load(true); }
  };

  const saveName = async (label: string) => {
    const current = project();
    if (!current || saving() || loading()) return;
    const version = ++revision;
    setSaving(true);
    try {
      const result = await renameProject(current.id, label);
      if (version === revision) setProject(result);
    } finally { setSaving(false); }
  };

  return <AppShell
    title={project()?.label || "Project"}
    subtitle={project()?.workspace.execution.locator}
    backHref="/projects"
    breadcrumbSegments={[
      { label: "Projects", href: "/projects" },
      { label: project()?.label || "Project" },
    ]}
    actions={<Show when={project()}>{(current) => <div class="row-wrap">
      <A class="btn" href={`/history?workspace=${encodeURIComponent(current().key)}`}>View history</A>
      <Button type="submit" variant="primary" disabled={opening()} onClick={() => void openChat()}>{opening() ? "Preparing workspace..." : "New chat"}</Button>
    </div>}</Show>}>
    <div class="projects-page project-detail">
      <Show when={loading()}><p role="status">Loading project...</p></Show>
      <Show when={error()}><div class="project-error" role="alert">{error()} <Button type="submit" onClick={() => void load()}>Retry project</Button></div></Show>
      <Show when={project()}>{(current) => <>
        <p class="project-status">{current().workspace.execution.backend} · {current().status}</p>
        <WorkspaceStorageStatus name={current().workspace_name} execution={current().workspace.execution}
          localLink={current().local_link} />
        <Show when={current().persistence}>{(saved) => <div class="project-storage-status" role="status">
          <strong>{current().runtime?.status === "restoring" ? "Restoring files" : saved().status === "clean" ? "Saved" : saved().status === "error" ? "Save failed" : "Unsaved changes"}</strong>
          <Show when={saved().last_saved_at}><span>Last saved: {new Date(saved().last_saved_at!).toLocaleString()}</span></Show>
          <Show when={saved().last_error}><p role="alert">{saved().last_error}</p></Show>
          <Button type="submit" disabled={saving()} onClick={() => void projectAction("checkpoint")}>{saving() ? "Saving..." : saved().status === "error" ? "Retry save" : "Save now"}</Button>
        </div>}</Show>
        <Show when={current().sync_policy !== "manual_apply" && current().host_mirror}>{(state) => <WorkspaceHostMirror state={state()} projectId={current().id}
          workspaceId={current().workspace.project_workspace_id} generation={current().runtime?.generation}
          disabled={saving() || runtimeTransitionBusy(current().runtime || null)} />}</Show>
        <Show when={(current().sync_policy === "manual_apply" || !current().host_mirror)
          && (current().local_link ? current().local_link!.status !== "active" : current().sync_policy === "manual_apply" && current().workspace.execution.backend !== "local")
          && current().runtime}>{(runtime) => <ProjectLocalSync
          projectId={current().id} workspaceId={current().workspace.project_workspace_id}
          generation={runtime().generation} localLink={current().local_link!}
          disabled={saving() || runtimeTransitionBusy(runtime())}
          onApplied={() => void load(true)} />}</Show>
        <Show when={current().migration_status && current().migration_status !== "ready"}>
          <section class="project-storage-status" aria-label="Workspace migration">
            <h2>Choose the main workspace</h2>
            <p>Existing workspace copies are preserved separately. Select the files all project conversations should share.</p>
            <Button type="submit" disabled={saving()} onClick={() => void projectAction("runtime/ensure")}>{current().workspaces?.length ? "Retry inspecting files" : "Inspect existing workspaces"}</Button>
            <For each={current().workspaces?.filter((item) => item.kind === "legacy")}>{(source) => <div class="project-migration-source">
              <span>{source.source.label || source.source.locator}</span><code>{source.source.locator}</code>
              <Show when={source.persistence.last_error}><p>{source.persistence.last_error}</p></Show>
              <Button type="submit" disabled={saving() || !source.persistence.revision}
                onClick={() => void projectAction("migration/select", { source_id: source.id })}>Use these files</Button>
            </div>}</For>
          </section>
        </Show>
        <nav class="project-resource-tabs" aria-label="Project settings" role="tablist">
          <For each={RESOURCE_TABS}>
            {(item) => (
              <A
                class="project-resource-tab"
                classList={{ active: tab() === item.id }}
                role="tab"
                aria-selected={tab() === item.id}
                href={`/projects/${current().id}?tab=${item.id}`}
              >
                {item.label}
              </A>
            )}
          </For>
        </nav>
        <Show when={tab() === "general"}>
          <ProjectGeneral label={current().label} busy={saving() || loading()} onRename={saveName} />
        </Show>
        <Show when={tab() === "instructions"}>
          <ProjectInstructions projectId={current().id} workspaceId={current().workspace.project_workspace_id} />
        </Show>
        <Show when={tab() === "skills"}><ProjectSkills projectId={current().id} /></Show>
        <Show when={tab() === "secrets"}><ProjectSecrets projectId={current().id} /></Show>
        <Show when={tab() === "browser"}><ProjectBrowserProfiles projectId={current().id} /></Show>
      </>}</Show>
    </div>
  </AppShell>;
}
