import {
  PLAN_MODE_TOOL_NAME,
  createTranscriptPlanReview,
  createTranscriptUserInputRequest,
  createTranscriptTool,
  findTranscriptPlanReviewTarget,
  findTranscriptToolTarget,
  findTranscriptUserInputRequestTarget,
  parsePlanReviewToolResult,
  parseUserInputRequestToolResult,
} from "@/components/Transcript";
import type { TranscriptAttachment, TranscriptItem, SubagentActivity } from "@/components/Transcript";
import {
  ASK_USER_TOOL_NAME,
  normalizeUserInputRequest,
  normalizeUserQuestion,
} from "@/lib/userInputRequest";
import {
  GENERATE_IMAGE_TOOL_NAME,
  generatedImageAttachmentFromToolResult,
} from "@/lib/generatedImages";
import { thinkingDurationFor } from "@/lib/thinkingDurations";
import { EXECUTE_TOOL_NAME, toolCallDisplay } from "@/lib/toolCallDisplay";
import type { ToolOutputReference } from "@/lib/toolOutput";
import type { ToolWorkEvidence } from "@/lib/workspaceRunEvidence";
import { NO_WORKSPACE_KEY, NO_WORKSPACE_LABEL } from "@/lib/workspaceConstants";
import { isNoWorkspace } from "@/lib/workspace";
import type { ProjectSummary, WorkspaceBinding, WorkspaceRef } from "@/types";

export type ThreadSummary = {
  thread_id: string;
  latest_checkpoint_id?: string;
  checkpoint_count?: number;
  platform: string;
  user_id: string;
  channel_id: string;
  agent_name?: string;
  provider?: string;
  model?: string;
  title?: string;
  kind?: string;
  created_at?: string | null;
  updated_at?: string | null;
  workspace?: WorkspaceBinding | null;
  workspace_key?: string;
  workspace_label?: string;
};

export type ThreadListPayload = {
  threads: ThreadSummary[];
  has_more?: boolean;
  next_offset?: number;
};

export type ThreadWorkspaceGroup = {
  key: string;
  label: string;
  threads: ThreadSummary[];
  id?: number | null;
  is_pinned?: boolean;
  status?: ProjectSummary["status"];
  workspace?: WorkspaceBinding | null;
  created_at?: string | null;
  updated_at?: string | null;
};

export type ThreadMessage = {
  id: string | null;
  role: "user" | "assistant" | "tool" | "system";
  content: string;
  model_name?: string;
  source?: string;
  async_wakeup?: { wakeup_id: string; agent_names: string[] };
  /** Model reasoning that preceded this assistant message. */
  thinking?: string;
  message_index?: number;
  source_checkpoint_id?: string;
  parent_checkpoint_id?: string;
  branch?: ThreadMessageBranch;
  name?: string;
  tool_call_id?: string;
  tool_output?: ToolOutputReference;
  work_evidence?: ToolWorkEvidence;
  status?: "error";
  tool_calls?: Array<{ id: string; name: string; args: unknown; subagent?: SubagentActivity }>;
  attachments?: TranscriptAttachment[];
  subagent?: SubagentActivity;
};

export type ThreadMessageBranchOption = {
  checkpoint_id: string;
  message: string;
};

export type ThreadMessageBranch = {
  current: number;
  total: number;
  options: ThreadMessageBranchOption[];
};

export type ThreadMessagesPage = {
  thread_id: string;
  active_checkpoint_id?: string;
  messages: ThreadMessage[];
  total_messages?: number;
  total_user_messages?: number;
  has_more?: boolean;
  next_before?: number | null;
};

export type ThreadMessagesPayload = ThreadMessagesPage & {
  pending_requests?: Record<string, unknown>[];
  pending_browser_handoffs?: Record<string, unknown>[];
  resume_error?: { checkpoint_id: string; code: string; content: string; message?: string } | null;
  platform: string;
  user_id: string;
  channel_id: string;
  agent_name?: string;
  provider?: string;
  model?: string;
  title?: string;
  kind?: string;
  workspace?: WorkspaceBinding | null;
};

export type ThreadTranscriptItem = TranscriptItem & { key: string };

