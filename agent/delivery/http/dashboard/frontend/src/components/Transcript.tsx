import {
  Check,
  ChevronLeft,
  ChevronRight,
  ChevronsRight,
  CircleAlert,
  Code,
  Download,
  Expand,
  ExternalLink,
  Eye,
  FilePenLine,
  FileText,
  GitBranch,
  Globe,
  GripHorizontal,
  Image as ImageIcon,
  Info,
  Loader2,
  Maximize2,
  Monitor,
  PanelTop,
  Pencil,
  RotateCcw,
  Search,
  Shrink,
  Smartphone,
  Tablet,
  Terminal,
  Wrench,
  X,
  ZoomIn,
  ZoomOut,
  type LucideIcon,
} from "lucide-solid";
import {
  createEffect,
  createMemo,
  createSignal,
  For,
  onCleanup,
  onMount,
  Show,
  type Accessor,
  type JSX,
} from "solid-js";
import { Dynamic } from "solid-js/web";

import { AgentPicker } from "@/components/AgentPicker";
import { CopyButton } from "@/components/CopyButton";
import { Dialog } from "@/components/Dialog";
import { InfoTooltip } from "@/components/InfoTooltip";
import { browserImageUrl } from "@/lib/browserViewer";
import { Markdown } from "@/components/Markdown";
import { StatusIndicator } from "@/components/StatusIndicator";
import { SubagentDetails } from "@/components/SubagentDetails";
import { ToolCallDiff } from "@/components/ToolCallDiff";
import { TranscriptThinkingBlock } from "@/components/TranscriptThinkingBlock";
import { useToast } from "@/components/Toast";
import { apiFetch } from "@/lib/api";
import { isChatStatusText } from "@/lib/chatStatus";
import { getSharedDarkMode } from "@/lib/theme";
import { toolCallSummary } from "@/lib/toolCallSummary";
import { parseToolDiff, toolDiffPath } from "@/lib/toolDiff";
import { toolResultDisplay } from "@/lib/toolCallDisplay";
import { hasToolCallResult } from "@/lib/toolCallStatus";
import { toolOutputUrl, type ToolOutputReference } from "@/lib/toolOutput";
import type { ToolWorkEvidence } from "@/lib/workspaceRunEvidence";
import { getToolCategory } from "@/lib/toolGroupSummary";
import { isShellTool, shellToolResult } from "@/lib/shellToolResult";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import {
  HTML_PREVIEW_TOOL_NAME,
  buildPreviewChromeStyle,
  htmlPreviewFromArgs,
  injectPreviewChrome,
  isFullPageHtml,
  PREVIEW_VIEWPORT_WIDTHS,
  type HtmlPreviewContent,
  type PreviewViewport,
} from "@/lib/htmlPreview";
import {
  GENERATE_IMAGE_TOOL_NAME,
  generatedImageFromToolResult,
} from "@/lib/generatedImages";
import { formatValue } from "@/lib/utils";
import {
  parseAskUserToolResult,
  type ParsedAskUserToolResult,
  type UserQuestion,
  type UserQuestionAnswer,
} from "@/lib/userInputRequest";
import type { AgentCard } from "@/types";

export const REQUEST_PLAN_REVIEW_TOOL_NAME = "request_plan_review";
export const PLAN_MODE_TOOL_NAME = REQUEST_PLAN_REVIEW_TOOL_NAME;
export const PLAN_REVIEW_APPROVED_PREFIX = "PLAN_REVIEW_APPROVED";
export const PLAN_REVIEW_REVISION_PREFIX = "PLAN_REVIEW_REVISION_REQUESTED";
const PLAN_REVIEW_REVISION_INSTRUCTION =
  "\n\nRevise the plan according to the feedback and call request_plan_review again.";
const LEGACY_PLAN_REVIEW_REVISION_INSTRUCTION =
  "\n\nRevise the plan according to the feedback and call plan_mode_respond again.";

export type TranscriptRole = "user" | "assistant" | "error" | "system";

export type TranscriptAttachment = {
  name: string;
  mime_type: string;
  size: number;
  kind: "text" | "image" | "file";
  content?: string;
  base64?: string;
  preview_url?: string;
};

export type TranscriptBranchOption = {
  checkpoint_id: string;
  message: string;
};

export type TranscriptBranch = {
  current: number;
  total: number;
  options: TranscriptBranchOption[];
};

export type ForkMessagePayload = {
  itemId?: number;
  messageIndex: number;
  sourceCheckpointId: string;
};

export type TranscriptMessage = {
  type: "message";
  messageId?: string;
  role: TranscriptRole;
  text: string;
  modelName?: string;
  generatedImagePending?: boolean;
  generatedImageToolCallId?: string | null;
  messageIndex?: number;
  sourceCheckpointId?: string;
  parentCheckpointId?: string;
  controlReply?: boolean;
  branch?: TranscriptBranch;
  attachments?: TranscriptAttachment[];
};

export type TranscriptMessageActions = Pick<TranscriptMessage, "messageIndex" | "sourceCheckpointId" | "parentCheckpointId" | "branch">;

export type SubagentActivity = {
  task_id?: string;
  root_thread_id?: string;
  run_id?: string;
  version?: number;
  execution_mode?: "async";
  read_only?: boolean;
  delegation_id: string;
  agent_name: string;
  parent_thread_id: string;
  thread_id: string;
  tool_call_id: string;
  checkpoint_id?: string;
  status: string;
  error?: string;
  items?: TranscriptItem[];
};

export type TranscriptTool = {
  type: "tool";
  tool_call_id?: string | null;
  name?: string | null;
  args: unknown;
  dispatched?: boolean;
  result: unknown;
  resultReceived?: boolean;
  resultReference?: ToolOutputReference;
  subagent?: SubagentActivity;
  executionStatus?: "running" | "completed" | "failed";
  outputDelta?: unknown;
  workEvidence?: ToolWorkEvidence;
};

/** Model reasoning that preceded the next answer or tool call. */
export type TranscriptThinking = {
  type: "thinking";
  messageId?: string;
  text: string;
  /** Measured on the client while streaming; history rows may not have it. */
  durationMs?: number;
};

export type TranscriptPlanReviewStatus = "pending" | "approved" | "revision_requested";

export type TranscriptPlanReview = {
  type: "plan_review";
  tool_call_id?: string | null;
  interrupt_id?: string | null;
  plan: string;
  status: TranscriptPlanReviewStatus;
  targetAgent?: string;
  feedback?: string;
  result?: unknown;
};

export type TranscriptUserInputRequestStatus = "pending" | "answered" | "timed_out";

export type TranscriptUserInputRequest = {
  type: "user_input_request";
  tool_call_id?: string | null;
  interrupt_id?: string | null;
  title?: string;
  questions: UserQuestion[];
  submit_label?: string;
  status: TranscriptUserInputRequestStatus;
  answers?: UserQuestionAnswer[];
  summary?: string;
  result?: unknown;
};

export type TranscriptAsyncWakeup = {
  type: "async_wakeup";
  wakeup_id: string;
  agentNames: string[];
};

export type TranscriptItem =
  | TranscriptMessage
  | TranscriptThinking
  | TranscriptTool
  | TranscriptAsyncWakeup
  | { type: "model_retry"; text: string }
  | TranscriptPlanReview
  | TranscriptUserInputRequest;

type TranscriptToolTarget<T extends TranscriptItem> = Extract<T, { type: "tool" }>;
type TranscriptPlanReviewTarget<T extends TranscriptItem> = Extract<T, { type: "plan_review" }>;
type TranscriptUserInputRequestTarget<T extends TranscriptItem> =
  Extract<T, { type: "user_input_request" }>;

export function createTranscriptTool(options: {
  toolCallId?: string | null;
  name?: string | null;
  args?: unknown;
  dispatched?: boolean;
  result?: unknown;
  resultReference?: ToolOutputReference;
}): TranscriptTool {
  return {
    type: "tool",
    tool_call_id: options.toolCallId || null,
    name: options.name || "unknown",
    args: options.args ?? null,
    ...(options.dispatched ? { dispatched: true } : {}),
    result: options.result ?? null,
    resultReceived: "result" in options,
    ...(options.resultReference ? { resultReference: options.resultReference } : {}),
  };
}

