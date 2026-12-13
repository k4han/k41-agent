import "@/styles/routes/projects.css";

import { MoreVertical } from "lucide-solid";
import { useNavigate } from "@solidjs/router";
import { createEffect, createSignal, createUniqueId, onCleanup, Show } from "solid-js";
import { Portal } from "solid-js/web";

import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/Toast";
import { deleteJson, patchJson } from "@/lib/api";
import { API_PATHS } from "@/lib/endpoints";
import { notifyProjectsChanged } from "@/lib/projects";
import { useDismiss } from "@/lib/useDismiss";
import { useFloatingMenu } from "@/lib/useFloatingMenu";
import { useListboxNav } from "@/lib/useListbox";
import type { ProjectSummary } from "@/types";

type ActionProject = Pick<ProjectSummary, "id" | "label" | "is_pinned" | "status">;

export function ProjectActions(props: {
  project: ActionProject;
  onMenuOpenChange?: (menuId: string, open: boolean) => void;
}) {
  const navigate = useNavigate();
  const [open, setOpen] = createSignal(false);
  const [renaming, setRenaming] = createSignal(false);
  const [removing, setRemoving] = createSignal(false);
  const [name, setName] = createSignal("");
  const [busy, setBusy] = createSignal(false);
  const { showToast } = useToast();
  const menuId = createUniqueId();
  let trigger: HTMLButtonElement | undefined;
  let menu: HTMLDivElement | undefined;

  const close = (restoreFocus = true) => {
    setOpen(false);
    if (restoreFocus) trigger?.focus({ preventScroll: true });
  };
  const run = async (changes?: Partial<ActionProject>) => {
    close();
    setBusy(true);
    try {
      const url = `${API_PATHS.projects}/${props.project.id}`;
      if (changes) await patchJson(url, changes);
      else await deleteJson(url);
      setRenaming(false);
      setRemoving(false);
      notifyProjectsChanged();
      showToast("Project updated.", "success");
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Failed to update project.", "error");
    } finally { setBusy(false); }
  };

  const { style } = useFloatingMenu({
    open, anchor: () => trigger, position: () => ({ align: "right", minWidth: 200, defaultMaxHeight: 220 }),
  });
  const navigation = useListboxNav(() => menu, "button:not(:disabled)");
  useDismiss({ open, refs: [() => trigger, () => menu], onDismiss: (reason) => close(reason === "escape") });
  createEffect(() => {
    if (!open()) return;
    const notifyMenuOpenChange = props.onMenuOpenChange;
    notifyMenuOpenChange?.(menuId, true);
    queueMicrotask(() => { if (open()) navigation.focusEdge(); });
    onCleanup(() => notifyMenuOpenChange?.(menuId, false));
  });

  return <>
    <Button ref={trigger} class="project-actions-trigger" iconOnly type="button"
      aria-label={`Manage ${props.project.label}`} title={`Manage ${props.project.label}`}
      aria-haspopup="menu" aria-expanded={open()} disabled={busy()}
      aria-controls={open() ? menuId : undefined}
      onClick={() => open() ? close() : setOpen(true)}><MoreVertical size={15} /></Button>
    <Show when={open()}><Portal>
      <div ref={menu} id={menuId} role="menu" aria-label={`Actions for ${props.project.label}`} class="project-menu"
        style={style()}
        onKeyDown={(event) => {
          if (event.key === "Tab") { close(); return; }
          navigation.onKeyDown(event);
        }}>
        <button role="menuitem" data-variant="ghost" data-size="md" onClick={() => { close(); navigate(`/projects/${props.project.id}`); }}>View project</button>
        <button role="menuitem" data-variant="ghost" data-size="md" onClick={() => { setName(props.project.label); close(); setRenaming(true); }}>Rename</button>
        <button role="menuitem" data-variant="ghost" data-size="md" onClick={() => void run({ is_pinned: !props.project.is_pinned })}>
          {props.project.is_pinned ? "Unpin project" : "Pin project"}</button>
        <button role="menuitem" data-variant="ghost" data-size="md" onClick={() => void run({ status: props.project.status === "active" ? "archived" : "active" })}>
          {props.project.status === "active" ? "Archive project" : "Restore project"}</button>
        <Show when={props.project.status !== "removed"}>
          <button role="menuitem" data-variant="danger" data-size="md" class="danger-text" onClick={() => { close(); setRemoving(true); }}>Remove from projects</button>
        </Show>
      </div>
    </Portal></Show>
    <Dialog open={renaming()} title="Rename project" size="sm" onClose={() => { if (!busy()) setRenaming(false); }}>
      <form class="project-form" onSubmit={(event) => { event.preventDefault(); if (name().trim() && !busy()) void run({ label: name().trim() }); }}>
        <label class="field">Project name<input class="input" value={name()} maxLength={255} required
          disabled={busy()} onInput={(event) => setName(event.currentTarget.value)} /></label>
        <Button variant="primary" type="submit" disabled={!name().trim()} loading={busy()} loadingText="Saving...">Save</Button>
      </form>
    </Dialog>
    <ConfirmDialog open={removing()} title="Remove project?" confirmLabel="Remove project" loading={busy()}
      message={<>Remove <strong>{props.project.label}</strong> from the catalog? Conversations, files, and sandboxes will be kept. You can restore it from Removed projects.</>}
      onClose={() => { if (!busy()) setRemoving(false); }} onConfirm={() => void run()} />
  </>;
}
