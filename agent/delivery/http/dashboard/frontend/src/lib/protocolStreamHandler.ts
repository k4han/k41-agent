import type { ContentBlockDelta, Event as ProtocolEvent } from "@langchain/protocol";
import type { SubagentActivity, TranscriptItem } from "@/components/Transcript";
import type { ChatQueueSnapshot } from "@/lib/useChatMessageQueue";
import { EXECUTE_TOOL_NAME, SEARCH_TOOLS_NAME, toolCallDisplay } from "@/lib/toolCallDisplay";
import {
  applyApplicationEvent,
  mergeToolActivity,
  settleStreamThinking,
  type AssistantIdRef,
  type StreamCallbacks,
  type StreamedRef,
  type StreamThreadIdRef,
} from "@/lib/chatStreamHandler";

type Scope = {
  refs: AssistantIdRef;
  streamed: StreamedRef;
  callbacks: StreamCallbacks;
  tools: Map<string, { name: string; dispatched?: true }>;
  wakeups: Set<string>;
  items: Array<TranscriptItem & { id: number }>;
  descriptor?: SubagentActivity;
  currentMessage: string;
  retryItemId?: number;
  messages: Map<string, { refs: AssistantIdRef; streamed: StreamedRef }>;
  toolBlocks: Map<string, { id: string; name: string; args: string }>;
  outputDeltas: Map<string, unknown[]>;
  commit: () => void;
};

export type ProtocolState = {
  runId: string;
  seq: number;
  scopes: Map<string, Scope>;
};

const object = (value: unknown): Record<string, unknown> =>
  value && typeof value === "object" ? value as Record<string, unknown> : {};

function completeStreamedToolArgs(args: unknown): Record<string, unknown> | undefined {
  if (typeof args === "string") {
    const json = args.trim();
    if (!json.startsWith("{") || !json.endsWith("}")) return;
    try {
      return JSON.parse(json) as Record<string, unknown>;
    } catch {
      return;
    }
  }

  // A block start may carry an empty placeholder for args sent at block finish.
  if (args && typeof args === "object" && !Array.isArray(args) && Object.keys(args).length > 0) {
    return args as Record<string, unknown>;
  }
}

const RETRY_REASONS = new Map([
  ["connection", "Connection lost"],
  ["timeout", "Request timed out"],
  ["rate_limit", "Rate limit reached"],
  ["upstream", "Provider error"],
]);

function clearModelRetry(scope: Scope, threadId: string): boolean {
  if (scope.retryItemId === undefined) return false;
  scope.callbacks.removeItem?.(scope.retryItemId, threadId);
  scope.retryItemId = undefined;
  return true;
}

export function clearProtocolRetries(refs: AssistantIdRef, threadId: string): void {
  if (!refs.protocol) return;
  for (const scope of Array.from(refs.protocol.scopes.values()).reverse()) {
    if (clearModelRetry(scope, threadId)) scope.commit();
  }
}

function showModelRetry(scope: Scope, threadId: string, data: Record<string, unknown>): void {
  const { retry, max_retries: maxRetries, delay_seconds: delay, reason } = data;
  if (typeof retry !== "number" || !Number.isSafeInteger(retry) || retry < 1
    || typeof maxRetries !== "number" || !Number.isSafeInteger(maxRetries) || maxRetries < retry
    || typeof delay !== "number" || !Number.isFinite(delay) || delay < 0) return;

  clearModelRetry(scope, threadId);
  if (scope.refs.id !== null && !scope.streamed.received) {
    scope.callbacks.removeItem?.(scope.refs.id, threadId);
    scope.refs.id = null;
  }
  const detail = RETRY_REASONS.get(String(reason)) ?? "Temporary model error";
  const duration = delay > 0 && delay < 1 ? `${Math.round(delay * 1000)}ms` : `${Number(delay.toFixed(2))}s`;
  const text = `Retrying model (${retry}/${maxRetries}) · ${duration} delay · ${detail}`;
  scope.retryItemId = scope.callbacks.appendItem({ type: "model_retry", text }, "bottom", threadId);
}

