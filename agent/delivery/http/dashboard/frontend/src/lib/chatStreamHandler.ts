import type { TranscriptItem, TranscriptTool } from "@/components/Transcript";
import {
  PLAN_MODE_TOOL_NAME,
  createTranscriptPlanReview,
  createTranscriptUserInputRequest,
  createTranscriptTool,
} from "@/components/Transcript";
import type { AppendScrollMode } from "@/lib/chatTypes";
import type { ContextUsage } from "@/lib/chatStreamStore";
import { parseContextBreakdown, type WorkspaceRef } from "@/types";
import { CUSTOM_DOM_EVENTS, STREAM_ERROR_CODES, STREAM_EVENTS } from "@/lib/eventConstants";
import { GENERATE_IMAGE_TOOL_NAME } from "@/lib/generatedImages";
import type { ProtocolState } from "@/lib/protocolStreamHandler";
import type { ChatQueueSnapshot } from "@/lib/useChatMessageQueue";
import type { ToolOutputReference } from "@/lib/toolOutput";
import {
  ASK_USER_TOOL_NAME,
  normalizeUserInputRequest,
} from "@/lib/userInputRequest";

// ── Callback interface for stream event handling ──

export interface StreamCallbacks {
  appendItem: (item: TranscriptItem, mode: AppendScrollMode, threadId?: string) => number;
  updateMessage: (id: number, chunk: string, threadId?: string) => void;
  replaceMessage?: (id: number, text: string, threadId?: string) => void;
  setMessageModel?: (id: number, modelName: string, threadId?: string) => void;
  finishThinking?: (id: number, durationMs: number, threadId?: string) => void;
  removeItem?: (id: number, threadId?: string) => void;
  updateToolResult: (toolCallId: string, name: string, result: unknown, threadId?: string, reference?: ToolOutputReference) => void;
  updatePlanReviewResult: (toolCallId: string, result: unknown, threadId?: string) => void;
  updateUserInputRequestResult: (toolCallId: string, result: unknown, threadId?: string) => void;
  onThreadCreated: (threadId: string, streamThreadIdRef: StreamThreadIdRef) => void;
  onThreadTitle?: (threadId: string, title: string) => void;
  onChatQueue?: (queue: ChatQueueSnapshot, threadId: string) => void;
  onChatQueueReverted?: (messageIds: string[], threadId: string) => void;
  onContextUsage?: (usage: ContextUsage, threadId: string) => void;
  onBrowserHandoffChange?: (pending: boolean, threadId: string) => void;
  updateToolActivity?: (toolCallId: string, patch: Partial<TranscriptTool>, threadId: string) => void;
}

function streamToolOutputReference(value: unknown): ToolOutputReference | undefined {
  if (!value || typeof value !== "object") return undefined;
  const { run_id, seq, message_id } = value as Record<string, unknown>;
  if (typeof run_id === "string" && run_id && typeof seq === "number" && Number.isSafeInteger(seq)
    && seq > 0 && typeof message_id === "string" && message_id) {
    return { run_id, seq, message_id };
  }
}

export function mergeToolActivity<T extends TranscriptTool>(item: T, patch: Partial<TranscriptTool>): T {
  const staleSubagent = item.subagent?.execution_mode === "async"
    && patch.subagent?.delegation_id === item.subagent.delegation_id
    && (patch.subagent.version ?? 0) < (item.subagent.version ?? 0);
  const receivedItems = patch.subagent?.items;
  const previousItems = item.subagent?.items;
  const activityItems = receivedItems?.length === 0
    ? previousItems?.filter((row) => row.type !== "model_retry") ?? receivedItems
    : receivedItems ?? previousItems;
  return {
    ...item,
    ...patch,
    subagent: staleSubagent ? item.subagent : patch.subagent ? {
      ...item.subagent,
      ...patch.subagent,
      items: activityItems,
    } : item.subagent,
  };
}

// ── Mutable refs shared across event handling ──

