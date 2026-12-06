import type { TranscriptItem } from "@/components/Transcript";
import { HTML_PREVIEW_TOOL_NAME } from "@/lib/htmlPreview";
import { hasToolCallResult } from "@/lib/toolCallStatus";

/**
 * Transcript rows always carry a numeric id, both for streamed and history
 * items, so the activity view can build stable row keys from them.
 */
export type TranscriptActivitySource = TranscriptItem & { id: number };

export type TranscriptActivityEntry<T extends TranscriptActivitySource> =
  | { kind: "item"; key: string; item: T }
  | { kind: "activity"; key: string; items: T[]; compact?: boolean };

export type TranscriptActivityLayout<T extends TranscriptActivitySource> = {
  /** Ordered row keys. A key stays stable while its row keeps its identity. */
  keys: string[];
  entries: Map<string, TranscriptActivityEntry<T>>;
  compactLiveKey?: string | null;
};

export type TranscriptActivityView<T extends TranscriptActivitySource> = TranscriptActivityLayout<T> & {
  /** Key of the group that may receive more calls, even after results arrive. */
  liveKey: string | null;
};

type CompactTranscriptActivityLayout<T extends TranscriptActivitySource> = TranscriptActivityLayout<T> & {
  turnStart: number;
  turnKeyIndex: number;
};

export function transcriptRowKind(item: TranscriptItem): "hidden" | "item" | "activity" {
  if (isEmptyTranscriptRow(item)) return "hidden";
  return isTranscriptActivityBoundary(item) ? "item" : "activity";
}

/** Ignore assistant placeholders with no visible text or rich content. */
export function isEmptyAssistantMessage(item: TranscriptItem): boolean {
  return item.type === "message"
    && item.role === "assistant"
    && !item.text.trim()
    && !item.attachments?.length
    && !item.generatedImagePending;
}

/** Ignore thinking blocks that have not received any reasoning yet. */
export function isEmptyThinking(item: TranscriptItem): boolean {
  return item.type === "thinking" && !item.text.trim();
}

/** Rows that carry nothing visible and are skipped by transcript scans. */
export function isEmptyTranscriptRow(item: TranscriptItem): boolean {
  return isEmptyAssistantMessage(item) || isEmptyThinking(item);
}

/** Completed tools leave the agent waiting for its next visible response. */
export function isTranscriptWaitingForModel(
  items: readonly TranscriptItem[],
  streaming: boolean,
): boolean {
  if (!streaming) return false;
  let hasTools = false;
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index];
    if (isEmptyTranscriptRow(item)) continue;
    if (item.type !== "tool") break;
    hasTools = true;
    if (!hasToolCallResult(item)) return false;
  }
  return hasTools;
}

/**
 * Items that must never be folded into an activity group and that also break
 * the surrounding group in two.
 *
 * Visible messages end a tool run and remain in their original position.
 * Interactive requests and rich results also remain separate rows.
 */
export function isTranscriptActivityBoundary(item: TranscriptItem): boolean {
  if (item.type === "plan_review" || item.type === "user_input_request" || item.type === "async_wakeup"
    || item.type === "model_retry") {
    return true;
  }
  if (item.type === "tool") {
    return item.name === HTML_PREVIEW_TOOL_NAME || item.name === "delegate_task"
      || item.name === "start_async_task" || Boolean(item.subagent);
  }
  if (item.type === "thinking") {
    return !isEmptyThinking(item);
  }
  return item.type === "message" && !isEmptyAssistantMessage(item);
}

/**
 * Id of the assistant message that holds the final answer of the thread.
 *
 * The answer actions (copy, regenerate) belong only to this message. As this
 * helper ignores streaming, callers hide the actions separately while a run is
 * still in progress.
 */
export function findTranscriptAnswerId<T extends TranscriptActivitySource>(
  items: readonly T[],
): number | null {
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index];
    if (item && item.type === "message" && item.role === "assistant"
      && !isEmptyAssistantMessage(item)) {
      return item.id;
    }
  }
  return null;
}

function startsTranscriptTurn(item: TranscriptItem): boolean {
  return item.type === "async_wakeup" || (item.type === "message" && item.role === "user");
}

/** Find the final visible answer in each completed conversation turn. */
export function findTranscriptCompletedAnswerIds<T extends TranscriptActivitySource>(
  items: readonly T[],
  start = 0,
): Set<number> {
  const answers = new Set<number>();
  let candidate: number | null = null;
  for (let index = start; index < items.length; index += 1) {
    const item = items[index];
    if (isEmptyTranscriptRow(item)) continue;
    if (startsTranscriptTurn(item)) {
      if (candidate !== null) answers.add(candidate);
      candidate = null;
    } else if (item.type === "message" && item.role === "assistant") {
      candidate = item.id;
    } else {
      candidate = null;
    }
  }
  if (candidate !== null) answers.add(candidate);
  return answers;
}

/**
 * Split a flat transcript into visible rows and collapsible tool groups.
 *
 * Consecutive tools form their own group without consuming surrounding text.
 * Empty assistant placeholders are skipped. Only a trailing group can still
 * receive tools from the running turn.
 */