export function restorePendingChatRequests(
  rows: ThreadTranscriptItem[], requests?: Record<string, unknown>[],
): ThreadTranscriptItem[] {
  if (!requests) return rows;
  const pending = requests.map((value) => {
    const interruptId = String(value.interrupt_id || "");
    const toolCallId = String(value.tool_call_id || "");
    const key = `pending-${interruptId || toolCallId}`;
    if (value.type === "plan_review") {
      return { key, ...createTranscriptPlanReview({ toolCallId, interruptId, plan: String(value.plan || "") }) };
    }
    const request = normalizeUserInputRequest(value);
    return { key, ...createTranscriptUserInputRequest({ toolCallId: request.tool_call_id,
      interruptId: request.interrupt_id, title: request.title, questions: request.questions, submitLabel: request.submit_label }) };
  });
  const restored = rows.flatMap(row => {
    if ((row.type !== "plan_review" && row.type !== "user_input_request") || row.status !== "pending") return [row];
    const index = pending.findIndex(item => item.type === row.type && item.tool_call_id === row.tool_call_id);
    if (index < 0) return [];
    const [request] = pending.splice(index, 1);
    return [{ ...request, key: row.key }];
  });
  return [...restored, ...pending];
}

export function threadMessageKey(index: number, id: string | null): string {
  return `message-${index}-${id || "unknown"}`;
}

export function threadApiPath(threadId: string, checkpointId?: string): string {
  const path = `/dashboard-api/chat-history/${encodeURIComponent(threadId)}`;
  if (!checkpointId) {
    return path;
  }
  return `${path}?checkpoint_id=${encodeURIComponent(checkpointId)}`;
}

export function chatThreadHref(threadId: string): string {
  return `/c/${encodeURIComponent(threadId)}`;
}

export function threadWorkspaceKey(thread: ThreadSummary): string {
  if (thread.workspace_key === "temp" || isNoWorkspace(thread.workspace)) return NO_WORKSPACE_KEY;
  if (thread.workspace_key) {
    return thread.workspace_key;
  }
  const workspace = thread.workspace;
  if (!workspace || !workspace.scope) {
    // Backend may return ``workspace: {}`` for legacy threads; treat that the
    // same as a missing workspace so the key stays a stable, comparable
    // sentinel rather than ``"undefined:undefined"``.
    return NO_WORKSPACE_KEY;
  }
  return workspace.scope.key || NO_WORKSPACE_KEY;
}

export function threadWorkspaceLabel(thread: ThreadSummary): string {
  if (threadWorkspaceKey(thread) === NO_WORKSPACE_KEY) return NO_WORKSPACE_LABEL;
  if (!thread.workspace) {
    return thread.workspace_label || NO_WORKSPACE_LABEL;
  }
  return thread.workspace_label || thread.workspace.scope.label || NO_WORKSPACE_LABEL;
}

export function threadLatestTimestamp(thread: ThreadSummary): number {
  const ts = thread.updated_at
    ? Date.parse(thread.updated_at)
    : thread.created_at
      ? Date.parse(thread.created_at)
      : 0;
  return Number.isNaN(ts) ? 0 : ts;
}

export function sortThreadsByLatest(threads: ThreadSummary[]): ThreadSummary[] {
  return [...threads].sort((left, right) => {
    const leftTime = threadLatestTimestamp(left);
    const rightTime = threadLatestTimestamp(right);
    if (leftTime !== rightTime) {
      return rightTime - leftTime;
    }
    return 0;
  });
}

export function groupLatestTimestamp(group: ThreadWorkspaceGroup): number {
  let latest = 0;
  for (const thread of group.threads) {
    const ts = threadLatestTimestamp(thread);
    if (ts > latest) {
      latest = ts;
    }
  }
  if (latest === 0 && group.updated_at) {
    const ts = Date.parse(group.updated_at);
    if (!Number.isNaN(ts)) latest = ts;
  }
  if (latest === 0 && group.created_at) {
    const ts = Date.parse(group.created_at);
    if (!Number.isNaN(ts)) latest = ts;
  }
  return latest;
}

export function sortWorkspaceGroups<T extends ThreadWorkspaceGroup>(groups: T[]): T[] {
  return [...groups].sort((left, right) => {
    if (Boolean(left.is_pinned) !== Boolean(right.is_pinned)) {
      return left.is_pinned ? -1 : 1;
    }
    const leftTime = groupLatestTimestamp(left);
    const rightTime = groupLatestTimestamp(right);
    if (leftTime !== rightTime) {
      return rightTime - leftTime;
    }
    return 0;
  });
}

export function groupThreadsByWorkspace(threads: ThreadSummary[]): ThreadWorkspaceGroup[] {
  const groups: ThreadWorkspaceGroup[] = [];
  const groupIndexes = new Map<string, number>();

  const sortedThreads = sortThreadsByLatest(threads);
  sortedThreads.forEach((thread) => {
    const key = threadWorkspaceKey(thread);
    const existingIndex = groupIndexes.get(key);
    if (existingIndex !== undefined) {
      groups[existingIndex].threads.push(thread);
      return;
    }

    groupIndexes.set(key, groups.length);
    groups.push({
      key,
      label: threadWorkspaceLabel(thread),
      threads: [thread],
    });
  });

  return sortWorkspaceGroups(groups);
}