export function createTranscriptPlanReview(options: {
  toolCallId?: string | null;
  interruptId?: string | null;
  plan?: string;
  status?: TranscriptPlanReviewStatus;
  targetAgent?: string;
  feedback?: string;
  result?: unknown;
}): TranscriptPlanReview {
  return {
    type: "plan_review",
    tool_call_id: options.toolCallId || null,
    interrupt_id: options.interruptId || null,
    plan: options.plan || "",
    status: options.status || "pending",
    targetAgent: options.targetAgent,
    feedback: options.feedback,
    result: options.result,
  };
}

export function createTranscriptUserInputRequest(options: {
  toolCallId?: string | null;
  interruptId?: string | null;
  title?: string;
  questions?: UserQuestion[];
  submitLabel?: string;
  status?: TranscriptUserInputRequestStatus;
  answers?: UserQuestionAnswer[];
  summary?: string;
  result?: unknown;
}): TranscriptUserInputRequest {
  return {
    type: "user_input_request",
    tool_call_id: options.toolCallId || null,
    interrupt_id: options.interruptId || null,
    title: options.title || "",
    questions: options.questions || [],
    submit_label: options.submitLabel || "",
    status: options.status || "pending",
    answers: options.answers,
    summary: options.summary,
    result: options.result,
  };
}

export function findTranscriptToolTarget<T extends TranscriptItem>(
  items: T[],
  toolCallId?: string | null,
  name?: string | null,
): TranscriptToolTarget<T> | undefined {
  const targetById = toolCallId
    ? items.find(
        (item): item is TranscriptToolTarget<T> =>
          item.type === "tool" && item.tool_call_id === toolCallId,
      )
    : undefined;
  if (targetById) {
    return targetById;
  }
  if (!name) {
    return undefined;
  }

  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index];
    if (item.type === "tool" && item.name === name && !hasToolCallResult(item)) {
      return item as TranscriptToolTarget<T>;
    }
  }
  return undefined;
}

export function findTranscriptPlanReviewTarget<T extends TranscriptItem>(
  items: T[],
  toolCallId?: string | null,
): TranscriptPlanReviewTarget<T> | undefined {
  if (!toolCallId) {
    return undefined;
  }
  return items.find(
    (item): item is TranscriptPlanReviewTarget<T> =>
      item.type === "plan_review" && item.tool_call_id === toolCallId,
  );
}

export function findTranscriptUserInputRequestTarget<T extends TranscriptItem>(
  items: T[],
  toolCallId?: string | null,
): TranscriptUserInputRequestTarget<T> | undefined {
  if (!toolCallId) {
    return undefined;
  }
  return items.find(
    (item): item is TranscriptUserInputRequestTarget<T> =>
      item.type === "user_input_request" && item.tool_call_id === toolCallId,
  );
}

export function parsePlanReviewToolResult(
  result: unknown,
): Partial<TranscriptPlanReview> {
  const text = typeof result === "string" ? result : "";
  if (text.startsWith(PLAN_REVIEW_APPROVED_PREFIX)) {
    const targetMatch = text.match(/^Target agent:\s*(.+)$/m);
    return {
      status: "approved",
      targetAgent: targetMatch?.[1]?.trim() || undefined,
      result,
    };
  }
  if (text.startsWith(PLAN_REVIEW_REVISION_PREFIX)) {
    const feedbackPrefix = `${PLAN_REVIEW_REVISION_PREFIX}\nUser feedback:\n`;
    let feedback = "";
    if (text.startsWith(feedbackPrefix)) {
      feedback = text.slice(feedbackPrefix.length);
      if (feedback.endsWith(PLAN_REVIEW_REVISION_INSTRUCTION)) {
        feedback = feedback.slice(0, -PLAN_REVIEW_REVISION_INSTRUCTION.length);
      } else if (feedback.endsWith(LEGACY_PLAN_REVIEW_REVISION_INSTRUCTION)) {
        feedback = feedback.slice(0, -LEGACY_PLAN_REVIEW_REVISION_INSTRUCTION.length);
      }
    }
    return {
      status: "revision_requested",
      feedback: feedback.trim() || undefined,
      result,
    };
  }
  return { result };
}

export function parseUserInputRequestToolResult(
  result: unknown,
): Partial<TranscriptUserInputRequest> & ParsedAskUserToolResult & { status: "answered" | "timed_out" } {
  const parsed = parseAskUserToolResult(result);
  return {
    valid: parsed.valid,
    status: parsed.timedOut ? "timed_out" : "answered",
    answers: parsed.answers,
    summary: parsed.summary,
    result,
  };
}