export type AssistantIdRef = {
  protocol?: ProtocolState;
  id: number | null;
  /** Thinking block that is still receiving reasoning deltas. */
  thinkingId?: number | null;
  thinkingStartedAt?: number;
};
export type StreamedRef = { received: boolean };
export type StreamThreadIdRef = { id: string; message: string; workspace?: WorkspaceRef | null };

const WORKSPACE_FILE_ACTION_REGEX = /(?:^|_)(?:write|edit|patch|create|delete|remove|modify|save|append|mkdir|touch|rm|mv|cp)(?:_|$)/i;
const KNOWN_WORKSPACE_AFFECTING_TOOLS = new Set([
  "write",
  "edit",
  "bash",
  "shell",
  "terminal",
  "write_process_input",
  "write_to_file",
  "replace_file_content",
  "create_file",
  "delete_file",
  "patch",
  "apply_diff",
  "save_file",
  "append_file",
  "acp_edit",
  "acp_execute",
  "acp_delete",
  "acp_move",
]);

const WORKSPACE_READ_ONLY_TOOLS = new Set([
  "read",
  "read_file",
  "view_file",
  "list_dir",
  "glob",
  "grep",
  "search",
  "search_web",
  "web_search",
  "read_url_content",
  "fetch_url",
  "read_process_output",
  "browse_page",
  "read_browser_page",
  "ask_user",
  "plan_mode",
]);

export function isWorkspaceAffectingTool(toolName: string): boolean {
  const normalized = toolName.trim().toLowerCase();
  if (!normalized || WORKSPACE_READ_ONLY_TOOLS.has(normalized)) {
    return false;
  }
  if (KNOWN_WORKSPACE_AFFECTING_TOOLS.has(normalized)) {
    return true;
  }
  return WORKSPACE_FILE_ACTION_REGEX.test(normalized);
}

// Any of these means the model stopped reasoning and moved on.
const THINKING_SETTLING_EVENTS: ReadonlySet<unknown> = new Set([
  STREAM_EVENTS.ASYNC_WAKEUP,
  STREAM_EVENTS.MESSAGE,
  STREAM_EVENTS.FINAL,
  STREAM_EVENTS.TOOL_CALL,
  STREAM_EVENTS.PLAN_REVIEW,
  STREAM_EVENTS.USER_INPUT_REQUEST,
  STREAM_EVENTS.ERROR,
]);

/** Close the open thinking block, recording how long the model reasoned. */
export function settleStreamThinking(
  assistantIdRef: AssistantIdRef,
  streamThreadIdRef: StreamThreadIdRef,
  callbacks: Pick<StreamCallbacks, "finishThinking">,
): void {
  const thinkingId = assistantIdRef.thinkingId;
  if (thinkingId === null || thinkingId === undefined) return;
  const startedAt = assistantIdRef.thinkingStartedAt;
  assistantIdRef.thinkingId = null;
  assistantIdRef.thinkingStartedAt = undefined;
  if (startedAt !== undefined) {
    callbacks.finishThinking?.(thinkingId, Date.now() - startedAt, streamThreadIdRef.id);
  }
}

// ── Core event handler ──

