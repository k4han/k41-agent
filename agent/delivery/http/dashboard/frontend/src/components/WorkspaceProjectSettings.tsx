import "@/styles/routes/projects.css";
import "@/styles/routes/workspace-project-settings.css";

import { FileText, Folder, Globe, KeyRound, Puzzle, SlidersHorizontal } from "lucide-solid";
import { createSignal, createUniqueId, For, Match, onCleanup, onMount, Show, Switch } from "solid-js";
import { Button } from "@/components/Button";
import { ProjectBrowserProfiles } from "@/components/ProjectBrowserProfiles";
import { ProjectGeneral } from "@/components/ProjectGeneral";
import { ProjectInstructions } from "@/components/ProjectInstructions";
import { ProjectSecrets } from "@/components/ProjectSecrets";
import { ProjectSkills } from "@/components/ProjectSkills";
import { apiFetch } from "@/lib/api";
import { API_PATHS } from "@/lib/endpoints";
import { renameProject } from "@/lib/projects";
import type { ProjectSummary } from "@/types";

const SECTIONS = [
  { id: "general", label: "General", icon: SlidersHorizontal },
  { id: "skills", label: "Skills", icon: Puzzle },
  { id: "secrets", label: "Secrets", icon: KeyRound },
  { id: "instructions", label: "AGENTS.md", icon: FileText },
  { id: "browser", label: "Browser", icon: Globe },
] as const;
type Section = (typeof SECTIONS)[number]["id"];

export function WorkspaceProjectSettings(props: {
  projectId: number;
  projectLabel?: string;
  active: boolean;
  wide: boolean;
  dirty: boolean;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [section, setSection] = createSignal<Section>("general");
  const [project, setProject] = createSignal<ProjectSummary>();
  const [loading, setLoading] = createSignal(false);
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal("");
  const id = createUniqueId();
  const panelId = `workspace-settings-${id}`;
  const tabId = (value: Section) => `${panelId}-${value}`;
  const label = () => project()?.label || props.projectLabel || "Project";
  const controller = new AbortController();
  let content: HTMLDivElement | undefined;

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const result = await apiFetch<ProjectSummary>(`${API_PATHS.projects}/${props.projectId}`, { signal: controller.signal });
      if (!controller.signal.aborted) setProject(result);
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : "Failed to load project settings.");
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  };

  const saveName = async (name: string) => {
    setSaving(true);
    try {
      const result = await renameProject(props.projectId, name);
      if (!controller.signal.aborted) setProject(result);
    } finally {
      if (!controller.signal.aborted) setSaving(false);
    }
  };

  const select = (next: Section) => {
    if (next === section()) return true;
    if (props.dirty && !window.confirm("Discard unsaved changes and switch settings sections?")) return false;
    setSection(next);
    if (content) content.scrollTop = 0;
    return true;
  };

  const navigateSections = (event: KeyboardEvent) => {
    const index = SECTIONS.findIndex(item => item.id === section());
    const direction = props.wide ? ["ArrowUp", "ArrowDown"] : ["ArrowLeft", "ArrowRight"];
    let next: number;
    if (event.key === "Home") next = 0;
    else if (event.key === "End") next = SECTIONS.length - 1;
    else if (direction.includes(event.key)) {
      const step = event.key === direction[0] ? -1 : 1;
      next = (index + step + SECTIONS.length) % SECTIONS.length;
    } else return;
    event.preventDefault();
    const target = SECTIONS[next].id;
    if (select(target)) document.getElementById(tabId(target))?.focus();
  };

  onMount(() => void load());
  onCleanup(() => controller.abort());

  return <div class="workspace-settings">
    <header class="workspace-settings-header">
      <div class="workspace-settings-project-icon"><Folder size={18} aria-hidden="true" /></div>
      <div class="workspace-settings-title">
        <h2>Project settings</h2>
        <p title={label()}>{label()}</p>
      </div>
    </header>
    <div class="workspace-settings-layout">
      <nav class="workspace-settings-sections" role="tablist" aria-label="Project settings sections"
        aria-orientation={props.wide ? "vertical" : "horizontal"} onKeyDown={navigateSections}>
        <For each={SECTIONS}>{(item) => (
          <button id={tabId(item.id)} class="workspace-settings-section" type="button" role="tab" data-variant="ghost" data-size="md"
            aria-selected={section() === item.id} aria-controls={panelId}
            tabIndex={section() === item.id ? 0 : -1} onClick={() => select(item.id)}>
            <item.icon size={16} aria-hidden="true" />
            <span>{item.label}</span>
          </button>
        )}</For>
      </nav>
      <div ref={content} class="workspace-settings-content" id={panelId} role="tabpanel" aria-labelledby={tabId(section())}>
        <div class="workspace-settings-content-inner">
          <Switch>
            <Match when={section() === "general"}>
              <Show when={loading()}><p class="hint" role="status">Loading project settings...</p></Show>
              <Show when={error()}><div class="project-error" role="alert">
                {error()} <Button type="button" onClick={() => void load()}>Retry</Button>
              </div></Show>
              <Show when={project()}>{(current) => <>
                <ProjectGeneral label={current().label} busy={saving()} onRename={saveName} onDirtyChange={props.onDirtyChange} />
                <dl class="workspace-settings-location">
                  <dt>Main workspace</dt>
                  <dd><code>{current().workspace.execution.locator}</code></dd>
                </dl>
              </>}</Show>
            </Match>
            <Match when={section() === "skills"}><ProjectSkills projectId={props.projectId} compact active={props.active} /></Match>
            <Match when={section() === "secrets"}><ProjectSecrets projectId={props.projectId} compact onDirtyChange={props.onDirtyChange} /></Match>
            <Match when={section() === "instructions"}>
              <ProjectInstructions projectId={props.projectId} onDirtyChange={props.onDirtyChange} />
            </Match>
            <Match when={section() === "browser"}><ProjectBrowserProfiles projectId={props.projectId} compact /></Match>
          </Switch>
        </div>
      </div>
    </div>
  </div>;
}
