import { ChevronRight, CircleAlert, Loader2, Wrench } from "lucide-solid";
import { createEffect, createMemo, createSignal, createUniqueId, For, onCleanup, Show } from "solid-js";

import { TranscriptItemView, type TranscriptItemViewProps } from "@/components/Transcript";
import type { ChatTranscriptItem } from "@/lib/chatStreamStore";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { toolCallSummary } from "@/lib/toolCallSummary";
import { hasToolCallResult } from "@/lib/toolCallStatus";
import { formatToolGroupSummary } from "@/lib/toolGroupSummary";

export interface TranscriptActivityGroupProps
  extends Omit<
    TranscriptItemViewProps,
    "item" | "itemId" | "deferMermaid" | "deferHighlight" | "showAssistantActions"
  > {
  /** Folded process rows, in transcript order. */
  rows: ChatTranscriptItem[];
  compact?: boolean;
  /** True while this group may receive more calls from the running turn. */
  live: boolean;
  isItemStreaming?: (id: number) => boolean;
}

/**
 * Consecutive tools expand downward below their own count and status header.
 * Surrounding messages remain independent and retain transcript order. Groups
 * opened during streaming stay open so later messages do not shift upward.
 * Historical groups start collapsed, and manual toggles take precedence.
 */
export function TranscriptActivityGroup(props: TranscriptActivityGroupProps) {
  // null means "follow the automatic state".
  const [userOpen, setUserOpen] = createSignal<boolean | null>(null);
  const [autoOpen, setAutoOpen] = createSignal(props.live && !props.compact);
  const open = () => userOpen() ?? autoOpen();
  const [visited, setVisited] = createSignal(open());
  const mounted = () => visited() || open();
  const bodyId = createUniqueId();
  let groupRef: HTMLDivElement | undefined;
  let bodyRef: HTMLDivElement | undefined;
  let contentRef: HTMLDivElement | undefined;
  let following = true;
  let previousScrollTop = 0;
  let touchY: number | undefined;
  let pendingScrollFrame: number | undefined;

  const pauseFollowing = () => {
    following = false;
    if (pendingScrollFrame !== undefined) {
      window.cancelAnimationFrame(pendingScrollFrame);
      pendingScrollFrame = undefined;
    }
  };
  const isAtBottom = () => !!bodyRef
    && bodyRef.scrollHeight - bodyRef.clientHeight - bodyRef.scrollTop <= 2;
  const scheduleFollow = () => {
    if (!following || !props.live || !open() || pendingScrollFrame !== undefined) return;
    pendingScrollFrame = window.requestAnimationFrame(() => {
      pendingScrollFrame = undefined;
      if (!following || !props.live || !open() || !bodyRef) return;
      bodyRef.scrollTop = bodyRef.scrollHeight;
      previousScrollTop = bodyRef.scrollTop;
    });
  };
  const handleBodyScroll = (event: Event) => {
    event.stopPropagation();
    if (!bodyRef || !open()) return;
    const nextScrollTop = bodyRef.scrollTop;
    // Content growth and our own scrolls must not be mistaken for scrolling up.
    if (nextScrollTop < previousScrollTop && !isAtBottom()) {
      pauseFollowing();
    } else if (nextScrollTop > previousScrollTop && isAtBottom()) {
      following = true;
    }
    previousScrollTop = nextScrollTop;
  };

  createEffect(() => {
    if (props.live && !props.compact) setAutoOpen(true);
    if (open()) setVisited(true);
    if (props.live && open()) scheduleFollow();
  });
  createEffect(() => {
    if (!mounted()) return;
    // Observe the content, since the viewport stops growing at its height cap.
    const observer = new ResizeObserver(scheduleFollow);
    if (contentRef) observer.observe(contentRef);
    onCleanup(() => {
      observer.disconnect();
      if (pendingScrollFrame !== undefined) window.cancelAnimationFrame(pendingScrollFrame);
    });
  });

  const toggle = () => {
    // Pause following before the layout changes, including manual collapses.
    groupRef?.dispatchEvent(
      new CustomEvent(CUSTOM_DOM_EVENTS.TRANSCRIPT_TOOL_TOGGLE, { bubbles: true }),
    );
    setUserOpen(!open());
  };

  const toolRows = createMemo(() =>
    props.rows.filter((row): row is ChatTranscriptItem & { type: "tool" } => row.type === "tool"),
  );
  const runningTool = createMemo(() => props.live
    ? toolRows().find((row) => !hasToolCallResult(row))
    : undefined);
  const running = () => !!runningTool();
  const liveDetail = () => {
    const tool = runningTool();
    if (!tool || tool.type !== "tool") {
      return "";
    }
    return toolCallSummary(tool.name, tool.args);
  };
  const summary = createMemo(() =>
    formatToolGroupSummary(toolRows(), { live: props.live, running: running() }),
  );
  const label = () => props.compact && summary().total === 0 ? "Agent activity" : summary().fullLabel;
  const regionLabel = () => props.compact ? "Agent activity" : "Tool calls";
  const preview = createMemo(() => props.compact && !open()
    ? props.rows.filter(row => row.type === "tool" || row.type === "message").slice(-4)
    : []);

  return (
    <div
      class="activity-group"
      classList={{ "is-live": props.live, "is-open": open(), "is-compact": props.compact }}
      ref={groupRef}
    >
      <button
        type="button"
        class="activity-summary activity-group-summary activity-group-toggle"
        aria-expanded={open()}
        aria-controls={bodyId}
        title={`${open() ? "Collapse" : "Expand"} ${regionLabel().toLowerCase()}`}
        onClick={toggle}
      >
        <span class="activity-group-heading">
          <span
            class="activity-summary-icon activity-group-icon"
            role="img"
            aria-label={props.live ? "In progress" : summary().hasFailed ? "Tool errors" : "Completed"}
          >
            <Show
              when={props.live}
              fallback={
                <Show
                  when={summary().hasFailed}
                  fallback={<Wrench size={16} class="activity-group-completed-icon" aria-hidden="true" />}
                >
                  <CircleAlert size={16} class="activity-group-alert-icon" aria-hidden="true" />
                </Show>
              }
            >
              <Loader2 size={16} class="spin-icon" aria-hidden="true" />
            </Show>
          </span>
          <span
            class="activity-summary-label activity-group-label"
            classList={{ "has-failed": summary().hasFailed && !props.live }}
          >
            {label()}
          </span>
          <ChevronRight size={13} class="activity-summary-chevron" aria-hidden="true" />
        </span>
        <Show when={!props.compact && running() && liveDetail()}>
          {(detail) => <span class="activity-group-detail">{detail()}</span>}
        </Show>
      </button>
      <Show when={preview().length > 0}>
        <ul class="activity-body activity-group-preview" aria-label="Recent activity">
          <For each={preview()}>{(row) => (
            <li>{row.type === "tool" ? toolCallSummary(row.name, row.args) : row.text.replace(/\s+/g, " ").trim()}</li>
          )}</For>
        </ul>
      </Show>
      <div
        id={bodyId}
        ref={bodyRef}
        class="activity-body activity-group-body"
        hidden={!open()}
        role="region"
        aria-label={regionLabel()}
        tabIndex={0}
        onWheel={(event) => {
          event.stopPropagation();
          if (event.deltaY < 0) pauseFollowing();
          else if (event.deltaY > 0 && isAtBottom()) {
            following = true;
            scheduleFollow();
          }
        }}
        onTouchStart={(event) => { touchY = event.touches[0]?.clientY; }}
        onTouchMove={(event) => {
          event.stopPropagation();
          const nextY = event.touches[0]?.clientY;
          if (touchY !== undefined && nextY !== undefined && nextY > touchY) pauseFollowing();
          touchY = nextY;
        }}
        onPointerDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          event.stopPropagation();
          if (["ArrowUp", "PageUp", "Home"].includes(event.key) || (event.key === " " && event.shiftKey)) {
            pauseFollowing();
          }
        }}
        onScroll={handleBodyScroll}
      >
        <Show when={mounted()}>
          <div class="activity-group-content" ref={contentRef}>
            <For each={props.rows}>
              {(row) => (
                <TranscriptItemView
                  item={row}
                  itemId={row.id}
                  deferHighlight={props.isItemStreaming?.(row.id)}
                  streaming={props.compact && props.isItemStreaming?.(row.id)}
                  showAssistantActions={!props.compact}
                  agents={props.agents}
                  activeAgentName={props.activeAgentName}
                  actionsDisabled={props.actionsDisabled}
                  onEditMessage={props.onEditMessage}
                  onRegenerateMessage={props.onRegenerateMessage}
                  onBranchSelect={props.onBranchSelect}
                  onApprovePlanReview={props.onApprovePlanReview}
                  onRevisePlanReview={props.onRevisePlanReview}
                  onMessageClick={props.onMessageClick}
                  threadId={props.threadId}
                />
              )}
            </For>
          </div>
        </Show>
      </div>
    </div>
  );
}
