import { batch, createSignal } from "solid-js";

import {
  createTranscriptTool,
  createTranscriptUserInputRequest,
  findTranscriptPlanReviewTarget,
  findTranscriptUserInputRequestTarget,
  parsePlanReviewToolResult,
  parseUserInputRequestToolResult,
  type TranscriptItem,
  type TranscriptPlanReview,
  type TranscriptUserInputRequest,
} from "@/components/Transcript";
import {
  allocItemId,
  createTranscriptItems,
  persistedStreams,
  type ChatTranscriptItem,
  type ChatTranscriptTool,
  type PersistedStreamSignals,
} from "@/lib/chatStreamStore";
import type { AppendScrollMode } from "@/lib/chatTypes";
import type { ToolOutputReference } from "@/lib/toolOutput";
import {
  GENERATE_IMAGE_TOOL_NAME,
  generatedImageAttachmentFromToolResult,
} from "@/lib/generatedImages";
import { rememberThinkingDuration } from "@/lib/thinkingDurations";
import type { useChatScroll } from "@/lib/useChatScroll";

type ChatScroll = ReturnType<typeof useChatScroll>;

type ItemsUpdater =
  | ChatTranscriptItem[]
  | ((prev: ChatTranscriptItem[]) => ChatTranscriptItem[]);

export interface UseChatStreamsParams {
  scroll: ChatScroll;
  getCurrentThreadId: () => string;
  getIsUnmounting: () => boolean;
}