function childScope(parent: Scope, descriptor: SubagentActivity, thread: StreamThreadIdRef): Scope {
  let nextId = -1;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const scope: Scope = {
    refs: { id: null }, streamed: { received: false }, callbacks: parent.callbacks,
    tools: new Map(), wakeups: new Set(), items: [], descriptor, currentMessage: "", messages: new Map(),
    toolBlocks: new Map(), outputDeltas: new Map(),
    commit: () => {
      if (timer !== undefined) clearTimeout(timer);
      timer = undefined;
      parent.callbacks.updateToolActivity?.(descriptor.tool_call_id, {
        subagent: { ...scope.descriptor!, items: scope.items.map((item) => ({ ...item })) },
      }, thread.id);
    },
  };
  const schedule = () => { timer ??= setTimeout(scope.commit, 50); };
  const patch = (id: number, update: (item: TranscriptItem & { id: number }) => void) => {
    const item = scope.items.find((row) => row.id === id);
    if (item) update(item);
    schedule();
  };
  scope.callbacks = {
    ...parent.callbacks,
    appendItem: (item) => {
      const id = nextId--;
      scope.items.push({ ...item, id });
      schedule();
      return id;
    },
    updateMessage: (id, text) => patch(id, (item) => {
      if (item.type === "message" || item.type === "thinking") item.text += text;
    }),
    replaceMessage: (id, text) => patch(id, (item) => { if (item.type === "message") item.text = text; }),
    setMessageModel: (id, modelName) => patch(id, (item) => { if (item.type === "message") item.modelName = modelName; }),
    finishThinking: (id, durationMs) => patch(id, (item) => { if (item.type === "thinking") item.durationMs = durationMs; }),
    removeItem: (id) => { scope.items = scope.items.filter((item) => item.id !== id); schedule(); },
    updateToolResult: (id, name, result) => {
      const tool = scope.items.find((item) => item.type === "tool" && item.tool_call_id === id);
      if (tool?.type === "tool") Object.assign(tool, { result, resultReceived: true });
      else scope.items.push({ id: nextId--, type: "tool", tool_call_id: id, name, args: null, result, resultReceived: true });
      schedule();
    },
    updateToolActivity: (id, changes) => {
      const tool = scope.items.find((item) => item.type === "tool" && item.tool_call_id === id);
      if (tool?.type === "tool") Object.assign(tool, mergeToolActivity(tool, changes));
      schedule();
    },
    onContextUsage: undefined,
    onThreadCreated: () => {}, onThreadTitle: undefined,
  };
  return scope;
}