export function toThreadTranscript(
  messages: ThreadMessage[],
  threadId?: string | null,
  messageOffset = 0,
): ThreadTranscriptItem[] {
  const items: ThreadTranscriptItem[] = [];
  const wakeups = new Set<string>();
  const dispatchedTools = new Map<string, string>();
  const failedCalls = new Set(messages.flatMap((msg) =>
    msg.role === "tool" && msg.status === "error" && msg.tool_call_id ? [msg.tool_call_id] : [],
  ));

  messages.forEach((msg, index) => {
    // Keep fallback keys stable when older pages are prepended.
    const messageIndex = messageOffset + index;
    if (msg.source === "async_subagent") {
      const wakeup = msg.async_wakeup;
      if (wakeup?.wakeup_id && !wakeups.has(wakeup.wakeup_id)) {
        wakeups.add(wakeup.wakeup_id);
        items.push({ key: `async-wakeup-${wakeup.wakeup_id}`, type: "async_wakeup",
          wakeup_id: wakeup.wakeup_id, agentNames: Array.from(new Set(wakeup.agent_names)),
        });
      }
      return;
    }
    if (msg.role === "tool") {
      const name = msg.name === EXECUTE_TOOL_NAME && msg.tool_call_id
        ? dispatchedTools.get(msg.tool_call_id) ?? msg.name
        : msg.name;
      if (name === GENERATE_IMAGE_TOOL_NAME) {
        const attachment = generatedImageAttachmentFromToolResult(msg.content, threadId);
        if (attachment) {
          items.push({
            key: `generated-image-${messageIndex}-${msg.tool_call_id || "unknown"}`,
            type: "message",
            role: "assistant",
            text: "",
            attachments: [attachment],
          });
        }
        return;
      }

      if (msg.status !== "error" && name === ASK_USER_TOOL_NAME) {
        const parsed = parseUserInputRequestToolResult(msg.content);
        if (!parsed.valid) {
          return;
        }
        const target = findTranscriptUserInputRequestTarget(items, msg.tool_call_id);
        if (target) {
          Object.assign(target, parsed);
        } else {
          items.push({
            key: `user-input-result-${messageIndex}-${msg.tool_call_id || "unknown"}`,
            ...createTranscriptUserInputRequest({
              toolCallId: msg.tool_call_id,
              status: parsed.status,
              answers: parsed.answers,
              summary: parsed.summary,
              result: msg.content,
            }),
          });
        }
        if (parsed.summary) {
          items.push({
            key: `user-input-summary-${messageIndex}-${msg.tool_call_id || "unknown"}`,
            type: "message",
            role: parsed.status === "timed_out" ? "assistant" : "user",
            text: parsed.summary,
            controlReply: true,
          });
        }
        return;
      }

      if (msg.status !== "error" && (name === PLAN_MODE_TOOL_NAME || name === "plan_mode_respond")) {
        const planTarget = findTranscriptPlanReviewTarget(items, msg.tool_call_id);
        if (planTarget) {
          Object.assign(planTarget, parsePlanReviewToolResult(msg.content));
          return;
        }
        items.push({
          key: `plan-review-result-${messageIndex}-${msg.tool_call_id || "unknown"}`,
          ...createTranscriptPlanReview({
            toolCallId: msg.tool_call_id,
            ...parsePlanReviewToolResult(msg.content),
          }),
        });
        return;
      }

      const target = findTranscriptToolTarget(items, msg.tool_call_id, name);
      const failure = msg.status === "error" ? { executionStatus: "failed" as const } : {};
      const evidence = msg.work_evidence ? { workEvidence: msg.work_evidence } : {};

      if (target) {
        Object.assign(target, failure, evidence);
        if (msg.subagent) target.subagent = msg.subagent;
        target.result = msg.content;
        target.resultReceived = true;
        if (msg.tool_output) target.resultReference = msg.tool_output;
        else delete target.resultReference;
        target.tool_call_id = target.tool_call_id || msg.tool_call_id || null;
        target.name = target.name || name || "unknown";
        return;
      }

      items.push({
        key: `tool-result-${messageIndex}-${msg.tool_call_id || name || "unknown"}`,
        ...createTranscriptTool({
          toolCallId: msg.tool_call_id,
          name,
          result: msg.content,
          resultReference: msg.tool_output,
        }),
        ...failure,
        ...evidence,
        subagent: msg.subagent,
      });
      return;
    }

    if (msg.role === "assistant" && msg.thinking?.trim()) {
      items.push({
        key: `thinking-${messageIndex}-${msg.id || "unknown"}`,
        type: "thinking",
        messageId: msg.id || undefined,
        text: msg.thinking,
        durationMs: thinkingDurationFor(threadId, msg.thinking),
      });
    }

    if (msg.content || !msg.tool_calls?.length) {
      const resolvedAttachments = msg.attachments?.map((att) => {
        if (att.kind === "image" && att.base64 && !att.preview_url) {
          return { ...att, preview_url: `data:${att.mime_type};base64,${att.base64}` };
        }
        return att;
      });
      items.push({
        key: threadMessageKey(messageIndex, msg.id),
        type: "message",
        messageId: msg.id || undefined,
        role: msg.role,
        text: msg.content,
        modelName: msg.model_name,
        messageIndex: msg.message_index,
        sourceCheckpointId: msg.source_checkpoint_id,
        parentCheckpointId: msg.parent_checkpoint_id,
        branch: msg.branch,
        attachments: resolvedAttachments,
      });
    }

    if (msg.tool_calls?.length) {
      msg.tool_calls.forEach((toolCall, toolCallIndex) => {
        const call = toolCallDisplay(toolCall.name, toolCall.args);
        if (call.dispatched && toolCall.id) dispatchedTools.set(toolCall.id, call.name);
        if (call.name === GENERATE_IMAGE_TOOL_NAME) {
          return;
        }
        const failed = failedCalls.has(toolCall.id);
        if (!failed && call.name === ASK_USER_TOOL_NAME) {
          const args = call.args as { title?: unknown; questions?: unknown; submit_label?: unknown } | null;
          const questions = Array.isArray(args?.questions)
            ? args.questions
                .map(normalizeUserQuestion)
                .filter((question): question is NonNullable<ReturnType<typeof normalizeUserQuestion>> => Boolean(question))
            : [];
          const existingRequest = findTranscriptUserInputRequestTarget(items, toolCall.id);
          if (existingRequest) {
            if (!existingRequest.questions.length) {
              existingRequest.questions = questions;
            }
            if (!existingRequest.title && typeof args?.title === "string") {
              existingRequest.title = args.title;
            }
            return;
          }
          items.push({
            key: `user-input-request-${messageIndex}-${toolCallIndex}-${toolCall.id || "unknown"}`,
            ...createTranscriptUserInputRequest({
              toolCallId: toolCall.id,
              title: typeof args?.title === "string" ? args.title : "",
              questions,
              submitLabel: typeof args?.submit_label === "string" ? args.submit_label : "",
            }),
          });
          return;
        }
        if (!failed && (call.name === PLAN_MODE_TOOL_NAME || call.name === "plan_mode_respond")) {
          const args = call.args as { plan?: unknown } | null;
          const existingPlanReview = findTranscriptPlanReviewTarget(items, toolCall.id);
          if (existingPlanReview) {
            if (!existingPlanReview.plan && typeof args?.plan === "string") {
              existingPlanReview.plan = args.plan;
            }
            return;
          }
          items.push({
            key: `plan-review-${messageIndex}-${toolCallIndex}-${toolCall.id || "unknown"}`,
            ...createTranscriptPlanReview({
              toolCallId: toolCall.id,
              plan: typeof args?.plan === "string" ? args.plan : "",
            }),
          });
          return;
        }
        items.push({
          key: `tool-call-${messageIndex}-${toolCallIndex}-${toolCall.id || "unknown"}`,
          subagent: toolCall.subagent,
          ...createTranscriptTool({
            ...call,
            toolCallId: toolCall.id,
          }),
        });
      });
    }
  });

  return items;
}

export function prependIndependentThreadPage(
  page: ThreadMessagesPage,
  current: ThreadMessagesPage,
  currentItems: ThreadTranscriptItem[],
): ThreadTranscriptItem[] | undefined {
  const offset = page.next_before ?? 0;
  if (page.thread_id !== current.thread_id || page.active_checkpoint_id !== current.active_checkpoint_id
    || offset + page.messages.length !== current.next_before) return undefined;
  // Tool calls, their results, and wakeup markers can change how the next
  // page is projected. Normalize the combined history for those pages.
  if (page.messages.some((message) => message.role === "tool" || message.tool_calls?.length
    || message.source === "async_subagent")) return undefined;
  return [...toThreadTranscript(page.messages, page.thread_id, offset), ...currentItems];
}
