import "@/styles/routes/workspace-selector.css";

import { ChevronDown, FolderOpen, Lock, X } from "lucide-solid";
import { createMemo, createSignal, createUniqueId, Show } from "solid-js";
import { Portal } from "solid-js/web";

import { WorkspaceSelector, type WorkspaceSelectorProps } from "@/components/WorkspaceSelector";
import { WorkspaceRuntimePicker } from "@/components/WorkspaceRuntimePicker";
import { workspaceSaveLabel } from "@/components/WorkspaceStorageStatus";
import type { ThreadRuntimePayload, WorkspaceBackendKey } from "@/types";
import { getBackendDisplayName } from "@/lib/catalogStore";
import { useDismiss } from "@/lib/useDismiss";
import { useFloatingUpdates } from "@/lib/useFloatingMenu";
import { useFocusTrap } from "@/lib/useFocusTrap";
import { isTempWorkspace, workspaceDisplayLabel, workspaceDisplayLabelFromValues } from "@/lib/workspace";

export function ComposerWorkspacePicker(props: WorkspaceSelectorProps & {
  threadId?: string;
  runtimePayload?: ThreadRuntimePayload;
  runtimeBusy?: boolean;
  runtimeError?: string;
  draft?: boolean;
  draftBackend?: WorkspaceBackendKey;
  onSwitchBackend?: (backend: WorkspaceBackendKey, previewToken?: string) => Promise<void>;
  onAbandonBackend?: () => Promise<void>;
}) {
  const [open, setOpen] = createSignal(false);
  const [nestedDialogOpen, setNestedDialogOpen] = createSignal(false);
  const [panelRef, setPanelRef] = createSignal<HTMLDivElement>();
  const [position, setPosition] = createSignal({ left: 0, top: 0, width: 540, maxHeight: 480 });
  const panelId = createUniqueId();
  let triggerRef: HTMLButtonElement | undefined;

  const backend = () => (props.draft ? props.draftBackend : undefined) || props.selection?.backend || props.workspace?.backend || "local";
  const backendLabel = () => {
    const label = getBackendDisplayName(backend());
    const titles: Record<string, string> = { local: "Local", daytona: "Daytona", modal: "Modal", instabox: "Instabox" };
    return label === backend() ? titles[backend()] || label : label;
  };
  const projectLabel = createMemo(() => {
    if (props.selection?.source === "no-workspace" || isTempWorkspace(props.workspace)) return "No workspace";
    if (props.locked && props.runtimePayload?.workspace) return props.runtimePayload.workspace.scope.label;
    if (props.selection) {
      return props.selection.label || props.selection.repositoryFullName
        || workspaceDisplayLabelFromValues("", props.selection.localPath) || "No workspace";
    }
    return workspaceDisplayLabel(props.workspace)
      || workspaceDisplayLabelFromValues("", props.workingDir) || "No workspace";
  });
  const canSwitchRuntime = () => props.locked && (["shared", "session"].includes(props.runtimePayload?.kind || "")
    || (!props.runtimePayload?.workspace?.project_id && props.runtimePayload?.host_mirror)) && props.onSwitchBackend;
  const description = () => `${projectLabel()} · ${backendLabel()}${props.locked && !canSwitchRuntime() ? " · Workspace locked" : ""}`;

  const close = () => {
    setOpen(false);
    triggerRef?.focus({ preventScroll: true });
  };

  const updatePosition = () => {
    const viewport = window.visualViewport;
    const viewportTop = viewport?.offsetTop || 0;
    const viewportLeft = viewport?.offsetLeft || 0;
    const viewportWidth = viewport?.width || window.innerWidth;
    const viewportHeight = viewport?.height || window.innerHeight;
    setPosition({
      left: viewportLeft + viewportWidth / 2,
      top: viewportTop + viewportHeight / 2,
      width: Math.max(0, Math.min(540, viewportWidth - 16)),
      maxHeight: Math.max(0, Math.min(480, viewportHeight - 16)),
    });
  };

  useFloatingUpdates({ open, update: updatePosition, visualViewport: true });
  useDismiss({ open, refs: [() => triggerRef, panelRef], enabled: () => !nestedDialogOpen(), onDismiss: close });
  useFocusTrap({
    container: panelRef,
    active: open,
    initialFocusDelay: 0,
    restoreFocus: false,
  });

  return (
    <div class="composer-workspace-picker">
      <button
        ref={triggerRef}
        class="composer-workspace-trigger"
        classList={{ "is-open": open() }}
        type="button"
        title={description()}
        aria-label={`Select project and backend: ${description()}`}
        aria-haspopup="dialog"
        aria-expanded={open()}
        aria-controls={open() ? panelId : undefined}
        onClick={() => open() ? close() : setOpen(true)}
      >
        <FolderOpen size={16} />
        <span class="composer-workspace-label">{projectLabel()}</span>
        <span class="composer-workspace-backend">· {backendLabel()}</span>
        <Show when={props.runtimePayload?.persistence}><span class="composer-workspace-save-state" role="status">
          · {workspaceSaveLabel(props.runtimePayload?.persistence)}
        </span></Show>
        <Show when={props.locked && !canSwitchRuntime()}><Lock size={12} class="composer-workspace-lock" /></Show>
        <ChevronDown size={12} class="composer-workspace-caret" />
      </button>
      <Show when={open()}>
        <Portal>
          <div
            ref={setPanelRef}
            id={panelId}
            class="composer-workspace-popover"
            role="dialog"
            tabindex={-1}
            aria-label="Project and backend"
            style={{
              left: `${position().left}px`,
              top: `${position().top}px`,
              width: `${position().width}px`,
              "max-height": `${position().maxHeight}px`,
            }}
          >
            <div class="composer-workspace-heading">
              <strong>Project and backend</strong>
              <button class="chat-composer-icon" type="button" aria-label="Close project picker" onClick={close}>
                <X size={16} />
              </button>
            </div>
            <Show when={props.locked && !canSwitchRuntime()}>
              <p class="composer-workspace-locked">{backendLabel()} · Workspace is locked to this conversation.</p>
            </Show>
            <Show when={canSwitchRuntime()} fallback={<WorkspaceSelector
              {...props}
              embedded
              onBrowserOpenChange={setNestedDialogOpen}
            />}>
              <WorkspaceRuntimePicker payload={props.runtimePayload!} busy={Boolean(props.runtimeBusy)}
                draft={props.draft} draftBackend={props.draftBackend}
                threadId={props.threadId}
                disabled={props.disabled} error={props.runtimeError || ""} onSwitch={props.onSwitchBackend!}
                onAbandon={props.onAbandonBackend} portalMount={panelRef()} />
            </Show>
          </div>
        </Portal>
      </Show>
    </div>
  );
}
