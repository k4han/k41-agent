import { batch, createSignal, untrack, type Accessor } from "solid-js";
import { createStore, produce, reconcile, unwrap } from "solid-js/store";
import type { TranscriptItem } from "@/components/Transcript";
import type { ContextBreakdown } from "@/types";
import { cloneValue } from "@/lib/utils";
import { hasToolCallResult } from "@/lib/toolCallStatus";
import { isEmptyTranscriptRow } from "@/lib/transcriptActivity";
import type { ChatModelPreference } from "@/lib/chatModelPreference";
import type { ToolOutputReference } from "@/lib/toolOutput";

export type ChatTranscriptItem = TranscriptItem & { id: number; key?: string };
export type ChatTranscriptTool = Extract<ChatTranscriptItem, { type: "tool" }>;

/** Incoming tool outputs transfer ownership as immutable snapshots. */
function copyTranscriptItem(item: ChatTranscriptItem): ChatTranscriptItem {
  if (item.type !== "tool") return cloneValue(unwrap(item));
  const { result, ...metadata } = unwrap(item);
  return { ...cloneValue(metadata), result };
}

export type TranscriptItemsUpdater =
  | ChatTranscriptItem[]
  | ((previous: ChatTranscriptItem[]) => ChatTranscriptItem[]);

function isComposerItem(item: ChatTranscriptItem): boolean {
  return item.type === "user_input_request" || item.type === "plan_review"
    || (item.type === "tool" && item.name === "write_todos");
}

function composerItemIndices(items: ChatTranscriptItem[]): number[] {
  return items.flatMap((item, index) => isComposerItem(item) ? [index] : []);
}

/** Keep row identities stable while retaining the existing accessor/setter API. */
export function createTranscriptItems(initialItems: ChatTranscriptItem[] = []): [
  items: Accessor<ChatTranscriptItem[]>,
  setItems: (update: TranscriptItemsUpdater) => ChatTranscriptItem[],
  appendChunks: (chunks: ReadonlyMap<number, string>) => void,
  appendItem: (item: ChatTranscriptItem) => void,
  replaceMessage: (id: number, text: string) => void,
  setToolResult: (toolCallId: string, name: string, result: unknown, reference?: ToolOutputReference) => boolean,
  finishThinking: (id: number, durationMs: number) => void,
  metadata: {
    layoutRevision: Accessor<number>;
    composerItems: Accessor<ChatTranscriptItem[]>;
    setMessageModel: (id: number, modelName: string) => void;
    updateTool: (toolCallId: string, update: (item: ChatTranscriptTool) => ChatTranscriptTool) => void;
  },
] {
  const [state, setState] = createStore({
    items: initialItems.map(copyTranscriptItem),
    composerItemIndices: composerItemIndices(initialItems),
  });
  const [layoutRevision, setLayoutRevision] = createSignal(0);
  const indices = new Map<number, number>();
  const toolIndices = new Map<string, number[]>();
  const indexItem = (item: ChatTranscriptItem, index: number) => {
    indices.set(item.id, index);
    if (item.type === "tool" && item.tool_call_id) {
      const matches = toolIndices.get(item.tool_call_id);
      if (matches) matches.push(index);
      else toolIndices.set(item.tool_call_id, [index]);
    }
  };
  initialItems.forEach(indexItem);
  const writeText = (index: number, update: (text: string) => string) => {
    const item = state.items[index];
    if (item.type !== "message" && item.type !== "thinking") return;
    // The view tracks visibility at the tail itself. Earlier rows need an
    // invalidation only when a text write makes the row appear or disappear.
    const earlier = index < state.items.length - 1;
    const wasEmpty = earlier && isEmptyTranscriptRow(item);
    setState("items", index, produce((target) => {
      if (target.type === "message" || target.type === "thinking") target.text = update(target.text);
    }));
    if (earlier && wasEmpty !== isEmptyTranscriptRow(item)) setLayoutRevision((revision) => revision + 1);
  };
  return [
    () => state.items,
    (update) => {
      const next = untrack(() => typeof update === "function" ? update(unwrap(state.items)) : update);
      const previous = new Map(unwrap(state.items).map((item) => [item.id, item]));
      // Reconcile row metadata while replacing opaque results as whole values.
      // Recursing into results would mutate a previous snapshot's shared data.
      const snapshots = next.map((item) => {
        if (item.type !== "tool") return item;
        const previousItem = previous.get(item.id);
        return { ...item, result: previousItem?.type === "tool" ? previousItem.result : undefined };
      });
      indices.clear();
      toolIndices.clear();
      next.forEach(indexItem);
      batch(() => {
        setState("items", reconcile(snapshots, { key: "id" }));
        setState("composerItemIndices", composerItemIndices(next));
        next.forEach((item, index) => {
          if (item.type === "tool") setState("items", index, produce((row) => {
            if (row.type === "tool") row.result = item.result;
          }));
        });
        setLayoutRevision((revision) => revision + 1);
      });
      return state.items;
    },
    (chunks) => untrack(() => batch(() => {
      for (const [id, chunk] of chunks) {
        const index = indices.get(id);
        if (index === undefined || !chunk) continue;
        writeText(index, (text) => text + chunk);
      }
    })),
    (item) => untrack(() => batch(() => {
      const index = state.items.length;
      indexItem(item, index);
      // Append through the store path without copying or reconciling history.
      setState("items", index, copyTranscriptItem(item));
      if (isComposerItem(item)) setState("composerItemIndices", state.composerItemIndices.length, index);
    })),
    (id, text) => untrack(() => batch(() => {
      const index = indices.get(id);
      if (index === undefined) return;
      writeText(index, () => text);
    })),
    (toolCallId, name, result, reference) => untrack(() => {
      let index = toolCallId ? toolIndices.get(toolCallId)?.[0] : undefined;
      if (index === undefined && name) {
        // Legacy results without a matching call ID target the last pending
        // tool of that name, preserving the existing stream behavior.
        for (let cursor = state.items.length - 1; cursor >= 0; cursor -= 1) {
          const item = state.items[cursor];
          if (item.type === "tool" && item.name === name && !hasToolCallResult(item)) {
            index = cursor;
            break;
          }
        }
      }
      if (index === undefined) return false;
      const nextResult = unwrap(result);
      setState("items", index, produce((item) => {
        if (item.type === "tool") {
          item.result = nextResult;
          item.resultReceived = true;
          if (reference) item.resultReference = reference;
          else delete item.resultReference;
        }
      }));
      return true;
    }),
    (id, durationMs) => untrack(() => {
      const index = indices.get(id);
      if (index === undefined) return;
      setState("items", index, produce((item) => {
        if (item.type === "thinking") item.durationMs = durationMs;
      }));
    }),
    {
      layoutRevision,
      composerItems: () => state.composerItemIndices.map((index) => state.items[index]),
      setMessageModel: (id, modelName) => untrack(() => {
        const index = indices.get(id);
        if (index === undefined) return;
        setState("items", index, produce((item) => {
          if (item.type === "message" && item.role === "assistant") item.modelName = modelName;
        }));
      }),
      updateTool: (toolCallId, update) => untrack(() => batch(() => {
        let layoutChanged = false;
        let composerChanged = false;
        for (const index of toolIndices.get(toolCallId) ?? []) {
          const item = unwrap(state.items[index]);
          if (item.type !== "tool") continue;
          const next = update(item);
          layoutChanged ||= next.name !== item.name || Boolean(next.subagent) !== Boolean(item.subagent);
          composerChanged ||= isComposerItem(next) !== isComposerItem(item);
          setState("items", index, next);
        }
        if (layoutChanged) setLayoutRevision((revision) => revision + 1);
        if (composerChanged) setState("composerItemIndices", composerItemIndices(state.items));
      })),
    },
  ];
}