export function buildTranscriptActivityView<T extends TranscriptActivitySource>(
  items: readonly T[],
  streaming: boolean,
): TranscriptActivityView<T> {
  const layout: TranscriptActivityLayout<T> = { keys: [], entries: new Map() };
  appendTranscriptActivityItems(layout, items, 0, transcriptRowKind);
  return { ...layout, liveKey: streaming ? liveActivityKey(layout) : null };
}

export function liveActivityKey<T extends TranscriptActivitySource>(layout: TranscriptActivityLayout<T>): string | null {
  if (layout.compactLiveKey !== undefined) return layout.compactLiveKey;
  const lastKey = layout.keys.at(-1);
  return lastKey && layout.entries.get(lastKey)?.kind === "activity" ? lastKey : null;
}

export function buildCompactTranscriptActivityLayout<T extends TranscriptActivitySource>(
  items: readonly T[],
  classify: (item: T) => ReturnType<typeof transcriptRowKind> = transcriptRowKind,
  previous?: CompactTranscriptActivityLayout<T>,
): CompactTranscriptActivityLayout<T> {
  const start = previous?.turnStart ?? 0;
  const prefixLength = previous?.turnKeyIndex ?? 0;
  // Hidden progress can end an answer candidate, even when it draws no row.
  const answers = findTranscriptCompletedAnswerIds(items, start);
  const keys: string[] = [];
  const entries = new Map<string, TranscriptActivityEntry<T>>();
  let turnStart = start;
  let turnKeyIndex = prefixLength;
  let turnId: number | undefined;
  let activity: T[] = [];
  let visible: T[] = [];

  const pushItem = (item: T) => {
    const key = `item-${item.id}`;
    keys.push(key);
    entries.set(key, { kind: "item", key, item });
  };
  const flushTurn = () => {
    let activityKey: string | null = null;
    if (activity.length > 0) {
      activityKey = `compact-activity-${turnId ?? activity[0].id}`;
      keys.push(activityKey);
      entries.set(activityKey, { kind: "activity", key: activityKey, items: activity, compact: true });
    }
    visible.forEach(pushItem);
    activity = [];
    visible = [];
    return activityKey;
  };

  for (let index = start; index < items.length; index += 1) {
    const item = items[index];
    const kind = classify(item);
    if (kind === "hidden") continue;
    if (startsTranscriptTurn(item)) {
      flushTurn();
      turnStart = index;
      turnKeyIndex = prefixLength + keys.length;
      turnId = item.id;
      pushItem(item);
      continue;
    }
    const narration = item.type === "message" && item.role === "assistant"
      && !answers.has(item.id) && !item.attachments?.length && !item.generatedImagePending;
    if (kind === "activity" || item.type === "thinking" || narration) {
      activity.push(item);
    } else {
      visible.push(item);
    }
  }
  const compactLiveKey = flushTurn();
  if (!previous) return { keys, entries, compactLiveKey, turnStart, turnKeyIndex };

  // Completed turns keep their entries and their virtual row keys.
  const nextEntries = new Map(previous.entries);
  for (let index = prefixLength; index < previous.keys.length; index += 1) {
    const key = previous.keys[index];
    if (!entries.has(key)) nextEntries.delete(key);
  }
  for (const [key, entry] of entries) nextEntries.set(key, entry);
  const sameKeys = previous.keys.length === prefixLength + keys.length
    && keys.every((key, index) => key === previous.keys[prefixLength + index]);
  return {
    keys: sameKeys ? previous.keys : [...previous.keys.slice(0, prefixLength), ...keys],
    entries: nextEntries,
    compactLiveKey,
    turnStart,
    turnKeyIndex,
  };
}

export function appendTranscriptActivityItems<T extends TranscriptActivitySource>(
  { keys, entries }: TranscriptActivityLayout<T>,
  items: readonly T[],
  start: number,
  classify: (item: T) => ReturnType<typeof transcriptRowKind>,
) {
  let buffer: T[] = [];

  const pushEntry = (entry: TranscriptActivityEntry<T>) => {
    keys.push(entry.key);
    entries.set(entry.key, entry);
  };

  const flushActivity = () => {
    if (buffer.length === 0) {
      return;
    }
    const lastKey = keys.at(-1);
    const previous = lastKey === undefined ? undefined : entries.get(lastKey);
    if (previous?.kind === "activity") {
      entries.set(previous.key, { ...previous, items: [...previous.items, ...buffer] });
    } else {
      pushEntry({ kind: "activity", key: `activity-${buffer[0].id}`, items: buffer });
    }
    buffer = [];
  };

  for (let index = start; index < items.length; index += 1) {
    const item = items[index];
    const kind = classify(item);
    if (kind === "item") {
      flushActivity();
      pushEntry({ kind: "item", key: `item-${item.id}`, item });
    } else if (kind === "activity") {
      buffer.push(item);
    }
  }
  flushActivity();
}