function formatAttachmentSize(size: number): string {
  if (!Number.isFinite(size) || size <= 0) {
    return "0 B";
  }
  if (size < 1024) {
    return `${size} B`;
  }
  if (size < 1024 * 1024) {
    return `${(size / 1024).toFixed(1)} KB`;
  }
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function TranscriptMessageView(props: {
  role: TranscriptRole;
  text: string;
  modelName?: string;
  generatedImagePending?: boolean;
  attachments?: TranscriptAttachment[];
  messageIndex?: number;
  sourceCheckpointId?: string;
  parentCheckpointId?: string;
  branch?: TranscriptBranch;
  deferMermaid?: boolean;
  deferHighlight?: boolean;
  streaming?: boolean;
  itemId?: number;
  afterMessage?: JSX.Element;
  actionsDisabled?: boolean;
  /** Show answer actions only for completed turns. */
  showAssistantActions?: boolean;
  showRegenerateAction?: boolean;
  forking?: boolean;
  onForkMessage?: (payload: ForkMessagePayload) => void;
  onEdit?: (payload: {
    itemId?: number;
    messageIndex: number;
    sourceCheckpointId: string;
    text: string;
  }) => void;
  onRegenerateMessage?: (payload: {
    itemId?: number;
    messageIndex?: number;
    sourceCheckpointId?: string;
  }) => void;
  onBranchSelect?: (checkpointId: string) => void;
  onMessageClick?: (payload: { text: string; role: TranscriptRole; attachments?: TranscriptAttachment[] }) => void;
  threadId?: string | null;
}) {
  const [editing, setEditing] = createSignal(false);
  // Initialize the draft when editing starts instead of mirroring every delta.
  const [draft, setDraft] = createSignal("");

  const hasEditSource = () => props.messageIndex !== undefined && !!props.sourceCheckpointId && !!props.onEdit;
  const canEdit = () => props.role === "user" && hasEditSource() && !props.actionsDisabled;
  const branch = () => props.branch;
  const branchCurrentIndex = () => Math.max(0, (branch()?.current || 1) - 1);
  const branchOptions = () => branch()?.options || [];
  const canShowBranchSwitcher = () =>
    props.role === "user" && !!branch() && branchOptions().length > 1;
  const largeImageAttachments = () =>
    (props.attachments || []).filter(
      (attachment) =>
        props.role === "assistant" &&
        attachment.kind === "image" &&
        Boolean(attachment.preview_url),
    );
  const compactAttachments = () =>
    (props.attachments || []).filter(
      (attachment) =>
        !(
          props.role === "assistant" &&
          attachment.kind === "image" &&
          Boolean(attachment.preview_url)
        ),
    );
  const showGeneratedImagePlaceholder = () =>
    props.role === "assistant" && Boolean(props.generatedImagePending);
  const selectBranch = (delta: number) => {
    if (props.actionsDisabled) {
      return;
    }
    const nextIndex = branchCurrentIndex() + delta;
    const option = branchOptions()[nextIndex];
    if (!option) {
      return;
    }
    props.onBranchSelect?.(option.checkpoint_id);
  };
  const submitEdit = () => {
    const text = draft().trim();
    if (!text || !canEdit()) {
      return;
    }
    props.onEdit?.({
      itemId: props.itemId,
      messageIndex: props.messageIndex!,
      sourceCheckpointId: props.sourceCheckpointId!,
      text,
    });
    setEditing(false);
  };

  return (
    <div
      class={`message ${props.role}`}
      data-transcript-item-id={props.itemId}
      role={props.role === "error" ? "alert" : undefined}
    >
      <div class={`message-bubble${editing() ? " editing" : ""}`}>
        <Show when={props.role === "error"}>
          <CircleAlert size={15} class="message-error-icon" aria-hidden="true" />
        </Show>
        <Show
          when={!editing()}
          fallback={
            <div class="message-edit">
              <textarea
                class="message-edit-input"
                value={draft()}
                rows={Math.min(8, Math.max(2, draft().split("\n").length))}
                onInput={(event) => setDraft(event.currentTarget.value)}
                onKeyDown={(event) => {
                  if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                    event.preventDefault();
                    submitEdit();
                  }
                  if (event.key === "Escape") {
                    event.preventDefault();
                    setEditing(false);
                    setDraft(props.text);
                  }
                }}
              />
              <div class="message-edit-actions">
                <button
                  class="message-edit-btn message-edit-btn--secondary"
                  type="button"
                  onClick={() => {
                    setEditing(false);
                    setDraft(props.text);
                  }}
                  title="Cancel edit"
                  aria-label="Cancel edit"
                >
                  Cancel
                </button>
                <button
                  class="message-edit-btn message-edit-btn--primary"
                  type="button"
                  onClick={submitEdit}
                  disabled={!draft().trim()}
                  title="Save edit"
                  aria-label="Save edit"
                >
                  Send
                </button>
              </div>
            </div>
          }
        >
          <Show when={props.text}>
            <Show
              when={isChatStatusText(props.text)}
              fallback={
                <Show
                  when={props.role === "assistant"}
                  fallback={<div class="message-text">{props.text}</div>}
                >
                  <Markdown
                    text={props.text}
                    class="message-markdown"
                    deferMermaid={props.deferMermaid}
                    deferHighlight={props.deferHighlight}
                    streaming={props.streaming}
                    threadId={props.threadId}
                  />
                </Show>
              }
            >
              <StatusIndicator text={props.text} />
            </Show>
          </Show>
        </Show>
        <Show when={showGeneratedImagePlaceholder()}>
          <div
            class="message-generated-image-placeholder"
            role="status"
            aria-live="polite"
          >
            <div class="message-generated-image-placeholder-shimmer" />
            <div class="message-generated-image-placeholder-content">
              <ImageIcon size={22} />
              <span>Generating image...</span>
            </div>
          </div>
        </Show>
        <Show when={largeImageAttachments().length}>
          <div class="message-generated-images">
            <For each={largeImageAttachments()}>
              {(attachment) => (
                <a
                  class="message-generated-image"
                  href={attachment.preview_url}
                  target="_blank"
                  rel="noreferrer"
                  title={attachment.name}
                >
                  <img src={attachment.preview_url} alt={attachment.name} />
                </a>
              )}
            </For>
          </div>
        </Show>
        <Show when={compactAttachments().length}>
          <div
            class="message-attachments"
            onClick={() => {
              if (!editing()) {
                props.onMessageClick?.({ text: props.text, role: props.role, attachments: compactAttachments() });
              }
            }}
            style="cursor: pointer;"
          >
            <For each={compactAttachments()}>
              {(attachment) => (
                <div class="message-attachment">
                  <Show
                    when={attachment.kind === "image" && attachment.preview_url}
                    fallback={
                      <span class="message-attachment-icon">
                        <Show
                          when={attachment.kind === "image"}
                          fallback={<FileText size={14} />}
                        >
                          <ImageIcon size={14} />
                        </Show>
                      </span>
                    }
                  >
                    <img
                      class="message-attachment-thumb"
                      src={attachment.preview_url}
                      alt=""
                    />
                  </Show>
                  <span class="message-attachment-name">{attachment.name}</span>
                  <span class="message-attachment-meta">
                    {formatAttachmentSize(attachment.size)}
                  </span>
                </div>
              )}
            </For>
          </div>
        </Show>
        {props.afterMessage}
        <Show when={props.role === "user"}>
          <div class="message-actions" aria-label="Message actions" onClick={(e) => e.stopPropagation()}>
            <CopyButton
              value={props.text}
              class="message-action-btn"
              title="Copy message"
              ariaLabel="Copy message"
              copiedTitle="Copied"
              successMessage="Message copied."
              failureMessage="Copy failed"
              iconSize={15}
            />
            <Show when={hasEditSource()}>
              <button
                class="message-action-btn"
                type="button"
                onClick={() => {
                  setDraft(props.text);
                  setEditing(true);
                }}
                disabled={!canEdit()}
                title="Edit and regenerate"
                aria-label="Edit and regenerate"
              >
                <Pencil size={15} />
              </button>
            </Show>
            <Show when={canShowBranchSwitcher()}>
              <div class="message-branch-switcher" aria-label="Message branches">
                <button
                  class="message-action-btn"
                  type="button"
                  onClick={() => selectBranch(-1)}
                  disabled={props.actionsDisabled || branchCurrentIndex() <= 0}
                  title="Previous branch"
                  aria-label="Previous branch"
                >
                  <ChevronLeft size={15} />
                </button>
                <span class="message-branch-count">
                  {branch()?.current || 1}/{branch()?.total || 1}
                </span>
                <button
                  class="message-action-btn"
                  type="button"
                  onClick={() => selectBranch(1)}
                  disabled={
                    props.actionsDisabled ||
                    branchCurrentIndex() >= branchOptions().length - 1
                  }
                  title="Next branch"
                  aria-label="Next branch"
                >
                  <ChevronRight size={15} />
                </button>
              </div>
            </Show>
          </div>
        </Show>
        <Show when={props.role === "assistant" && props.text && !isChatStatusText(props.text)}>
          <Show when={props.showAssistantActions ?? true}>
            <div class="message-actions assistant-actions" aria-label="Message actions" onClick={(e) => e.stopPropagation()}>
              <CopyButton
                value={props.text}
                class="message-action-btn"
                title="Copy response"
                ariaLabel="Copy response"
                copiedTitle="Copied!"
                successMessage="Response copied."
                iconSize={15}
              />
              <Show when={props.modelName}>
                {(name) => (
                  <InfoTooltip
                    class="message-action-btn"
                    icon={Info}
                    iconSize={15}
                    label={`Response model: ${name()}`}
                    text={name()}
                  />
                )}
              </Show>
              <Show when={props.onForkMessage && props.sourceCheckpointId && props.messageIndex !== undefined}>
                <button
                  class="message-action-btn"
                  type="button"
                  disabled={props.actionsDisabled || props.forking || props.messageIndex === undefined || !props.sourceCheckpointId}
                  title={props.forking ? "Creating branch..." : "Branch conversation"}
                  aria-label="Branch conversation"
                  aria-busy={props.forking || undefined}
                  onClick={() => {
                    if (props.messageIndex === undefined || !props.sourceCheckpointId) return;
                    props.onForkMessage?.({
                      itemId: props.itemId,
                      messageIndex: props.messageIndex,
                      sourceCheckpointId: props.sourceCheckpointId,
                    });
                  }}
                >
                  <Show when={props.forking} fallback={<GitBranch size={15} />}>
                    <Loader2 size={15} class="spin" />
                  </Show>
                </button>
              </Show>
              <Show when={props.showRegenerateAction ?? true}>
                <button
                  class="message-action-btn"
                  type="button"
                  onClick={() => {
                    props.onRegenerateMessage?.({
                      itemId: props.itemId,
                      messageIndex: props.messageIndex,
                      sourceCheckpointId: props.sourceCheckpointId,
                    });
                  }}
                  disabled={props.actionsDisabled}
                  title="Regenerate response"
                  aria-label="Regenerate response"
                >
                  <RotateCcw size={15} />
                </button>
              </Show>
            </div>
          </Show>
        </Show>
      </div>
    </div>
  );
}