export function applyApplicationEvent(
  event: Record<string, unknown>,
  assistantIdRef: AssistantIdRef,
  streamedRef: StreamedRef,
  streamThreadIdRef: StreamThreadIdRef,
  callbacks: StreamCallbacks,
): void {
  if (THINKING_SETTLING_EVENTS.has(event.type)) {
    settleStreamThinking(assistantIdRef, streamThreadIdRef, callbacks);
  }

  if (event.type === STREAM_EVENTS.ASYNC_WAKEUP) {
    const wakeupId = String(event.wakeup_id || "");
    if (!wakeupId) return;
    if (assistantIdRef.id !== null && !streamedRef.received) {
      callbacks.removeItem?.(assistantIdRef.id, streamThreadIdRef.id);
    }
    callbacks.appendItem({ type: "async_wakeup", wakeup_id: wakeupId,
      agentNames: Array.from(new Set(Array.isArray(event.agent_names)
        ? event.agent_names.filter((name): name is string => typeof name === "string" && Boolean(name.trim())) : [])),
    }, "bottom", streamThreadIdRef.id);
    assistantIdRef.id = null;
    streamedRef.received = false;
    return;
  }

  if (event.type === STREAM_EVENTS.THINKING) {
    const content = String(event.content || "");
    if (!content) {
      return;
    }
    if (assistantIdRef.thinkingId === null || assistantIdRef.thinkingId === undefined) {
      if (assistantIdRef.id !== null) {
        // Reasoning replaces the generic status placeholder of a new turn.
        // After visible text, it ends that bubble so later text follows it;
        // `received` stays set, so the closing `final` is still ignored.
        if (!streamedRef.received) {
          callbacks.removeItem?.(assistantIdRef.id, streamThreadIdRef.id);
        }
        assistantIdRef.id = null;
      }
      assistantIdRef.thinkingId = callbacks.appendItem(
        { type: "thinking", text: "", ...(event.message_id ? { messageId: String(event.message_id) } : {}) },
        "bottom",
        streamThreadIdRef.id,
      );
      assistantIdRef.thinkingStartedAt = Date.now();
    }
    callbacks.updateMessage(assistantIdRef.thinkingId, content, streamThreadIdRef.id);
    return;
  }

  if (event.type === STREAM_EVENTS.THREAD_CREATED) {
    const threadId = String(event.thread_id || "");
    if (!threadId) {
      return;
    }
    callbacks.onThreadCreated(threadId, streamThreadIdRef);
    return;
  }

  if (event.type === STREAM_EVENTS.THREAD_TITLE) {
    const threadId = String(event.thread_id || "");
    const title = String(event.title || "").trim();
    if (!threadId || !title) {
      return;
    }
    callbacks.onThreadTitle?.(threadId, title);
    return;
  }

  if (event.type === STREAM_EVENTS.CONTEXT_USAGE) {
    if (event.estimated !== false) {
      return;
    }
    const eventThreadId = typeof event.thread_id === "string" ? event.thread_id : "";
    if (eventThreadId && streamThreadIdRef.id && eventThreadId !== streamThreadIdRef.id) {
      return;
    }
    const tokens = event.current_context_tokens;
    const limit = event.context_window;
    if (typeof tokens !== "number" || !Number.isSafeInteger(tokens) || tokens < 0
      || typeof limit !== "number" || !Number.isSafeInteger(limit) || limit <= 0) {
      return;
    }
    callbacks.onContextUsage?.({
      pool_name: typeof event.pool_name === "string" ? event.pool_name : null,
      current_context_tokens: tokens,
      context_window: limit,
      has_context_usage: event.has_context_usage !== false,
      context_updated_at: typeof event.context_updated_at === "string"
        && Number.isFinite(Date.parse(event.context_updated_at)) ? event.context_updated_at : undefined,
      reserved_tokens: typeof event.reserved_tokens === "number" && Number.isSafeInteger(event.reserved_tokens)
        && event.reserved_tokens > 0 ? event.reserved_tokens : undefined,
      provider: typeof event.provider === "string" ? event.provider : undefined,
      model: typeof event.model === "string" ? event.model : undefined,
      input_tokens: typeof event.input_tokens === "number" && Number.isSafeInteger(event.input_tokens)
        && event.input_tokens >= 0 ? event.input_tokens : undefined,
      output_tokens: typeof event.output_tokens === "number" && Number.isSafeInteger(event.output_tokens)
        && event.output_tokens >= 0 ? event.output_tokens : undefined,
      cache_read_tokens: typeof event.cache_read_tokens === "number" && Number.isSafeInteger(event.cache_read_tokens)
        && event.cache_read_tokens >= 0 ? event.cache_read_tokens : undefined,
      context_breakdown: parseContextBreakdown(event.context_breakdown),
    }, streamThreadIdRef.id);
    return;
  }

  if (event.type === STREAM_EVENTS.MESSAGE) {
    const content = String(event.content || "");
    if (!content) {
      return;
    }
    if (assistantIdRef.id === null) {
      assistantIdRef.id = callbacks.appendItem(
        { type: "message", role: "assistant", text: "", ...(event.message_id ? { messageId: String(event.message_id) } : {}) },
        "bottom",
        streamThreadIdRef.id,
      );
    }
    if (!streamedRef.received && callbacks.replaceMessage) {
      callbacks.replaceMessage(assistantIdRef.id, content, streamThreadIdRef.id);
    } else {
      callbacks.updateMessage(assistantIdRef.id, content, streamThreadIdRef.id);
    }
    streamedRef.received = true;
    return;
  }

  if (event.type === STREAM_EVENTS.TOOL_CALL) {
    const toolName = String(event.name || "unknown");
    if (toolName === GENERATE_IMAGE_TOOL_NAME) {
      if (assistantIdRef.id !== null && !streamedRef.received) {
        callbacks.removeItem?.(assistantIdRef.id, streamThreadIdRef.id);
      }
      callbacks.appendItem(
        {
          type: "message",
          role: "assistant",
          text: "",
          generatedImagePending: true,
          generatedImageToolCallId: String(event.id || "") || null,
        },
        "bottom",
        streamThreadIdRef.id,
      );
      assistantIdRef.id = null;
      streamedRef.received = false;
      return;
    }
    if (
      toolName === PLAN_MODE_TOOL_NAME
      || toolName === ASK_USER_TOOL_NAME
    ) {
      return;
    }
    if (assistantIdRef.id !== null && !streamedRef.received) {
      callbacks.removeItem?.(assistantIdRef.id, streamThreadIdRef.id);
    }
    callbacks.appendItem(
      createTranscriptTool({
        toolCallId: String(event.id || ""),
        name: toolName,
        args: event.args ?? null,
        dispatched: event.dispatched === true,
      }),
      "bottom",
      streamThreadIdRef.id,
    );
    assistantIdRef.id = null;
    streamedRef.received = false;
    return;
  }

  if (event.type === "browser_handoff_request") {
    callbacks.onBrowserHandoffChange?.(true, streamThreadIdRef.id);
    if (typeof window !== "undefined") window.dispatchEvent(new CustomEvent("k41-browser-handoff", {
      detail: { threadId: streamThreadIdRef.id },
    }));
    return;
  }

  if (event.type === "browser_handoff_settled") {
    callbacks.onBrowserHandoffChange?.(false, streamThreadIdRef.id);
    return;
  }

  if (event.type === STREAM_EVENTS.TOOL_RESULT) {
    const toolName = String(event.name || "unknown");
    const toolCallId = String(event.tool_call_id || "");
    const failed = event.status === "error";
    if (toolName === "browser_handoff") {
      callbacks.onBrowserHandoffChange?.(false, streamThreadIdRef.id);
    }
    if (!failed && (toolName === PLAN_MODE_TOOL_NAME || toolName === "plan_mode_respond")) {
      callbacks.updatePlanReviewResult(
        toolCallId,
        event.content ?? null,
        streamThreadIdRef.id,
      );
      return;
    }
    if (!failed && toolName === ASK_USER_TOOL_NAME) {
      callbacks.updateUserInputRequestResult(
        toolCallId,
        event.content ?? null,
        streamThreadIdRef.id,
      );
      return;
    }
    callbacks.updateToolResult(
      toolCallId,
      toolName,
      event.content ?? null,
      streamThreadIdRef.id,
      streamToolOutputReference(event.tool_output),
    );
    if (failed || event.work_evidence) {
      callbacks.updateToolActivity?.(toolCallId, {
        ...(failed ? { executionStatus: "failed" as const } : {}),
        ...(event.work_evidence ? { workEvidence: event.work_evidence as TranscriptTool["workEvidence"] } : {}),
      }, streamThreadIdRef.id);
    }
    // Refresh the workspace only when the agent runs file-modifying tools.
    // Read-only tools (e.g. read, grep, glob, web search) are filtered out,
    // and external writes or long-running processes are covered by fallback polling.
    if (
      streamThreadIdRef.id
      && typeof window !== "undefined"
      && isWorkspaceAffectingTool(toolName)
    ) {
      window.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.WORKSPACE_CHANGED, {
        detail: { threadId: streamThreadIdRef.id },
      }));
    }
    return;
  }

  if (event.type === STREAM_EVENTS.PLAN_REVIEW) {
    if (assistantIdRef.id !== null && !streamedRef.received) {
      callbacks.removeItem?.(assistantIdRef.id, streamThreadIdRef.id);
    }
    callbacks.appendItem(
      createTranscriptPlanReview({
        toolCallId: String(event.tool_call_id || ""),
        interruptId: String(event.interrupt_id || ""),
        plan: String(event.plan || ""),
      }),
      "bottom",
      streamThreadIdRef.id,
    );
    assistantIdRef.id = null;
    streamedRef.received = false;
    return;
  }

  if (event.type === STREAM_EVENTS.USER_INPUT_REQUEST) {
    if (assistantIdRef.id !== null && !streamedRef.received) {
      callbacks.removeItem?.(assistantIdRef.id, streamThreadIdRef.id);
    }
    const request = normalizeUserInputRequest(event);
    callbacks.appendItem(
      createTranscriptUserInputRequest({
        toolCallId: request.tool_call_id,
        interruptId: request.interrupt_id,
        title: request.title,
        questions: request.questions,
        submitLabel: request.submit_label,
      }),
      "bottom",
      streamThreadIdRef.id,
    );
    assistantIdRef.id = null;
    streamedRef.received = false;
    return;
  }

  if (event.type === STREAM_EVENTS.ERROR) {
    if (assistantIdRef.id !== null && !streamedRef.received) {
      callbacks.removeItem?.(assistantIdRef.id, streamThreadIdRef.id);
      assistantIdRef.id = null;
    }
    if (event.code === STREAM_ERROR_CODES.EXECUTION_STOPPED) return;
    const errorMessage = String(event.message || event.content || "Chat failed");
    callbacks.appendItem(
      {
        type: "message",
        role: "error",
        text: errorMessage,
      },
      "bottom",
      streamThreadIdRef.id,
    );
    return;
  }

  if (event.type === STREAM_EVENTS.FINAL) {
    const modelName = typeof event.model_name === "string" ? event.model_name : "";
    // ACP agents stream this text as `message` events. Text then a tool then the
    // end resets `received`, so that check alone would show it a second time.
    if (streamedRef.received || event.already_streamed === true) {
      if (modelName && assistantIdRef.id !== null) {
        callbacks.setMessageModel?.(assistantIdRef.id, modelName, streamThreadIdRef.id);
      }
      return;
    }
    const content = String(event.content || "");
    if (!content) {
      return;
    }
    if (assistantIdRef.id === null) {
      assistantIdRef.id = callbacks.appendItem(
        { type: "message", role: "assistant", text: "", ...(event.message_id ? { messageId: String(event.message_id) } : {}) },
        "bottom",
        streamThreadIdRef.id,
      );
    }
    if (modelName) callbacks.setMessageModel?.(assistantIdRef.id, modelName, streamThreadIdRef.id);
    if (callbacks.replaceMessage) {
      callbacks.replaceMessage(assistantIdRef.id, content, streamThreadIdRef.id);
    } else {
      callbacks.updateMessage(assistantIdRef.id, content, streamThreadIdRef.id);
    }
    streamedRef.received = true;
  }
}

// ── NDJSON stream reader ──

export async function readNDJSONStream(
  body: ReadableStream<Uint8Array>,
  onEvent: (event: Record<string, unknown>) => void,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";

    for (const line of lines) {
      if (!line.trim()) {
        continue;
      }
      onEvent(JSON.parse(line) as Record<string, unknown>);
    }

    if (done) {
      break;
    }
  }

  if (buffer.trim()) {
    onEvent(JSON.parse(buffer) as Record<string, unknown>);
  }
}
