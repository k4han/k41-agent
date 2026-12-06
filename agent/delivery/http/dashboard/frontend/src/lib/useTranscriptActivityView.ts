import { createMemo, untrack, type Accessor } from "solid-js";

import type { ChatTranscriptDisplayMode } from "@/lib/chatTranscriptPreference";
import {
  appendTranscriptActivityItems,
  buildCompactTranscriptActivityLayout,
  liveActivityKey,
  transcriptRowKind,
  type TranscriptActivityLayout,
  type TranscriptActivitySource,
} from "@/lib/transcriptActivity";

export function useTranscriptActivityView<T extends TranscriptActivitySource>(
  items: Accessor<T[]>,
  streaming: Accessor<boolean>,
  layoutRevision: Accessor<number>,
  includeItem?: Accessor<(item: T) => boolean>,
  displayMode?: Accessor<ChatTranscriptDisplayMode>,
) {
  const classifier = createMemo(() => {
    const include = includeItem?.();
    return (item: T) => include && !include(item) ? "hidden" as const : transcriptRowKind(item);
  });
  // Track the classification, so adding more text to a visible row does not
  // rebuild the layout. The store invalidates changes to earlier rows.
  const tailKind = createMemo(() => {
    const transcript = items();
    const last = transcript[transcript.length - 1];
    if (!last) return "hidden";
    return displayMode?.() === "compact" ? transcriptRowKind(last) : classifier()(last);
  });
  let previous: {
    items: T[];
    length: number;
    revision: number;
    classify: ReturnType<typeof classifier>;
    tailKind: ReturnType<typeof tailKind>;
    compact: boolean;
  } | undefined;
  let previousCompact: ReturnType<typeof buildCompactTranscriptActivityLayout<T>> | undefined;

  const layout = createMemo<TranscriptActivityLayout<T>>((current) => {
    const transcript = items();
    const length = transcript.length;
    const revision = layoutRevision();
    const classify = classifier();
    const kind = tailKind();
    const compact = displayMode?.() === "compact";
    const before = previous;
    previous = { items: transcript, length, revision, classify, tailKind: kind, compact };
    return untrack(() => {
      const rebuild = !current || !before || before.items !== transcript || before.revision !== revision
        || before.classify !== classify || before.compact !== compact || length < before.length;
      if (compact) {
        const next = buildCompactTranscriptActivityLayout(transcript, classify, rebuild ? undefined : previousCompact);
        if (rebuild && current && next.keys.length === current.keys.length
          && next.keys.every((key, index) => key === current.keys[index])) {
          next.keys = current.keys;
        }
        previousCompact = next;
        return next;
      }
      previousCompact = undefined;
      if (rebuild) {
        const next: TranscriptActivityLayout<T> = { keys: [], entries: new Map() };
        appendTranscriptActivityItems(next, transcript, 0, classify);
        return next;
      }

      let start = before.length;
      const oldTailChanged = start > 0 && classify(transcript[start - 1]) !== before.tailKind;
      if (!oldTailChanged && (start === length || (start + 1 === length && kind === "hidden"))) return current;

      const next = { keys: current.keys.slice(), entries: new Map(current.entries) };
      if (oldTailChanged) {
        start -= 1;
        if (before.tailKind !== "hidden") {
          const key = next.keys[next.keys.length - 1];
          const entry = next.entries.get(key);
          if (entry?.kind === "activity" && entry.items.length > 1) {
            next.entries.set(key, { ...entry, items: entry.items.slice(0, -1) });
          } else {
            next.keys.pop();
            next.entries.delete(key);
          }
        }
      }
      appendTranscriptActivityItems(next, transcript, start, classify);
      // Only the last existing key can change. Preserve the key list when a
      // group grows without changing the number or order of virtual rows.
      if (next.keys.length === current.keys.length && next.keys.at(-1) === current.keys.at(-1)) {
        next.keys = current.keys;
      }
      return next;
    });
  });
  const liveKey = createMemo(() => streaming() ? liveActivityKey(layout()) : null);
  return { layout, liveKey };
}