export function PlanReviewView(props: {
  plan: string;
  status: TranscriptPlanReviewStatus;
  toolCallId?: string | null;
  interruptId?: string | null;
  targetAgent?: string;
  feedback?: string;
  agents?: AgentCard[];
  activeAgentName?: string;
  itemId?: number;
  actionsDisabled?: boolean;
  onApprove?: (payload: {
    toolCallId?: string | null;
    interruptId?: string | null;
    plan: string;
    targetAgent: string;
  }) => void;
  onRevise?: (payload: {
    toolCallId?: string | null;
    interruptId?: string | null;
    plan: string;
    feedback: string;
  }) => void;
}) {
  const agents = () => props.agents || [];
  const activeAgent = () => agents().find((agent) => agent.name === props.activeAgentName);
  const approvalTargetAgents = () => {
    const sourceAgent = activeAgent();
    const sourceAgentName = sourceAgent?.name || props.activeAgentName || "";
    const allowedNames = new Set(sourceAgent?.plan_approval_targets || []);
    const candidates = agents().filter((agent) => (
      agent.name !== sourceAgentName && agent.valid && !agent.internal
    ));
    if (allowedNames.size === 0) {
      return candidates;
    }
    return candidates.filter((agent) => allowedNames.has(agent.name));
  };
  const defaultTargetAgent = () =>
    (props.targetAgent &&
    approvalTargetAgents().some((agent) => agent.name === props.targetAgent)
      ? props.targetAgent
      : approvalTargetAgents()[0]?.name || "");
  const [targetAgent, setTargetAgent] = createSignal(defaultTargetAgent());
  const [feedback, setFeedback] = createSignal("");

  createEffect(() => {
    const options = approvalTargetAgents();
    if (!targetAgent() || !options.some((agent) => agent.name === targetAgent())) {
      setTargetAgent(defaultTargetAgent());
    }
  });

  const pending = () => props.status === "pending";
  const canAct = () => pending() && !props.actionsDisabled;
  const { showToast } = useToast();
  const buildFileName = () => {
    const stamp = new Date()
      .toISOString()
      .replace(/[:.]/g, "-")
      .replace(/T/, "_")
      .replace(/Z$/, "");
    return `plan-${stamp}.md`;
  };
  const downloadPlan = () => {
    const text = (props.plan || "").trim();
    if (!text) {
      return;
    }
    try {
      const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = buildFileName();
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
      showToast("Plan downloaded.");
    } catch (_error) {
      showToast("Download failed", "error");
    }
  };
  const submitFeedback = () => {
    const nextFeedback = feedback().trim();
    if (!nextFeedback || !canAct()) {
      return;
    }
    props.onRevise?.({
      toolCallId: props.toolCallId,
      interruptId: props.interruptId,
      plan: props.plan,
      feedback: nextFeedback,
    });
  };
  const approve = () => {
    const nextAgent = targetAgent().trim();
    if (!nextAgent || !canAct()) {
      return;
    }
    props.onApprove?.({
      toolCallId: props.toolCallId,
      interruptId: props.interruptId,
      plan: props.plan,
      targetAgent: nextAgent,
    });
  };

  return (
    <section class="plan-review" data-transcript-item-id={props.itemId}>
      <div class="plan-review-header">
        <div>
          <div class="plan-review-title">Plan Review</div>
          <Show when={props.status !== "pending"}>
            <div class="plan-review-state">
              <Show
                when={props.status === "approved"}
                fallback={`Revision requested${props.feedback ? `: ${props.feedback}` : ""}`}
              >
                {`Approved${props.targetAgent ? ` for ${props.targetAgent}` : ""}`}
              </Show>
            </div>
          </Show>
        </div>
        <div class="plan-review-actions" aria-label="Plan actions">
          <CopyButton
            value={() => props.plan}
            class="message-action-btn plan-review-action-btn"
            title="Copy plan"
            ariaLabel="Copy plan"
            copiedTitle="Copied"
            successMessage="Plan copied."
            failureMessage="Copy failed"
            iconSize={15}
            disabled={!props.plan.trim()}
          />
          <button
            class="message-action-btn plan-review-action-btn"
            type="button"
            onClick={downloadPlan}
            disabled={!props.plan.trim()}
            title="Download plan"
            aria-label="Download plan"
          >
            <Download size={15} />
          </button>
        </div>
      </div>
      <Markdown text={props.plan} class="message-markdown plan-review-markdown" />
      <Show when={pending()}>
        <div class="plan-review-controls">
          <div class="plan-review-approve-row">
            <AgentPicker
              class="plan-review-agent-picker"
              value={targetAgent()}
              agents={approvalTargetAgents()}
              disabled={!canAct() || approvalTargetAgents().length === 0}
              onChange={setTargetAgent}
              ariaLabel="Target agent"
            />
            <button
              class="btn plan-review-approve-btn"
              data-variant="primary"
              type="button"
              onClick={approve}
              disabled={!canAct() || !targetAgent().trim()}
              title="Approve"
              aria-label="Approve plan"
            >
              <Check size={15} />
              <span>Approve</span>
            </button>
          </div>
          <div class="plan-review-feedback-row">
            <textarea
              class="plan-review-feedback-input"
              rows={2}
              value={feedback()}
              disabled={!canAct()}
              placeholder="Add feedback"
              onInput={(event) => setFeedback(event.currentTarget.value)}
              onKeyDown={(event) => {
                if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                  event.preventDefault();
                  submitFeedback();
                }
              }}
            />
            <button
              class="btn plan-review-feedback-btn"
              type="button"
              onClick={submitFeedback}
              disabled={!canAct() || !feedback().trim()}
              title="Send feedback"
              aria-label="Send plan feedback"
            >
              <Pencil size={15} />
              <span>Send input</span>
            </button>
          </div>
        </div>
      </Show>
    </section>
  );
}

const FILE_SEARCH_TOOLS = new Set(["grep", "glob", "search_code"]);
const TOOL_CALL_ICONS = new Map<string, LucideIcon>([
  ["tool search", Search],
  ["reads", FileText],
  ["edits", FilePenLine],
  ["commands", Terminal],
  ["web", Globe],
  ["browser", PanelTop],
  ["acp search", Search],
  ["acp read", FileText],
  ["acp edit", FilePenLine],
  ["acp delete", FilePenLine],
  ["acp move", FilePenLine],
  ["acp execute", Terminal],
  ["acp fetch", Globe],
]);

function ToolCallArguments(props: { args: unknown }) {
  const text = createMemo(() => formatValue(props.args));
  const previewText = createMemo(() => text().replace(/\r\n?|\n/g, " "));
  const [expandable, setExpandable] = createSignal(false);
  const [open, setOpen] = createSignal(false);
  let details!: HTMLDetailsElement;
  let preview!: HTMLElement;

  const measure = () => {
    const hasLineBreaks = text() !== previewText();
    if (!preview?.clientWidth) return;
    const wraps = details.open
      && preview.scrollHeight > Math.ceil(parseFloat(getComputedStyle(preview).lineHeight));
    const overflows = hasLineBreaks || wraps || preview.scrollWidth > preview.clientWidth;
    setExpandable(overflows);
    if (!overflows) details.open = false;
  };

  createEffect(() => {
    text();
    // Let the argument update and any concurrent resize settle before measuring.
    const frame = window.requestAnimationFrame(measure);
    onCleanup(() => window.cancelAnimationFrame(frame));
  });
  onMount(() => {
    const observer = new ResizeObserver(measure);
    observer.observe(preview);
    onCleanup(() => observer.disconnect());
  });

  return (
    <details
      class="tool-call-arguments"
      classList={{ "is-expandable": expandable() }}
      ref={details}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary
        title="Parameters"
        tabIndex={expandable() ? 0 : -1}
        aria-disabled={!expandable()}
        onClick={(event) => {
          if (!expandable()) event.preventDefault();
        }}
      >
        <code class="tool-call-arguments-preview" ref={preview}>{open() ? text() : previewText()}</code>
        <ChevronRight size={13} class="activity-summary-chevron" aria-hidden="true" />
      </summary>
    </details>
  );
}