export interface ContextUsage {
  pool_name?: string | null;
  current_context_tokens: number;
  context_window: number;
  has_context_usage?: boolean;
  context_updated_at?: string;
  reserved_tokens?: number;
  provider?: string;
  model?: string;
  estimated?: boolean;
  input_tokens?: number;
  cache_read_tokens?: number;
  output_tokens?: number;
  context_breakdown?: ContextBreakdown;
}

export type PersistedStreamSignals = {
  selection?: ChatModelPreference & { agentName: string };
  acceptsQueuedMessages?: boolean;
  request?: Promise<Response>;
  stopRequest?: Promise<void>;
  items: ReturnType<typeof createTranscriptItems>;
  streaming: ReturnType<typeof createSignal<boolean>>;
  settlement: ReturnType<typeof createSignal<"stopping" | "refreshing" | null>>;
  controller: ReturnType<typeof createSignal<AbortController | null>>;
  reportedContextUsage: ReturnType<typeof createSignal<ContextUsage | null>>;
};

export const persistedStreams = new Map<string, PersistedStreamSignals>();

let nextItemId = 1;

export function allocItemId(): number {
  const id = nextItemId;
  nextItemId += 1;
  return id;
}

export function getOrCreateStreamSignals(
  threadId: string,
  initialItems: ChatTranscriptItem[] = []
): PersistedStreamSignals {
  let entry = persistedStreams.get(threadId);
  if (!entry) {
    entry = {
      items: createTranscriptItems(initialItems),
      streaming: createSignal<boolean>(false),
      settlement: createSignal<"stopping" | "refreshing" | null>(null),
      controller: createSignal<AbortController | null>(null),
      reportedContextUsage: createSignal<ContextUsage | null>(null),
    };
    persistedStreams.set(threadId, entry);
  }
  return entry;
}

export function cleanupStreamSignals(threadId: string): void {
  persistedStreams.delete(threadId);
}

export function hasPersistedStream(threadId: string): boolean {
  return persistedStreams.has(threadId);
}

/**
 * Remove persisted stream entries that are no longer actively streaming.
 * Call on mount or before starting a new stream to prevent stale entries
 * from accumulating (e.g. after an unclean teardown).
 */
export function cleanupStaleStreams(): void {
  const toDelete: string[] = [];
  for (const [threadId, entry] of persistedStreams) {
    if (!entry.streaming[0]() && !entry.settlement[0]()) {
      toDelete.push(threadId);
    }
  }
  for (const threadId of toDelete) {
    persistedStreams.delete(threadId);
  }
}
