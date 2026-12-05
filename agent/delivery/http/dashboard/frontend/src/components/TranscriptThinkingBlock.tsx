import { Brain, ChevronRight } from "lucide-solid";
import { createEffect, createSignal, createUniqueId, onCleanup, Show, untrack } from "solid-js";

import { Markdown } from "@/components/Markdown";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { formatThinkingLabel } from "@/lib/thinkingDurations";
import { useShowThinking } from "@/lib/useShowThinking";

export interface TranscriptThinkingBlockProps {
  text: string;
  durationMs?: number;
  /** True while reasoning deltas still stream into this block. */
  live: boolean;
  threadId?: string | null;
}

/**
 * Shows the latest reasoning line while streaming and a duration label when done.
 * Expanding the block reveals the full reasoning and follows new text.
 */
export function TranscriptThinkingBlock(props: TranscriptThinkingBlockProps) {
  const { autoExpandThinking } = useShowThinking();
  const autoExpand = untrack(autoExpandThinking);
  const [userOpen, setUserOpen] = createSignal<boolean>();
  const open = () => userOpen() ?? (autoExpand && props.live);
  const [visited, setVisited] = createSignal(open());
  const bodyId = createUniqueId();
  let blockRef: HTMLDivElement | undefined;
  let bodyRef: HTMLDivElement | undefined;
  let contentRef: HTMLDivElement | undefined;
  let following = true;
  let previousScrollTop = 0;
  let touchY: number | undefined;
  let pendingScrollFrame: number | undefined;

  const isAtBottom = () => !!bodyRef
    && bodyRef.scrollHeight - bodyRef.clientHeight - bodyRef.scrollTop <= 2;
  const pauseFollowing = () => {
    if (bodyRef && bodyRef.scrollHeight > bodyRef.clientHeight) following = false;
  };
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
    const scrollTop = bodyRef.scrollTop;
    if (scrollTop < previousScrollTop && !isAtBottom()) {
      pauseFollowing();
    } else if (scrollTop > previousScrollTop && isAtBottom()) {
      following = true;
    }
    previousScrollTop = scrollTop;
  };

  createEffect(() => {
    if (!open()) return;
    setVisited(true);
    scheduleFollow();
  });
  createEffect(() => {
    if (!visited()) return;
    // Observe the content, since the viewport stops growing at its height cap.
    const observer = new ResizeObserver(scheduleFollow);
    if (bodyRef) observer.observe(bodyRef);
    if (contentRef) observer.observe(contentRef);
    onCleanup(() => {
      observer.disconnect();
      if (pendingScrollFrame !== undefined) window.cancelAnimationFrame(pendingScrollFrame);
    });
  });

  const toggle = () => {
    // Pause transcript following before the layout changes.
    blockRef?.dispatchEvent(
      new CustomEvent(CUSTOM_DOM_EVENTS.TRANSCRIPT_TOOL_TOGGLE, { bubbles: true }),
    );
    setUserOpen(!open());
  };

  const label = () => props.live ? "Thinking…" : formatThinkingLabel(props.durationMs);
  const latestLine = () => {
    if (!props.live || open()) return "";
    const text = props.text.trimEnd();
    const lineBreak = Math.max(text.lastIndexOf("\n"), text.lastIndexOf("\r"));
    return text.slice(lineBreak + 1).trimStart();
  };

  return (
    <div
      class="thinking-block"
      classList={{ "is-live": props.live, "is-open": open() }}
      ref={blockRef}
    >
      <button
        type="button"
        class="activity-summary thinking-block-summary"
        aria-expanded={open()}
        aria-controls={bodyId}
        title={open() ? "Hide thinking" : "Show thinking"}
        onClick={toggle}
      >
        <Brain size={16} class="activity-summary-icon thinking-block-icon" aria-hidden="true" />
        <span class="activity-summary-label thinking-block-label">{label()}</span>
        <ChevronRight size={13} class="activity-summary-chevron" aria-hidden="true" />
      </button>
      <Show when={latestLine()}>
        {(line) => <p class="activity-body thinking-block-preview">{line()}</p>}
      </Show>
      <div
        id={bodyId}
        ref={bodyRef}
        class="activity-body thinking-block-body"
        hidden={!open()}
        role="region"
        aria-label="Model thinking"
        tabIndex={0}
        onWheel={(event) => {
          event.stopPropagation();
          if (event.ctrlKey) return;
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
        <Show when={visited()}>
          <div class="thinking-block-content" ref={contentRef}>
            <Markdown
              text={props.text}
              class="message-markdown thinking-markdown"
              deferHighlight={props.live}
              threadId={props.threadId}
            />
          </div>
        </Show>
      </div>
    </div>
  );
}