export function useChatStreams(params: UseChatStreamsParams) {
  const { scroll, getCurrentThreadId, getIsUnmounting } = params;

  const localTranscript = createTranscriptItems();
  const [localItems, setLocalItems] = localTranscript;
  const [localStreaming, setLocalStreaming] = createSignal(false);
  const [localController, setLocalController] = createSignal<AbortController | null>(null);
  const [currentStreamThreadId, setStreamThreadId] = createSignal<string | null>(null);
  const [currentStream, setCurrentStream] = createSignal<PersistedStreamSignals>();
  const setCurrentStreamThreadId = (threadId: string | null) => batch(() => {
    setStreamThreadId(threadId);
    // Retain the viewed stream even if its original page removes the registry
    // entry after finishing. The registry itself is not reactive.
    setCurrentStream(threadId ? persistedStreams.get(threadId) : undefined);
  });

  const streamFor = (threadId: string) => persistedStreams.get(threadId)
    || (threadId === currentStreamThreadId() ? currentStream() : undefined);

  const items = () => {
    return currentStream()?.items[0]() || localItems();
  };
  const layoutRevision = () => (currentStream()?.items ?? localTranscript)[7].layoutRevision();
  const composerItems = () => (currentStream()?.items ?? localTranscript)[7].composerItems();

  const setItems = (v: ItemsUpdater, targetThreadId?: string) => {
    transcriptFor(targetThreadId)?.[1](v);
  };

  const streaming = () => {
    return currentStream()?.streaming[0]() ?? localStreaming();
  };
  const streamSettlement = () => currentStream()?.settlement[0]() ?? null;

  const setStreaming = (v: boolean, targetThreadId?: string) => {
    const tid = targetThreadId || currentStreamThreadId();
    const stream = tid ? streamFor(tid) : undefined;
    if (stream) stream.streaming[1](v);
    else if (!tid || tid === getCurrentThreadId()) setLocalStreaming(v);
  };

  const controller = () => {
    const stream = currentStream();
    return stream ? stream.controller[0]() : localController();
  };

  const setController = (v: AbortController | null, targetThreadId?: string) => {
    const tid = targetThreadId || currentStreamThreadId();
    const stream = tid ? streamFor(tid) : undefined;
    if (stream) stream.controller[1](v);
    else if (!tid || tid === getCurrentThreadId()) setLocalController(v);
  };

  // Keep row identities stable and limit Markdown parsing to one update per
  // flush. A timer also flushes buffered deltas in background tabs.
  const STREAM_FLUSH_INTERVAL_MS = 50;
  const pendingChunksByThread = new Map<string, Map<number, string>>();
  let flushTimer: number | null = null;

  const resolveThreadKey = (targetThreadId?: string) =>
    targetThreadId || currentStreamThreadId() || "";

  const transcriptFor = (targetThreadId?: string) => {
    const tid = resolveThreadKey(targetThreadId);
    return (tid ? streamFor(tid)?.items : undefined)
      || ((!tid || tid === getCurrentThreadId()) && !getIsUnmounting() ? localTranscript : undefined);
  };

  const flushPendingMessageChunks = (targetThreadId?: string) => {
    const snapshot = Array.from(pendingChunksByThread.entries())
      .filter(([threadKey]) => targetThreadId === undefined || targetThreadId === threadKey);
    for (const [threadKey] of snapshot) pendingChunksByThread.delete(threadKey);
    if (flushTimer !== null && pendingChunksByThread.size === 0) {
      window.clearTimeout(flushTimer);
      flushTimer = null;
    }
    const viewedThreadId = getCurrentThreadId();
    for (const [threadKey, chunks] of snapshot) {
      transcriptFor(threadKey)?.[2](chunks);
      if (!getIsUnmounting() && (!threadKey || threadKey === viewedThreadId)) {
        scroll.scrollToBottom();
      }
    }
  };

  const scheduleFlush = () => {
    if (flushTimer === null) {
      flushTimer = window.setTimeout(flushPendingMessageChunks, STREAM_FLUSH_INTERVAL_MS);
    }
  };

  const dropPendingChunksForId = (id: number) => {
    for (const [threadKey, chunks] of pendingChunksByThread) {
      chunks.delete(id);
      if (chunks.size === 0) {
        pendingChunksByThread.delete(threadKey);
      }
    }
  };

  const appendItem = (
    item: TranscriptItem,
    scrollMode: AppendScrollMode = "bottom",
    targetThreadId?: string,
  ): number => batch(() => {
    // Finish the previous row's text before a new row ends its live rendering.
    flushPendingMessageChunks(resolveThreadKey(targetThreadId));
    const id = allocItemId();
    transcriptFor(targetThreadId)?.[3]({ ...item, id } as ChatTranscriptItem);

    const isCurrent = !getIsUnmounting() && (!targetThreadId || targetThreadId === getCurrentThreadId());
    if (isCurrent) {
      if (scrollMode === "turn-start") {
        scroll.setTurnAnchorItemId(id);
        scroll.setTurnAnchorSpacerHeight(0);
        scroll.setAutoScroll(true);
        scroll.scrollToTurnAnchor(id);
      } else if (scrollMode === "bottom") {
        scroll.scrollToBottom();
      }
    }
    return id;
  });

  const updateMessage = (id: number, chunk: string, targetThreadId?: string) => {
    if (!chunk) {
      return;
    }
    const threadKey = resolveThreadKey(targetThreadId);
    let chunks = pendingChunksByThread.get(threadKey);
    if (!chunks) {
      chunks = new Map();
      pendingChunksByThread.set(threadKey, chunks);
    }
    chunks.set(id, (chunks.get(id) || "") + chunk);
    scheduleFlush();
  };

  const replaceMessage = (id: number, text: string, targetThreadId?: string) => {
    // Replacement text is authoritative; discard any buffered appends.
    dropPendingChunksForId(id);
    transcriptFor(targetThreadId)?.[4](id, text);
    const isCurrent = !getIsUnmounting() && (!targetThreadId || targetThreadId === getCurrentThreadId());
    if (isCurrent) {
      scroll.scrollToBottom();
    }
  };

  const setMessageModel = (id: number, modelName: string, targetThreadId?: string) => {
    transcriptFor(targetThreadId)?.[7].setMessageModel(id, modelName);
  };

  const finishThinking = (id: number, durationMs: number, targetThreadId?: string) => {
    const transcript = transcriptFor(targetThreadId);
    if (!transcript) return;
    // Apply buffered reasoning so the cached duration matches the full text.
    flushPendingMessageChunks();
    transcript[6](id, durationMs);
    const item = transcript[0]().find((row) => row.id === id);
    if (item?.type === "thinking") {
      rememberThinkingDuration(resolveThreadKey(targetThreadId), item.text, durationMs);
    }
  };

  const removeItem = (id: number, targetThreadId?: string) => {
    dropPendingChunksForId(id);
    setItems((current) => current.filter((item) => item.id !== id), targetThreadId);
    const isCurrent = !getIsUnmounting() && (!targetThreadId || targetThreadId === getCurrentThreadId());
    if (isCurrent) {
      scroll.scrollToBottom();
    }
  };

  const updateToolResult = (
    toolCallId: string,
    name: string,
    result: unknown,
    targetThreadId?: string,
    resultReference?: ToolOutputReference,
  ) => {
    if (name !== GENERATE_IMAGE_TOOL_NAME) {
      const transcript = transcriptFor(targetThreadId);
      if (!transcript) return;
      if (!transcript[5](toolCallId, name, result, resultReference)) {
        transcript[3]({
          id: allocItemId(),
          ...createTranscriptTool({ toolCallId, name, result, resultReference }),
        } as ChatTranscriptItem);
      }
      const isCurrent = !getIsUnmounting() && (!targetThreadId || targetThreadId === getCurrentThreadId());
      if (isCurrent) scroll.scrollToBottom();
      return;
    }
    setItems((current) => {
      const attachment = generatedImageAttachmentFromToolResult(
        result,
        targetThreadId || getCurrentThreadId(),
      );
      const pendingTarget = current.find(
        (item) =>
          item.type === "message" &&
          item.generatedImagePending &&
          (
            item.generatedImageToolCallId === toolCallId ||
            !item.generatedImageToolCallId
          ),
      );
      if (!attachment) {
        if (!pendingTarget) {
          return current;
        }
        return current.map((item) =>
          item.id === pendingTarget.id && item.type === "message"
            ? {
                ...item,
                generatedImagePending: false,
                text: "Image generation did not return an image.",
              }
            : item,
        );
      }
      const exists = current.some(
        (item) =>
          item.type === "message" &&
          item.attachments?.some(
            (existing) => existing.preview_url === attachment.preview_url,
          ),
      );
      if (exists) {
        return pendingTarget
          ? current.filter((item) => item.id !== pendingTarget.id)
          : current;
      }
      if (pendingTarget) {
        return current.map((item) =>
          item.id === pendingTarget.id && item.type === "message"
            ? {
                ...item,
                generatedImagePending: false,
                attachments: [attachment],
              }
            : item,
        );
      }
      return [
        ...current,
        {
          id: allocItemId(),
          type: "message",
          role: "assistant",
          text: "",
          attachments: [attachment],
        } satisfies ChatTranscriptItem,
      ];
    }, targetThreadId);

    const isCurrent = !getIsUnmounting() && (!targetThreadId || targetThreadId === getCurrentThreadId());
    if (isCurrent) {
      scroll.scrollToBottom();
    }
  };

  const updatePlanReviewResult = (
    toolCallId: string,
    result: unknown,
    targetThreadId?: string,
  ) => {
    setItems((current) => {
      const target = findTranscriptPlanReviewTarget(current, toolCallId);
      if (!target) {
        return current;
      }
      const parsed = parsePlanReviewToolResult(result);
      return current.map((item) =>
        item.id === target.id && item.type === "plan_review"
          ? { ...item, ...parsed }
          : item,
      );
    }, targetThreadId);

    const isCurrent = !getIsUnmounting() && (!targetThreadId || targetThreadId === getCurrentThreadId());
    if (isCurrent) {
      scroll.scrollToBottom();
    }
  };

  const updateUserInputRequestResult = (
    toolCallId: string,
    result: unknown,
    targetThreadId?: string,
  ) => {
    setItems((current) => {
      const target = findTranscriptUserInputRequestTarget(current, toolCallId);
      const parsed = parseUserInputRequestToolResult(result);
      if (!parsed.valid) {
        return current;
      }
      const shouldAppendSummary = Boolean(parsed.summary) && (
        !target || target.status !== parsed.status || target.summary !== parsed.summary
      );
      const nextItems = target
        ? current.map((item) =>
            item.id === target.id && item.type === "user_input_request"
              ? { ...item, ...parsed }
              : item,
          )
        : [
            ...current,
            {
              id: allocItemId(),
              ...createTranscriptUserInputRequest({
                toolCallId,
                status: parsed.status,
                answers: parsed.answers,
                summary: parsed.summary,
                result,
              }),
            } satisfies ChatTranscriptItem,
          ];
      if (!shouldAppendSummary) {
        return nextItems;
      }
      return [
        ...nextItems,
        {
          id: allocItemId(),
          type: "message",
          role: parsed.status === "timed_out" ? "assistant" : "user",
          text: parsed.summary,
        } satisfies ChatTranscriptItem,
      ];
    }, targetThreadId);

    const isCurrent = !getIsUnmounting() && (!targetThreadId || targetThreadId === getCurrentThreadId());
    if (isCurrent) {
      scroll.scrollToBottom();
    }
  };

  const updatePlanReview = (
    toolCallId: string | null | undefined,
    patch: Partial<TranscriptPlanReview>,
    targetThreadId?: string,
  ) => {
    if (!toolCallId) {
      return;
    }
    setItems(
      (current) =>
        current.map((item) =>
          item.type === "plan_review" && item.tool_call_id === toolCallId
            ? { ...item, ...patch }
            : item,
        ),
      targetThreadId,
    );
  };

  const updateUserInputRequest = (
    toolCallId: string | null | undefined,
    patch: Partial<TranscriptUserInputRequest>,
    targetThreadId?: string,
  ) => {
    if (!toolCallId) {
      return;
    }
    setItems(
      (current) =>
        current.map((item) =>
          item.type === "user_input_request" && item.tool_call_id === toolCallId && item.status === "pending"
            ? { ...item, ...patch }
            : item,
        ),
      targetThreadId,
    );
  };

  return {
    items,
    layoutRevision,
    composerItems,
    setItems,
    streaming,
    streamSettlement,
    setStreaming,
    controller,
    setController,
    currentStreamThreadId,
    setCurrentStreamThreadId,
    setLocalItems,
    appendItem,
    updateMessage,
    replaceMessage,
    setMessageModel,
    finishThinking,
    removeItem,
    updateTool: (toolCallId: string, update: (item: ChatTranscriptTool) => ChatTranscriptTool, threadId?: string) => {
      transcriptFor(threadId)?.[7].updateTool(toolCallId, update);
    },
    updateToolResult,
    updatePlanReview,
    updatePlanReviewResult,
    updateUserInputRequest,
    updateUserInputRequestResult,
    flushPendingMessageChunks,
  };
}
