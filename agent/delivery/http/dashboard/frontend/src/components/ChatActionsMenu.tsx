import { ChartNoAxesCombined, Check, Download, Ellipsis, Globe, Pencil } from "lucide-solid";
import { createEffect, createMemo, createSignal, createUniqueId, For, on, Show } from "solid-js";
import { Portal } from "solid-js/web";

import { CHAT_TRANSCRIPT_DISPLAY_OPTIONS, chatTranscriptDisplayMode, setChatTranscriptDisplayMode } from "@/lib/chatTranscriptPreference";
import { useDismiss } from "@/lib/useDismiss";
import { useFloatingMenu } from "@/lib/useFloatingMenu";
import { useListboxNav } from "@/lib/useListbox";
import type { ThreadUsagePayload, WorkspaceBackendKey } from "@/types";

export function ChatActionsMenu(props: {
  threadId: string;
  actionsDisabled: boolean;
  userMessages: number;
  contextTokens: number | null;
  usage: ThreadUsagePayload | null;
  backend?: WorkspaceBackendKey;
  browserAvailable: boolean;
  onOpen: () => void;
  onRename: () => void;
  onExport: () => void;
  onOpenBrowser: () => void;
}) {
  const [open, setOpen] = createSignal(false);
  const menuId = createUniqueId();
  let trigger: HTMLButtonElement | undefined;
  let menu: HTMLDivElement | undefined;
  const usage = () => props.usage?.thread_id === props.threadId ? props.usage : null;
  const cost = createMemo(() => {
    const value = usage()?.estimated_cost_usd;
    if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return null;
    const amount = value > 0 && value < 0.01 ? "<$0.01" : `$${value.toFixed(2)}`;
    return `≈ ${amount}${usage()?.cost_complete === false ? " (partial)" : ""}`;
  });
  const sessionSize = createMemo(() => {
    const tokens = props.contextTokens;
    if (tokens === null) return "—";
    if (tokens < 8000) return "XS";
    if (tokens < 32000) return "S";
    if (tokens < 64000) return "M";
    if (tokens < 128000) return "L";
    return "XL";
  });
  const platform = () => props.backend && props.backend !== "local" ? "Linux" : usage()?.host_platform || "—";
  const close = (restoreFocus = true) => {
    setOpen(false);
    if (restoreFocus) trigger?.focus({ preventScroll: true });
  };
  const { style } = useFloatingMenu({
    open, anchor: () => trigger, position: () => ({ align: "right", minWidth: 280, defaultMaxHeight: 340 }),
  });
  const navigation = useListboxNav(() => menu, "button:not(:disabled)");
  const show = (last = false) => {
    setOpen(true);
    props.onOpen();
    queueMicrotask(() => { if (open()) navigation.focusEdge(last); });
  };
  createEffect(on(() => props.threadId, () => close(false)));
  useDismiss({ open, refs: [() => trigger, () => menu], onDismiss: (reason) => close(reason === "escape") });

  return <>
    <button ref={trigger} class="chat-header-workspace-btn chat-actions-trigger" classList={{ "is-open": open() }}
      type="button" title="Conversation actions" aria-label="Conversation actions" aria-haspopup="menu"
      aria-expanded={open()} aria-controls={open() ? menuId : undefined}
      onClick={() => open() ? close() : show()}
      onKeyDown={(event) => {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault(); show(event.key === "ArrowUp");
        }
      }}><Ellipsis size={20} /></button>
    <Show when={open()}><Portal>
      <div ref={menu} id={menuId} class="chat-actions-menu" role="menu" aria-label="Conversation actions" style={style()}
        onKeyDown={(event) => {
          if (event.key === "Tab") { close(); return; }
          navigation.onKeyDown(event);
        }}>
        <button role="menuitem" data-variant="ghost" data-size="md" type="button" disabled={props.actionsDisabled}
          onClick={() => { close(); props.onRename(); }}><Pencil size={15} />Rename conversation</button>
        <button role="menuitem" data-variant="ghost" data-size="md" type="button" disabled={props.actionsDisabled}
          onClick={() => { close(); props.onExport(); }}><Download size={15} />Export conversation</button>
        <Show when={props.browserAvailable}>
          <button role="menuitem" data-variant="ghost" data-size="md" type="button" onClick={() => { close(); props.onOpenBrowser(); }}><Globe size={15} />Open browser</button>
        </Show>
        <div class="chat-actions-display" role="group" aria-label="Chat display">
          <div class="chat-actions-display-label" aria-hidden="true">Chat display</div>
          <For each={CHAT_TRANSCRIPT_DISPLAY_OPTIONS}>{(option) => (
            <button role="menuitemradio" type="button" aria-checked={chatTranscriptDisplayMode() === option.value}
              onClick={() => { setChatTranscriptDisplayMode(option.value); close(); }}>
              <Check size={15} aria-hidden="true" />{option.label}
            </button>
          )}</For>
        </div>
        <div class="chat-session-insights" role="group" aria-label="Session insights">
          <div class="chat-session-insights-title"><ChartNoAxesCombined size={14} /><span>Session insights</span></div>
          <dl>
            <div title="Total recorded tokens across this session and its subagents.">
              <dt>Total tokens:</dt><dd>{usage()?.total_tokens?.toLocaleString() ?? (props.threadId ? "—" : "0")}</dd>
            </div>
            <Show when={cost()}>{(amount) => (
              <div title="Estimated USD cost across this session and its subagents, using recorded tokens and catalog prices. Actual billing and cache discounts may differ.">
                <dt>Estimated cost:</dt><dd>{amount()}</dd>
              </div>
            )}</Show>
            <div><dt>User messages:</dt><dd>{props.userMessages}</dd></div>
            <div title={`Current context: ${props.contextTokens?.toLocaleString() ?? "unknown"} tokens. XS < 8K, S < 32K, M < 64K, L < 128K, XL ≥ 128K.`}>
              <dt>Session size:</dt><dd>{sessionSize()}</dd>
            </div>
            <div><dt>Platform:</dt><dd>{platform()}</dd></div>
          </dl>
          <Show when={cost() && usage()?.cost_complete === false}>
            <p class="chat-session-insights-note">Some usage or model prices are unavailable.</p>
          </Show>
        </div>
      </div>
    </Portal></Show>
  </>;
}