export function handleProtocolEvent(
  input: Record<string, unknown>, refs: AssistantIdRef, streamed: StreamedRef,
  thread: StreamThreadIdRef, callbacks: StreamCallbacks,
): void {
  const event = input as unknown as Omit<ProtocolEvent, "method"> & { method: string };
  const params = object(event.params);
  const namespace = Array.isArray(params.namespace) ? params.namespace as string[] : [];
  const eventId = String(input.event_id || "");
  const runId = eventId.split(":")[0];
  let state = refs.protocol;
  if (!state || (runId && state.runId && state.runId !== runId)) {
    clearProtocolRetries(refs, thread.id);
    const root: Scope = { refs, streamed, callbacks, tools: new Map(), wakeups: new Set(), items: [],
      currentMessage: "", messages: new Map(), toolBlocks: new Map(), outputDeltas: new Map(), commit: () => {} };
    refs.protocol = state = { runId, seq: 0, scopes: new Map([["[]", root]]) };
  }
  if (typeof input.seq === "number") {
    if (input.seq <= state.seq) return;
    state.seq = input.seq;
  }
  let scope = state.scopes.get(JSON.stringify(namespace));
  for (let depth = namespace.length - 1; !scope && depth >= 0; depth--) {
    scope = state.scopes.get(JSON.stringify(namespace.slice(0, depth)));
  }
  scope ??= state.scopes.get("[]")!;
  const dispatch = (data: Record<string, unknown>, target = scope!, argsState: "streaming" | "complete" | "invalid" = "complete") => {
    if (target.retryItemId !== undefined
      && ["tool_call", "plan_review", "user_input_request", "error"].includes(String(data.type))) {
      clearModelRetry(target, thread.id);
    }
    if (data.type === "async_wakeup") {
      const id = String(data.wakeup_id || "");
      if (target.wakeups.has(id)) return;
      target.wakeups.add(id);
    }
    if (data.type === "tool_call") {
      const args = argsState === "streaming" ? completeStreamedToolArgs(data.args) : data.args;
      if (argsState === "streaming" && (!data.name || args === undefined)) return;
      const id = String(data.id || "");
      const name = String(data.name || "unknown");
      const call = argsState === "invalid" ? { name, args } : toolCallDisplay(name, args);
      const previous = target.tools.get(id);
      if (call.name === EXECUTE_TOOL_NAME && (argsState === "streaming"
        || (argsState === "complete" && previous?.dispatched))) return;
      const dispatched = argsState === "invalid" ? undefined : call.dispatched ?? previous?.dispatched;
      target.tools.set(id, { name: call.name, dispatched });
      if (previous) {
        target.callbacks.updateToolActivity?.(id, { ...call, dispatched }, thread.id);
        return;
      }
      data = { ...data, ...call };
    } else if (data.type === "tool_result" && data.name === EXECUTE_TOOL_NAME) {
      const call = target.tools.get(String(data.tool_call_id || ""));
      if (call?.dispatched) data = { ...data, name: call.name };
    }
    applyApplicationEvent(data, target.refs, target.streamed, thread, target.callbacks);
  };
  const ensureTool = (target: Scope, id: string, name: string, args: unknown,
    argsState?: "streaming" | "complete" | "invalid") => {
    dispatch({ type: "tool_call", id, name, args }, target, argsState);
  };
  if (event.method === "lifecycle") {
    const data = object(params.data);
    const terminal = ["completed", "interrupted", "failed"].includes(String(data.event));
    if (namespace.length && data.delegation_id) {
      const key = JSON.stringify(namespace);
      let child = state.scopes.get(key);
      if (!child) {
        const parent = state.scopes.get(JSON.stringify(namespace.slice(0, -1))) || scope;
        const id = String(data.tool_call_id || "");
        ensureTool(parent, id, "delegate_task", { sub_agent: data.agent_name });
        child = childScope(parent, {
          delegation_id: String(data.delegation_id), agent_name: String(data.agent_name || data.graph_name),
          parent_thread_id: namespace.length === 1 ? thread.id : String(parent.descriptor?.thread_id || thread.id),
          thread_id: String(data.thread_id || ""), tool_call_id: id,
          status: String(data.event || "started"), items: [],
        }, thread);
        state.scopes.set(key, child);
      }
      child.descriptor = { ...child.descriptor!, status: String(data.event), error: data.error ? String(data.error) : undefined };
      if (terminal) clearModelRetry(child, thread.id);
      child.commit();
    } else if (!namespace.length) {
      if (data.event === "started" && data.thread_id && (!thread.id || thread.id.startsWith("__pending__"))) {
        callbacks.onThreadCreated(String(data.thread_id), thread);
      }
      if (terminal) {
        for (const child of Array.from(state.scopes.values()).reverse()) {
          clearModelRetry(child, thread.id);
          settleStreamThinking(child.refs, thread, child.callbacks);
          if (child.descriptor && ["started", "running"].includes(child.descriptor.status)) {
            child.descriptor = { ...child.descriptor, status: data.event === "failed" ? "failed" : "completed" };
          }
          child.commit();
        }
      }
    }
    return;
  }
  if (event.method === "messages") {
    const [raw, rawMetadata] = Array.isArray(params.data) ? params.data : [params.data, {}];
    const data = object(raw), metadata = object(rawMetadata);
    const id = String(metadata.run_id || data.id || scope.currentMessage);
    if (data.event === "message-start") {
      scope.currentMessage = id;
      if (!scope.messages.has(id)) scope.messages.set(id, {
        refs: { id: null }, streamed: { received: false },
      });
      if (data.id) scope.messages.set(String(data.id), scope.messages.get(id)!);
    }
    // Text and reasoning use the application's projection, which also handles
    // inline thinking tags, provider quirks, and non-streaming model results.
    // Native blocks supply invocation boundaries and tool-call arguments.
    const blockKey = `${id}:${data.index}`;
    if (data.event === "content-block-start") {
      const content = object(data.content);
      if ((content.type === "tool_call" || content.type === "tool_call_chunk") && content.id) {
        const call = { id: String(content.id), name: String(content.name || ""),
          args: typeof content.args === "string" ? content.args : "" };
        scope.toolBlocks.set(blockKey, call);
        ensureTool(scope, call.id, call.name, content.args ?? "", "streaming");
      }
    }
    if (data.event === "content-block-finish") {
      const content = object(data.content);
      const previous = scope.toolBlocks.get(blockKey);
      const callId = String(content.id || previous?.id || "");
      const name = String(content.name || previous?.name || "unknown");
      const args = content.args ?? previous?.args ?? "";
      if (callId && content.type === "tool_call") {
        ensureTool(scope, callId, name, args);
      } else if (callId && content.type === "invalid_tool_call") {
        ensureTool(scope, callId, name, args, "invalid");
        scope.callbacks.updateToolActivity?.(callId, { executionStatus: "failed" }, thread.id);
        if (typeof content.error === "string" && content.error) {
          scope.callbacks.updateToolResult(callId, name, content.error, thread.id);
        }
      }
      scope.toolBlocks.delete(blockKey);
    }
    if (data.event === "content-block-delta") {
      const delta = object(data.delta) as Partial<ContentBlockDelta> & Record<string, unknown>;
      if (delta.type === "tool-call-delta") {
        const call = scope.toolBlocks.get(blockKey);
        if (call) {
          call.args += String(delta.args || "");
          ensureTool(scope, call.id, call.name, call.args, "streaming");
        }
      }
    }
    return;
  }
  if (event.method === "tools") {
    const data = object(params.data), id = String(data.tool_call_id || "");
    if (data.event === "tool-started") {
      ensureTool(scope, id, String(data.tool_name || "unknown"), data.input || {});
      scope.callbacks.updateToolActivity?.(id, { executionStatus: "running" }, thread.id);
    } else if (data.event === "tool-output-delta") {
      const deltas = scope.outputDeltas.get(id) || [];
      deltas.push(data.delta);
      scope.outputDeltas.set(id, deltas);
      scope.callbacks.updateToolActivity?.(id, { outputDelta: deltas.every((part) => typeof part === "string")
        ? deltas.join("") : [...deltas] }, thread.id);
    } else if (data.event === "tool-finished" || data.event === "tool-error") {
      const output = object(data.output);
      scope.callbacks.updateToolActivity?.(id, {
        executionStatus: data.event === "tool-error" || output.status === "error" ? "failed" : "completed",
      }, thread.id);
      if (data.event === "tool-error" && scope.tools.get(id)?.name === SEARCH_TOOLS_NAME && typeof data.message === "string") {
        scope.callbacks.updateToolResult(id, SEARCH_TOOLS_NAME, data.message, thread.id);
      }
    }
    return;
  }
  if (event.method === "custom:k41") {
    const data = object(params.data);
    if (data.type === "model_retry" && data.projection === "ui") {
      showModelRetry(scope, thread.id, data);
      return;
    }
    if (!namespace.length && data.projection === "ui") {
      if (data.type === "chat_queue" && Array.isArray(data.messages)) {
        callbacks.onChatQueue?.(data as unknown as ChatQueueSnapshot, thread.id);
        return;
      }
      if (data.type === "chat_queue_reverted" && Array.isArray(data.message_ids)) {
        callbacks.onChatQueueReverted?.(data.message_ids.map(String), thread.id);
        return;
      }
      if (data.type === "chat_queue_delivery" && data.message_id) {
        settleStreamThinking(refs, thread, callbacks);
        if (refs.id !== null && !streamed.received) callbacks.removeItem?.(refs.id, thread.id);
        refs.id = null;
        streamed.received = false;
        scope.currentMessage = "";
        scope.messages.clear();
        if (!data.inserted) {
          scope.tools.clear();
          scope.toolBlocks.clear();
          scope.outputDeltas.clear();
        }
        callbacks.appendItem({
          type: "message", role: "user", messageId: String(data.message_id), text: String(data.text || ""),
          attachments: Array.isArray(data.attachments) ? data.attachments : undefined,
        }, data.inserted ? "bottom" : "turn-start", thread.id);
        return;
      }
    }
    if (data.type === "run_state") {
      if (scope.descriptor) {
        scope.descriptor = { ...scope.descriptor, checkpoint_id: String(data.checkpoint_id || "") };
        scope.commit();
      }
      return;
    }
    if (data.projection === "ui" || data.type === "thread_created") {
      const message = scope.messages.get(String(data.message_id || scope.currentMessage));
      const messageUpdate = ["message", "thinking", "final"].includes(String(data.type));
      if (messageUpdate && data.content) clearModelRetry(scope, thread.id);
      if (message && messageUpdate) {
        if (data.content && message.refs.id === null && !scope.streamed.received) {
          message.refs.id = scope.refs.id;
        }
        applyApplicationEvent(data, message.refs, message.streamed, thread, scope.callbacks);
        Object.assign(scope.refs, { id: message.refs.id, thinkingId: message.refs.thinkingId,
          thinkingStartedAt: message.refs.thinkingStartedAt });
        scope.streamed.received = message.streamed.received;
      } else dispatch(data);
      if (data.type === "tool_result" && data.subagent) {
        scope.callbacks.updateToolActivity?.(String(data.tool_call_id), { subagent: data.subagent as SubagentActivity }, thread.id);
      }
    }
  }
}