function ToolCallOutput(props: { text: string; highlightDiff: boolean; path?: string }) {
  const diff = createMemo(() => (props.highlightDiff ? parseToolDiff(props.text) : null));

  return (
    <Show when={diff()} fallback={<pre>{props.text}</pre>} keyed>
      {(parsed) => <ToolCallDiff diff={parsed} path={props.path} />}
    </Show>
  );
}

export function ToolCallDetail(props: {
  name?: string | null;
  args: unknown;
  dispatched?: boolean;
  result: unknown;
  resultReceived?: boolean;
  resultReference?: ToolOutputReference;
  defaultOpen?: boolean;
  itemId?: number;
  threadId?: string | null;
}) {
  const summary = createMemo(() => toolCallSummary(props.name, props.args));
  const category = createMemo(() => getToolCategory(props.name).key);
  const diffPath = createMemo(() => toolDiffPath(props.args));
  const icon = () => FILE_SEARCH_TOOLS.has(props.name?.trim().toLowerCase() ?? "")
    ? Search : TOOL_CALL_ICONS.get(category()) ?? Wrench;
  const dispatchDescription = () => props.dispatched ? "Called through execute_tool" : undefined;
  const [visited, setVisited] = createSignal(props.defaultOpen ?? false);
  const outputUrl = createMemo(() => visited() && props.threadId && props.resultReference
    ? toolOutputUrl(props.threadId, props.resultReference) : undefined);
  const [loadedOutput, setLoadedOutput] = createSignal<string>();
  const [outputError, setOutputError] = createSignal(false);
  const [outputRetry, setOutputRetry] = createSignal(0);
  createEffect(() => {
    const url = outputUrl();
    if (!url) return;
    outputRetry();
    const controller = new AbortController();
    onCleanup(() => controller.abort());
    setLoadedOutput(undefined);
    setOutputError(false);
    void apiFetch<{ content: string }>(url, { signal: controller.signal }).then(({ content }) => {
      if (!controller.signal.aborted) setLoadedOutput(content);
    }).catch(() => {
      if (!controller.signal.aborted) setOutputError(true);
    });
  });
  const outputPending = () => outputUrl() && loadedOutput() === undefined;
  const result = () => outputUrl() ? loadedOutput() ?? props.result : props.result;
  const resultText = () => {
    if (hasToolCallResult(props)) return formatValue(toolResultDisplay(props.name, result()));
    return props.name === "skill"
      ? "Preparing skill resources and runtimes in the workspace..."
      : "Waiting for tool result...";
  };
  const shell = createMemo(() => isShellTool(props.name));
  const shellResult = createMemo(() => visited() && shell() ? shellToolResult(result(), props.name) : null);
  const generatedImage = () =>
    props.name === GENERATE_IMAGE_TOOL_NAME
      ? generatedImageFromToolResult(props.result, props.threadId)
      : null;

  // HTML previews replace the raw args/result view entirely: the agent
  // already sent the document, so showing it rendered is more useful than
  // JSON noise. The fallback keeps normal tool call rendering when the args
  // do not contain a usable HTML payload.
  const htmlPreview = () =>
    props.name === HTML_PREVIEW_TOOL_NAME ? htmlPreviewFromArgs(props.args) : null;

  // When the user expands a tool call to inspect its details, notify the
  // transcript scroll controller so it stops following the stream. Without
  // this, the next streamed chunk would scroll back to the turn anchor and
  // yank the expanded tool out of view.
  const handleToggle = (event: Event) => {
    const details = event.currentTarget as HTMLDetailsElement;
    // Only react when expanding; collapsing must not interrupt following.
    if (!details.open) {
      return;
    }
    setVisited(true);
    details.dispatchEvent(
      new CustomEvent(CUSTOM_DOM_EVENTS.TRANSCRIPT_TOOL_TOGGLE, { bubbles: true }),
    );
  };

  return (
    <Show
      when={htmlPreview()}
      fallback={
        <details
          class="tool-call"
          classList={{ "is-dispatched": props.dispatched }}
          open={props.defaultOpen ?? false}
          data-transcript-item-id={props.itemId}
          onToggle={handleToggle}
        >
          <summary
            class="activity-summary"
            title={dispatchDescription() ? `${summary()} · ${dispatchDescription()}` : summary()}
            aria-description={dispatchDescription()}
          >
            <Dynamic component={icon()} size={16} class="activity-summary-icon" aria-hidden="true" />
            <span class="activity-summary-label tool-call-summary">{summary()}</span>
            <Dynamic
              component={props.dispatched ? ChevronsRight : ChevronRight}
              size={13}
              class="activity-summary-chevron"
              aria-hidden="true"
            />
          </summary>
          <Show when={visited()}>
            <div class="activity-body">
              <div class="tool-call-body">
                <ToolCallArguments args={props.args} />
                <Show when={generatedImage()}>
                  {(image) => (
                    <a
                      class="tool-generated-image"
                      href={image().url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <img src={image().url} alt={image().filename} />
                    </a>
                  )}
                </Show>
                <Show when={props.name === "browser_screenshot" && browserImageUrl(props.result)}>
                  {(url) => <a class="tool-generated-image" href={url()} target="_blank" rel="noreferrer">
                    <img src={url()} alt="Browser screenshot" />
                  </a>}
                </Show>
                <Show when={shellResult()} fallback={
                  <ToolCallOutput
                    text={resultText()}
                    highlightDiff={!outputPending() && (category() === "edits" || category() === "acp edit")}
                    path={diffPath()}
                  />
                }>
                  {(result) => <>
                    <pre>{result().output}</pre>
                    <div class="tool-shell-outcome" classList={{ "is-error": result().failed, "is-running": result().running }} role="status">
                      {result().outcome}
                    </div>
                  </>}
                </Show>
                <Show when={outputPending()}>
                  <Show when={outputError()} fallback={<div class="muted" role="status">Loading full output…</div>}>
                    <div role="status">
                      Full output could not be loaded. <button type="button" class="btn" onClick={() => setOutputRetry(value => value + 1)}>Retry</button>
                    </div>
                  </Show>
                </Show>
              </div>
            </div>
          </Show>
        </details>
      }
    >
      {(preview) => <HtmlPreviewBlock preview={preview()} itemId={props.itemId} result={props.result} />}
    </Show>
  );
}

function HtmlPreviewBlock(props: {
  preview: HtmlPreviewContent;
  itemId?: number;
  result?: unknown;
}) {
  const [mode, setMode] = createSignal<"preview" | "source">("preview");
  const [expanded, setExpanded] = createSignal(false);
  const [isFullWidth, setIsFullWidth] = createSignal(false);
  const title = () => props.preview.title || "HTML Preview";

  // Use shared dark mode signal to avoid creating a MutationObserver per preview.
  const darkMode = getSharedDarkMode();
  const previewSrc = createMemo(() => {
    darkMode();
    return injectPreviewChrome(props.preview.html, buildPreviewChromeStyle());
  });

  const isPage = createMemo(() => isFullPageHtml(props.preview.html, props.preview.mode));

  const defaultViewportFor = (page: boolean): PreviewViewport =>
    page ? "desktop" : "responsive";
  const defaultHeightFor = (page: boolean): number => (page ? 520 : 360);

  const [viewport, setViewport] = createSignal<PreviewViewport>(
    defaultViewportFor(isPage()),
  );
  const [scaleToFit, setScaleToFit] = createSignal(true);
  const [zoom, setZoom] = createSignal(1.0);

  const [height, setHeight] = createSignal(defaultHeightFor(isPage()));
  const [autoHeight, setAutoHeight] = createSignal(!isPage());
  const [contentHeight, setContentHeight] = createSignal<number | null>(null);
  const { showToast } = useToast();

  // Reset per-preview state when Solid reuses this component instance for a
  // different tool call (new html/mode). Without this a card rendered after
  // a full page would keep the desktop viewport and tall frame.
  const [previewKey, setPreviewKey] = createSignal(
    `${props.preview.html.length}:${props.preview.mode ?? "auto"}`,
  );
  createEffect(() => {
    const key = `${props.preview.html.length}:${props.preview.mode ?? "auto"}:${props.preview.html.slice(0, 128)}`;
    if (key !== previewKey()) {
      setPreviewKey(key);
      const page = isFullPageHtml(props.preview.html, props.preview.mode);
      setViewport(defaultViewportFor(page));
      setHeight(defaultHeightFor(page));
      setAutoHeight(!page);
      setContentHeight(null);
      setZoom(1.0);
      setScaleToFit(true);
    }
  });

  let inlineStageRef: HTMLDivElement | undefined;
  let inlineFrameRef: HTMLIFrameElement | undefined;
  let dialogStageRef: HTMLDivElement | undefined;
  let dialogFrameRef: HTMLIFrameElement | undefined;

  const [inlineStageWidth, setInlineStageWidth] = createSignal(960);
  const [dialogStageWidth, setDialogStageWidth] = createSignal(1200);
  const [dialogStageHeight, setDialogStageHeight] = createSignal(750);

  let inlineStageObserver: ResizeObserver | undefined;
  let dialogStageObserver: ResizeObserver | undefined;

  const attachInlineStage = (el: HTMLDivElement | undefined) => {
    inlineStageRef = el;
    inlineStageObserver?.disconnect();
    inlineStageObserver = undefined;
    if (el) {
      inlineStageObserver = new ResizeObserver((entries) => {
        for (const entry of entries) {
          if (entry.contentRect.width > 0) {
            setInlineStageWidth(entry.contentRect.width);
          }
        }
      });
      inlineStageObserver.observe(el);
    }
  };

  const attachDialogStage = (el: HTMLDivElement | undefined) => {
    dialogStageRef = el;
    dialogStageObserver?.disconnect();
    dialogStageObserver = undefined;
    if (el) {
      const update = (rect: DOMRectReadOnly) => {
        if (rect.width > 0) {
          setDialogStageWidth(rect.width);
        }
        if (rect.height > 0) {
          setDialogStageHeight(rect.height);
        }
      };
      dialogStageObserver = new ResizeObserver((entries) => {
        for (const entry of entries) {
          update(entry.contentRect);
        }
      });
      dialogStageObserver.observe(el);
      update(el.getBoundingClientRect());
    }
  };

  onCleanup(() => {
    inlineStageObserver?.disconnect();
    dialogStageObserver?.disconnect();
  });

  const clampFrameHeight = (value: number): number =>
    Math.max(180, Math.min(850, Math.ceil(value) + 16));

  const handleWindowMessage = (event: MessageEvent) => {
    if (
      event.data &&
      typeof event.data === "object" &&
      event.data.type === "k41-preview-height" &&
      Number.isFinite(event.data.height)
    ) {
      const measured = event.data.height as number;
      if (measured <= 0 || measured > 10000) {
        return;
      }
      const isFromInline = inlineFrameRef && event.source === inlineFrameRef.contentWindow;
      const isFromDialog = dialogFrameRef && event.source === dialogFrameRef.contentWindow;
      if (isFromInline || isFromDialog) {
        const prev = contentHeight();
        if (prev !== null && Math.abs(measured - prev) <= 1) {
          return;
        }
        setContentHeight(measured);
        if (autoHeight() && isFromInline) {
          const clamped = clampFrameHeight(measured);
          if (Math.abs(clamped - height()) > 1) {
            setHeight(clamped);
          }
        }
      }
    }
  };

  onMount(() => {
    window.addEventListener("message", handleWindowMessage);
    onCleanup(() => window.removeEventListener("message", handleWindowMessage));
  });

  const isSuccessResult = () =>
    typeof props.result === "string" && props.result.startsWith("HTML preview ready");
  const hasErrorResult = () =>
    props.result !== null && props.result !== undefined && !isSuccessResult();

  const handleEscKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Escape") {
      setExpanded(false);
    }
  };
  createEffect(() => {
    if (expanded()) {
      window.addEventListener("keydown", handleEscKeyDown);
    } else {
      window.removeEventListener("keydown", handleEscKeyDown);
    }
  });
  onCleanup(() => window.removeEventListener("keydown", handleEscKeyDown));

  // NOTE: the inline iframe is sandboxed (no allow-same-origin), but the
  // new-tab blob URL runs with full blob-origin privileges (scripts, fetch,
  // storage). This is intentional for faithful full-page viewing, but the
  // HTML may come from untrusted agent output, so treat the new tab as
  // untrusted web content.
  const handleOpenNewTab = () => {
    try {
      const blob = new Blob([previewSrc()], { type: "text/html;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const opened = window.open(url, "_blank", "noopener,noreferrer");
      if (!opened) {
        URL.revokeObjectURL(url);
        showToast("Popup blocked. Allow popups to open the preview.", "error");
        return;
      }
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch {
      showToast("Could not open preview in new tab", "error");
    }
  };

  const handleResizeStart = (event: PointerEvent) => {
    event.preventDefault();
    const startY = event.clientY;
    const startHeight = height();
    const cleanup = () => {
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", onPointerUp);
    };
    const onPointerMove = (e: PointerEvent) => {
      const deltaY = e.clientY - startY;
      const nextHeight = Math.max(180, Math.min(1600, startHeight + deltaY));
      setHeight(nextHeight);
      setAutoHeight(false);
    };
    const onPointerUp = () => {
      cleanup();
    };
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    window.addEventListener("pointercancel", onPointerUp);
  };

  const handleResetHeight = () => {
    setAutoHeight(true);
    const ch = contentHeight();
    if (Number.isFinite(ch) && (ch as number) > 0) {
      setHeight(clampFrameHeight(ch as number));
    } else {
      setHeight(defaultHeightFor(isPage()));
    }
  };

  const handleZoomIn = () => {
    setZoom((z) => +(Math.min(2.5, z + 0.15)).toFixed(2));
  };

  const handleZoomOut = () => {
    setZoom((z) => +(Math.max(0.3, z - 0.15)).toFixed(2));
  };

  const handleZoomReset = () => {
    setZoom(1.0);
    setScaleToFit(true);
  };

  const targetWidth = createMemo(() => PREVIEW_VIEWPORT_WIDTHS[viewport()]);

  const effectiveScale = (availableWidth: number) => {
    const tw = targetWidth();
    const z = zoom();
    if (tw === null) {
      return z;
    }
    const cw = availableWidth > 0 ? availableWidth : 960;
    if (scaleToFit()) {
      const fit = cw < tw ? cw / tw : 1;
      return +(fit * z).toFixed(3);
    }
    return z;
  };

  const renderStage = (isDialog: boolean) => {
    const availableWidth = isDialog ? dialogStageWidth() : inlineStageWidth();
    const tw = targetWidth();
    const s = effectiveScale(availableWidth);
    const frameHeight = isDialog ? dialogStageHeight() : height();
    const safeScale = Number.isFinite(s) && s > 0 ? s : 1;

    return (
      <div
        ref={(el) => {
          if (isDialog) {
            attachDialogStage(el);
          } else {
            attachInlineStage(el);
          }
        }}
        class="tool-html-preview-stage"
        style={{
          height: isDialog ? "100%" : `${height()}px`,
        }}
      >
        <Show
          when={tw !== null}
          fallback={
            <iframe
              ref={(el) => (isDialog ? (dialogFrameRef = el) : (inlineFrameRef = el))}
              class="tool-html-preview-frame"
              style={{
                width: "100%",
                height: "100%",
                border: "0",
                zoom: `${zoom()}`,
              }}
              sandbox="allow-scripts allow-forms"
              srcdoc={previewSrc()}
              title={title()}
            />
          }
        >
          <div
            class="tool-html-preview-viewport-wrapper"
            style={{
              width: scaleToFit()
                ? `${Math.round(tw! * safeScale)}px`
                : `${tw!}px`,
              height: isDialog ? "100%" : `${height()}px`,
              position: "relative",
              overflow: scaleToFit() ? "hidden" : "auto",
              "flex-shrink": "0",
              margin: "0 auto",
              "max-width": "100%",
            }}
          >
            <iframe
              ref={(el) => (isDialog ? (dialogFrameRef = el) : (inlineFrameRef = el))}
              class="tool-html-preview-frame"
              style={{
                position: scaleToFit() ? "absolute" : "static",
                top: "0",
                left: "0",
                width: `${tw!}px`,
                height: scaleToFit()
                  ? `${Math.round(frameHeight / safeScale)}px`
                  : `${Math.round(frameHeight)}px`,
                transform: scaleToFit() ? `scale(${safeScale})` : undefined,
                "transform-origin": "top left",
                border: "0",
              }}
              sandbox="allow-scripts allow-forms"
              srcdoc={previewSrc()}
              title={title()}
            />
          </div>
        </Show>
      </div>
    );
  };

  return (
    <>
      <section
        class="tool-html-preview"
        classList={{
          "is-page": isPage(),
          "is-fullwidth": isFullWidth(),
        }}
        data-transcript-item-id={props.itemId}
      >
        <div class="tool-html-preview-header">
          <div class="tool-html-preview-title-wrap">
            <span class="mono tool-html-preview-title">{title()}</span>
            <Show when={isPage()}>
              <span class="tool-html-preview-tag" title="Full web page layout detected">
                Full Page
              </span>
            </Show>
          </div>
          <div class="tool-html-preview-actions">
            <HtmlPreviewToolbar
              mode={mode}
              onToggleMode={() => setMode(mode() === "preview" ? "source" : "preview")}
              html={props.preview.html}
              viewport={viewport}
              onSelectViewport={setViewport}
              zoom={zoom}
              onZoomIn={handleZoomIn}
              onZoomOut={handleZoomOut}
              onZoomReset={handleZoomReset}
              scaleToFit={scaleToFit}
              onToggleScaleToFit={() => setScaleToFit(!scaleToFit())}
              onOpenNewTab={handleOpenNewTab}
              isFullWidth={isFullWidth}
              onToggleFullWidth={() => setIsFullWidth(!isFullWidth())}
              onExpandDialog={() => setExpanded(true)}
              autoHeight={autoHeight}
              onResetHeight={handleResetHeight}
            />
          </div>
        </div>
        <Show when={isPage() && mode() === "preview"}>
          <div class="tool-html-preview-hint">
            <span>Full-page content scaled for desktop preview. Switch device, zoom, or open in new tab.</span>
          </div>
        </Show>
        <Show
          when={mode() === "preview"}
          fallback={<pre class="tool-html-preview-source">{props.preview.html}</pre>}
        >
          {renderStage(false)}
          <div
            class="tool-html-preview-resizer"
            onPointerDown={handleResizeStart}
            onDblClick={handleResetHeight}
            title="Drag to resize height (Double-click to auto-fit)"
            aria-label="Resize preview height"
          >
            <GripHorizontal size={14} />
          </div>
        </Show>
        <Show when={hasErrorResult()}>
          <pre class="tool-html-preview-error">{formatValue(props.result)}</pre>
        </Show>
      </section>
      <Dialog
        open={expanded()}
        onClose={() => setExpanded(false)}
        size="full"
        class="tool-html-preview-dialog"
        headerClass="tool-html-preview-dialog-header"
        bodyClass="tool-html-preview-dialog-body"
        showCloseButton={false}
        ariaLabel={isPage() ? `${title()} (full page)` : title()}
        title={
          <div class="tool-html-preview-title-wrap" style={{ "justify-content": "space-between", "width": "100%", "display": "flex", "align-items": "center" }}>
            <div style={{ display: "flex", "align-items": "center", gap: "6px" }}>
              <span class="mono tool-html-preview-title">{title()}</span>
              <Show when={isPage()}>
                <span class="tool-html-preview-tag">Full Page</span>
              </Show>
            </div>
            <div class="tool-html-preview-actions">
              <HtmlPreviewToolbar
                mode={mode}
                onToggleMode={() => setMode(mode() === "preview" ? "source" : "preview")}
                html={props.preview.html}
                viewport={viewport}
                onSelectViewport={setViewport}
                zoom={zoom}
                onZoomIn={handleZoomIn}
                onZoomOut={handleZoomOut}
                onZoomReset={handleZoomReset}
                scaleToFit={scaleToFit}
                onToggleScaleToFit={() => setScaleToFit(!scaleToFit())}
                onOpenNewTab={handleOpenNewTab}
                isDialog={true}
              />
              <button
                class="btn"
                data-size="sm"
                data-icon-only="true"
                type="button"
                onClick={() => setExpanded(false)}
                title="Close"
                aria-label="Close preview popup"
              >
                <X size={15} />
              </button>
            </div>
          </div>
        }
      >
        <Show
          when={mode() === "preview"}
          fallback={<pre class="tool-html-preview-source">{props.preview.html}</pre>}
        >
          {renderStage(true)}
        </Show>
        <Show when={hasErrorResult()}>
          <pre class="tool-html-preview-error">{formatValue(props.result)}</pre>
        </Show>
      </Dialog>
    </>
  );
}

function HtmlPreviewToolbar(props: {
  mode: Accessor<"preview" | "source">;
  onToggleMode: () => void;
  html: string;
  viewport: Accessor<PreviewViewport>;
  onSelectViewport: (vp: PreviewViewport) => void;
  zoom: Accessor<number>;
  onZoomIn: () => void;
  onZoomOut: () => void;
  onZoomReset: () => void;
  scaleToFit?: Accessor<boolean>;
  onToggleScaleToFit?: () => void;
  onOpenNewTab: () => void;
  isDialog?: boolean;
  isFullWidth?: Accessor<boolean>;
  onToggleFullWidth?: () => void;
  onExpandDialog?: () => void;
  autoHeight?: Accessor<boolean>;
  onResetHeight?: () => void;
}) {
  const isPreview = () => props.mode() === "preview";

  return (
    <>
      <Show when={isPreview()}>
        <div class="tool-html-preview-btn-group" title="Preview Viewport Mode">
          <button
            class="message-action-btn"
            classList={{ "is-active": props.viewport() === "responsive" }}
            type="button"
            onClick={() => props.onSelectViewport("responsive")}
            title="Responsive (Fluid 100%)"
            aria-label="Responsive viewport"
          >
            Auto
          </button>
          <button
            class="message-action-btn"
            classList={{ "is-active": props.viewport() === "desktop" }}
            type="button"
            onClick={() => props.onSelectViewport("desktop")}
            title="Desktop (1280px, scale-to-fit)"
            aria-label="Desktop viewport"
          >
            <Monitor size={13} />
          </button>
          <button
            class="message-action-btn"
            classList={{ "is-active": props.viewport() === "tablet" }}
            type="button"
            onClick={() => props.onSelectViewport("tablet")}
            title="Tablet (768px)"
            aria-label="Tablet viewport"
          >
            <Tablet size={13} />
          </button>
          <button
            class="message-action-btn"
            classList={{ "is-active": props.viewport() === "mobile" }}
            type="button"
            onClick={() => props.onSelectViewport("mobile")}
            title="Mobile (375px)"
            aria-label="Mobile viewport"
          >
            <Smartphone size={13} />
          </button>
        </div>

        <div class="tool-html-preview-btn-group" title="Zoom Controls">
          <button
            class="message-action-btn"
            type="button"
            onClick={props.onZoomOut}
            title="Zoom out (-15%)"
            aria-label="Zoom out"
          >
            <ZoomOut size={13} />
          </button>
          <button
            class="tool-html-preview-zoom-btn"
            type="button"
            onClick={props.onZoomReset}
            title="Click to reset zoom (100%)"
            aria-label="Reset zoom"
          >
            {Math.round(props.zoom() * 100)}%
          </button>
          <button
            class="message-action-btn"
            type="button"
            onClick={props.onZoomIn}
            title="Zoom in (+15%)"
            aria-label="Zoom in"
          >
            <ZoomIn size={13} />
          </button>
        </div>

        <Show when={props.onToggleScaleToFit && props.viewport() !== "responsive"}>
          <button
            class="message-action-btn"
            classList={{ "is-active": props.scaleToFit?.() }}
            type="button"
            onClick={props.onToggleScaleToFit}
            title={
              props.scaleToFit?.()
                ? "Scale to fit enabled (click for 1:1 with scroll)"
                : "Scale to fit disabled (click to fit width)"
            }
            aria-label="Toggle scale to fit"
            aria-pressed={props.scaleToFit?.()}
          >
            <Shrink size={13} />
          </button>
        </Show>

        <Show when={!props.isDialog && props.onResetHeight}>
          <button
            class="message-action-btn"
            classList={{ "is-active": props.autoHeight?.() }}
            type="button"
            onClick={props.onResetHeight}
            title={
              props.autoHeight?.()
                ? "Auto-height enabled (click to re-fit)"
                : "Fit content height"
            }
            aria-label="Fit content height"
          >
            <RotateCcw size={13} />
          </button>
        </Show>

        <Show when={!props.isDialog && props.onToggleFullWidth}>
          <button
            class="message-action-btn"
            classList={{ "is-active": props.isFullWidth?.() }}
            type="button"
            onClick={props.onToggleFullWidth}
            title={props.isFullWidth?.() ? "Reset chat width" : "Expand to full width"}
            aria-label="Toggle full width preview"
          >
            <Show when={props.isFullWidth?.()} fallback={<Expand size={13} />}>
              <Shrink size={13} />
            </Show>
          </button>
        </Show>
      </Show>

      <button
        class="message-action-btn"
        type="button"
        onClick={props.onOpenNewTab}
        title="Open in new browser tab"
        aria-label="Open in new browser tab"
      >
        <ExternalLink size={13} />
      </button>

      <Show when={!props.isDialog && props.onExpandDialog}>
        <button
          class="message-action-btn"
          type="button"
          onClick={props.onExpandDialog}
          title="Open in popup dialog"
          aria-label="Open preview in large popup"
        >
          <Maximize2 size={13} />
        </button>
      </Show>

      <button
        class="message-action-btn"
        type="button"
        onClick={props.onToggleMode}
        title={isPreview() ? "Show HTML source" : "Show rendered preview"}
        aria-label={isPreview() ? "Show HTML source" : "Show rendered preview"}
      >
        <Show when={isPreview()} fallback={<Eye size={13} />}>
          <Code size={13} />
        </Show>
      </button>

      <CopyButton
        value={props.html}
        class="message-action-btn"
        title="Copy HTML"
        ariaLabel="Copy HTML"
        copiedTitle="Copied"
        successMessage="HTML copied."
        failureMessage="Copy failed"
        iconSize={13}
      />
    </>
  );
}

export interface TranscriptItemViewProps {
  item: TranscriptItem;
  messageActions?: TranscriptMessageActions;
  deferMermaid?: boolean;
  deferHighlight?: boolean;
  /** True while this row is the one receiving streamed deltas. */
  streaming?: boolean;
  itemId?: number;
  afterMessage?: JSX.Element;
  agents?: AgentCard[];
  activeAgentName?: string;
  actionsDisabled?: boolean;
  /** Show answer actions only for completed turns. */
  showAssistantActions?: boolean;
  showRegenerateAction?: boolean;
  forking?: boolean;
  onForkMessage?: (payload: ForkMessagePayload) => void;
  onEditMessage?: (payload: {
    itemId?: number;
    messageIndex: number;
    sourceCheckpointId: string;
    text: string;
  }) => void;
  onRegenerateMessage?: (payload: {
    itemId?: number;
    messageIndex?: number;
    sourceCheckpointId?: string;
  }) => void;
  onBranchSelect?: (checkpointId: string) => void;
  onApprovePlanReview?: (payload: {
    toolCallId?: string | null;
    interruptId?: string | null;
    plan: string;
    targetAgent: string;
  }) => void;
  onRevisePlanReview?: (payload: {
    toolCallId?: string | null;
    interruptId?: string | null;
    plan: string;
    feedback: string;
  }) => void;
  onMessageClick?: (payload: { text: string; role: TranscriptRole; attachments?: TranscriptAttachment[] }) => void;
  threadId?: string | null;
}

export function TranscriptItemView(props: TranscriptItemViewProps) {
  if (props.item.type === "model_retry") {
    return (
      <div class="message assistant transcript-thinking-indicator" data-transcript-item-id={props.itemId}>
        <div class="message-bubble"><StatusIndicator text={props.item.text} /></div>
      </div>
    );
  }
  if (props.item.type === "async_wakeup") {
    const wakeup = () => props.item as TranscriptAsyncWakeup;
    const label = () => wakeup().agentNames.length
      ? `Continuing after updates from ${new Intl.ListFormat("en", { style: "long", type: "conjunction" }).format(wakeup().agentNames)}`
      : "Continuing after background updates";
    return <div class="transcript-run-divider" role="separator" aria-label={label()} title={label()}
      data-transcript-item-id={props.itemId} data-wakeup-id={wakeup().wakeup_id}>
      <span class="transcript-run-divider-label">{label()}</span>
    </div>;
  }
  if (props.item.type === "message") {
    return (
    <TranscriptMessageView
      role={props.item.role}
      text={props.item.text}
      modelName={props.item.modelName}
      generatedImagePending={props.item.generatedImagePending}
      attachments={props.item.attachments}
      messageIndex={props.messageActions?.messageIndex ?? props.item.messageIndex}
      sourceCheckpointId={props.messageActions?.sourceCheckpointId ?? props.item.sourceCheckpointId}
      parentCheckpointId={props.messageActions?.parentCheckpointId ?? props.item.parentCheckpointId}
      branch={props.messageActions?.branch ?? props.item.branch}
      deferMermaid={props.deferMermaid}
      deferHighlight={props.deferHighlight}
      streaming={props.streaming}
      itemId={props.itemId}
      afterMessage={props.afterMessage}
      actionsDisabled={props.actionsDisabled}
      showAssistantActions={props.showAssistantActions}
      showRegenerateAction={props.showRegenerateAction}
      forking={props.forking}
      onForkMessage={props.onForkMessage}
      onEdit={props.onEditMessage}
      onRegenerateMessage={props.onRegenerateMessage}
      onBranchSelect={props.onBranchSelect}
      onMessageClick={props.onMessageClick}
      threadId={props.threadId}
    />
    );
  }
  if (props.item.type === "plan_review") {
    return (
      <PlanReviewView
        plan={props.item.plan}
        status={props.item.status}
        toolCallId={props.item.tool_call_id}
        interruptId={props.item.interrupt_id}
        targetAgent={props.item.targetAgent}
        feedback={props.item.feedback}
        agents={props.agents}
        activeAgentName={props.activeAgentName}
        itemId={props.itemId}
        actionsDisabled={props.actionsDisabled}
        onApprove={props.onApprovePlanReview}
        onRevise={props.onRevisePlanReview}
      />
    );
  }
  if (props.item.type === "user_input_request") {
    return null;
  }
  if (props.item.type === "thinking") {
    return (
      <TranscriptThinkingBlock
        text={props.item.text}
        durationMs={props.item.durationMs}
        live={!!props.streaming}
        threadId={props.threadId}
      />
    );
  }
  return (
    <Show when={props.item.subagent} fallback={
      <>
        <ToolCallDetail
          name={props.item.name}
          args={props.item.args}
          dispatched={props.item.dispatched}
          result={props.item.result}
          resultReceived={props.item.resultReceived}
          resultReference={props.item.resultReference}
          itemId={props.itemId}
          threadId={props.threadId}
        />
        <Show when={props.item.executionStatus === "running" && props.item.outputDelta !== undefined}>
          <pre class="tool-call-progress">{formatValue(props.item.outputDelta)}</pre>
        </Show>
      </>
    }>
      {(subagent) => <SubagentDetails activity={subagent()} itemId={props.itemId} />}
    </Show>
  );
}
