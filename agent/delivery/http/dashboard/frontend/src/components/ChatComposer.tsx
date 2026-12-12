import {
  ArrowUp,
  FileText,
  Image as ImageIcon,
  ListPlus,
  LoaderCircle,
  Play,
  Plus,
  Paperclip,
  RotateCcw,
  Square,
  Trash2,
  Upload,
  X,
} from "lucide-solid";
import { createEffect, createSignal, For, onCleanup, onMount, Show } from "solid-js";
import { Dynamic, Portal } from "solid-js/web";

import { PermissionModePicker } from "@/components/PermissionModePicker";
import type { PermissionMode } from "@/lib/permissionMode";
import { AcpSessionOptions } from "@/components/AcpSessionOptions";
import { AgentModelPicker } from "@/components/AgentModelPicker";
import { ChatTodos, type TodoProgress } from "@/components/ChatTodos";
import { ChatMessageQueue, type ChatMessageQueueProps } from "@/components/ChatMessageQueue";
import { ContextWindowIndicator, type ContextWindowData } from "@/components/ContextWindowIndicator";
import { Dialog } from "@/components/Dialog";
import {
  UserInputRequestCard,
  type UserInputRequestSubmitPayload,
} from "@/components/UserInputRequestCard";
import type { AcpConfigOption, AcpOptionValues } from "@/lib/acp";
import { acpPermissionRequestId } from "@/lib/acp";
import { formatBytes } from "@/lib/chatAttachments";
import { useSkillSuggestions } from "@/lib/useSkillSuggestions";
import { TOOL_PERMISSION_QUESTION_PREFIX } from "@/lib/userInputRequest";
import { PASTE_AS_ATTACHMENT_THRESHOLD, type PendingAttachment, type ReasoningEffort } from "@/lib/chatTypes";
import type { TranscriptUserInputRequest } from "@/components/Transcript";
import type { AgentCard, AgentChatPayload, WorkspaceBinding, WorkspaceRef } from "@/types";

export interface ChatComposerProps {
  workspace?: WorkspaceRef | null;
  workspaceBinding?: WorkspaceBinding | null;
  enableWorkspaceCommands?: boolean;
  prompt: string;
  onPromptChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
  onResume: () => void;
  onAddFiles: (files: FileList | File[] | null) => Promise<void>;
  onPasteAsAttachment: (text: string) => void;
  onRemoveAttachment: (id: number) => void;
  stopActive: boolean;
  stopping: boolean;
  recoveryAction: "retry" | "resume" | null;
  composerDisabled: boolean;
  inputDisabled: boolean;
  submitDisabled?: boolean;
  queueing?: boolean;
  queue?: ChatMessageQueueProps;
  backgroundTaskActive: boolean;
  currentThreadId: string;
  attachments: PendingAttachment[];
  attachmentAccept: string;
  agentName: string;
  agents: AgentCard[];
  onAgentChange: (name: string) => void;
  provider: string;
  model: string;
  onProviderModelChange: (provider: string, model: string, customModel?: boolean) => void;
  permissionMode?: PermissionMode;
  permissionModeDisabled?: boolean;
  onPermissionModeChange: (mode: PermissionMode | undefined) => void;
  reasoningEffort: ReasoningEffort;
  reasoningEffortLevels: ReasoningEffort[];
  reasoningEffortDefault?: string | null;
  onReasoningEffortChange: (effort: ReasoningEffort) => void;
  payload: AgentChatPayload | undefined;
  optionsError: string;
  onRetryOptions: () => void;
  currentTodos: Array<{ content: string; status: "pending" | "in_progress" | "completed" }> | null;
  todoProgress: TodoProgress;
  todosExpanded: boolean;
  onTodosToggle: () => void;
  contextWindowData: ContextWindowData;
  onCompactClick?: () => void;
  hideModelPicker?: boolean;
  acpOptions?: AcpConfigOption[];
  acpOptionValues?: AcpOptionValues;
  onAcpOptionChange?: (id: string, value: string) => void;
  compacting?: boolean;
  userInputRequest: TranscriptUserInputRequest | null;
  userInputRequestDisabled: boolean;
  onSubmitUserInputRequest: (payload: UserInputRequestSubmitPayload) => void;
  setChatPromptRef?: (el: HTMLTextAreaElement) => void;
  chatPromptRef?: (el: HTMLTextAreaElement) => void;
}

const PRIMARY_ACTIONS = {
  send: { label: "Send message", icon: ArrowUp },
  stop: { label: "Stop generating", icon: Square },
  stopping: { label: "Stopping response", icon: LoaderCircle },
  retry: { label: "Retry response", icon: RotateCcw },
  resume: { label: "Resume response", icon: Play },
} as const;

export function ChatComposer(props: ChatComposerProps) {
  let chatPromptRef: HTMLTextAreaElement | undefined;
  let fileInputRef: HTMLInputElement | undefined;
  let composerRef: HTMLDivElement | undefined;
  const skillSuggestions = useSkillSuggestions(props, () => chatPromptRef);
  const sendDisabled = () => props.submitDisabled ?? props.composerDisabled;
  const hasMessage = () => Boolean(props.prompt.trim() || props.attachments.length);
  const primaryAction = () => {
    if (props.stopping) return "stopping";
    if (props.stopActive) return "stop";
    return hasMessage() ? "send" : props.recoveryAction ?? "send";
  };
  const actionDetails = () => PRIMARY_ACTIONS[primaryAction()];
  const primaryDisabled = () => {
    const action = primaryAction();
    if (action === "stop") return false;
    return action === "stopping" || sendDisabled() || (action === "send" && !hasMessage());
  };
  const submitDraft = () => {
    if (!sendDisabled() && !props.stopping && hasMessage() && (!props.stopActive || props.queueing)) {
      props.onSend();
    }
  };
  const activatePrimaryAction = () => {
    switch (primaryAction()) {
      case "send": submitDraft(); break;
      case "stop": props.onStop(); break;
      case "retry":
      case "resume": props.onResume(); break;
    }
  };
  const awaitingToolApproval = () => props.userInputRequest?.questions.some((question) => (
    question.id.startsWith(TOOL_PERMISSION_QUESTION_PREFIX) || acpPermissionRequestId(question.id) !== null
  ));
  const permissionPicker = () => (
    <PermissionModePicker value={props.permissionMode} onChange={props.onPermissionModeChange}
      disabled={props.permissionModeDisabled} acp={props.hideModelPicker}
      hint={props.stopActive || props.userInputRequest ? "Applies when the turn resumes or on the next message." : undefined} />
  );

  const [previewAttachment, setPreviewAttachment] = createSignal<PendingAttachment | null>(null);
  const [isDragging, setIsDragging] = createSignal(false);
  const [showMoreMenu, setShowMoreMenu] = createSignal(false);
  const [showPasteDialog, setShowPasteDialog] = createSignal(false);
  const [customPasteText, setCustomPasteText] = createSignal("");
  const [moreMenuPos, setMoreMenuPos] = createSignal({ top: 0, left: 0, maxHeight: 420 });
  let moreTriggerRef: HTMLButtonElement | undefined;
  let moreMenuRef: HTMLDivElement | undefined;

  const updateMoreMenuPosition = () => {
    if (!moreTriggerRef || !showMoreMenu()) return;
    const rect = moreTriggerRef.getBoundingClientRect();
    const gap = 8;
    const width = 230;
    let left = rect.left;
    if (left + width > window.innerWidth - 8) {
      left = Math.max(8, rect.right - width);
    }
    const spaceAbove = rect.top - gap * 2;
    const spaceBelow = window.innerHeight - rect.bottom - gap * 2;
    const above = spaceAbove >= spaceBelow;
    const maxHeight = Math.max(0, above ? spaceAbove : spaceBelow);
    const height = Math.min(moreMenuRef?.scrollHeight || 260, maxHeight);
    const top = above ? Math.max(gap, rect.top - height - gap) : rect.bottom + gap;
    setMoreMenuPos({ top, left, maxHeight });
  };

  createEffect(() => {
    if (!showMoreMenu()) return;
    updateMoreMenuPosition();
    const handler = () => updateMoreMenuPosition();
    const observer = new ResizeObserver(handler);
    if (moreMenuRef) observer.observe(moreMenuRef);
    if (composerRef) observer.observe(composerRef);
    window.addEventListener("scroll", handler, true);
    window.addEventListener("resize", handler);
    onCleanup(() => {
      observer.disconnect();
      window.removeEventListener("scroll", handler, true);
      window.removeEventListener("resize", handler);
    });
  });

  let dragCounter = 0;

  const resizeChatPromptInput = () => {
    if (!chatPromptRef) {
      return;
    }
    chatPromptRef.style.overflowY = "hidden";
    chatPromptRef.style.height = "auto";
    const computed = window.getComputedStyle(chatPromptRef);
    const maxHeight = Number.parseFloat(computed.maxHeight) || 220;
    const contentHeight = chatPromptRef.scrollHeight;
    const nextHeight = Math.min(contentHeight, maxHeight);
    const minHeight = Number.parseFloat(computed.minHeight) || 48;
    chatPromptRef.style.height = `${Math.max(nextHeight, minHeight)}px`;
    if (contentHeight > maxHeight) chatPromptRef.style.overflowY = "auto";
  };

  createEffect(() => {
    props.prompt;
    resizeChatPromptInput();
  });

  onMount(() => {
    const input = chatPromptRef;
    if (!input) return;
    let width = input.offsetWidth;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      const nextWidth = input.offsetWidth;
      if (nextWidth === width) return;
      width = nextWidth;
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(resizeChatPromptInput);
    });
    observer.observe(input, { box: "border-box" });
    onCleanup(() => {
      observer.disconnect();
      window.cancelAnimationFrame(frame);
    });
  });

  const handleGlobalClick = (e: MouseEvent) => {
    if (!showMoreMenu()) return;
    const target = e.target as Node | null;
    if (target && moreMenuRef?.contains(target)) return;
    if (target && moreTriggerRef?.contains(target)) return;
    const wrapper = moreTriggerRef?.closest(".chat-composer-more-wrapper");
    if (target && wrapper?.contains(target)) return;
    setShowMoreMenu(false);
  };

  const handleGlobalKeyDown = (e: KeyboardEvent) => {
    if (e.key === "Escape" && showMoreMenu()) {
      setShowMoreMenu(false);
    }
  };

  onMount(() => {
    document.addEventListener("click", handleGlobalClick);
    document.addEventListener("keydown", handleGlobalKeyDown);
  });

  onCleanup(() => {
    document.removeEventListener("click", handleGlobalClick);
    document.removeEventListener("keydown", handleGlobalKeyDown);
  });

  const handleDragEnter = (e: DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (sendDisabled()) return;
    dragCounter += 1;
    if (e.dataTransfer?.items && e.dataTransfer.items.length > 0) {
      setIsDragging(true);
    }
  };

  const handleDragOver = (e: DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (!sendDisabled() && e.dataTransfer) {
      e.dataTransfer.dropEffect = "copy";
    }
  };

  const handleDragLeave = (e: DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    dragCounter -= 1;
    if (dragCounter <= 0) {
      dragCounter = 0;
      setIsDragging(false);
    }
  };

  const handleDrop = async (e: DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    dragCounter = 0;
    setIsDragging(false);
    if (sendDisabled()) return;
    if (e.dataTransfer?.files && e.dataTransfer.files.length > 0) {
      await props.onAddFiles(e.dataTransfer.files);
    }
  };

  return (
    <div
      ref={composerRef}
      class={`composer chat-composer chat-column ${isDragging() ? "is-drag-over" : ""}`}
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      <input
        ref={fileInputRef}
        class="is-hidden"
        type="file"
        multiple
        accept={props.attachmentAccept}
        onChange={async (event) => {
          const input = event.currentTarget;
          await props.onAddFiles(input.files);
          input.value = "";
        }}
      />
      <Show when={isDragging()}>
        <div class="chat-composer-dropzone" aria-hidden="true">
          <div class="chat-composer-dropzone-badge">
            <Upload size={18} class="chat-composer-dropzone-icon" />
            <span>Drop images or files here to attach</span>
          </div>
        </div>
      </Show>
      <Show when={props.optionsError}>
        {(error) => (
          <div class="thread-banner thread-banner-error" role="alert">
            <span>{error()}</span>
            <button class="btn" type="button" onClick={props.onRetryOptions}>Retry</button>
          </div>
        )}
      </Show>
      <ChatTodos
        todos={props.currentTodos}
        progress={props.todoProgress}
        expanded={props.todosExpanded}
        onToggle={props.onTodosToggle}
      />
      <Show when={props.userInputRequest}>
        {(request) => (
          <UserInputRequestCard
            request={request()}
            disabled={props.userInputRequestDisabled}
            extraActions={awaitingToolApproval() ? permissionPicker() : undefined}
            onSubmit={props.onSubmitUserInputRequest}
          />
        )}
      </Show>
      <Show when={props.attachments.length > 0}>
        <div class="chat-attachment-list">
          <For each={props.attachments}>
            {(attachment) => (
              <div
                class="chat-attachment-chip"
                role="button"
                tabIndex={0}
                onClick={() => setPreviewAttachment(attachment)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    setPreviewAttachment(attachment);
                  }
                }}
                title={`Click to preview ${attachment.name}`}
              >
                <Show
                  when={attachment.kind === "image" && attachment.preview_url}
                  fallback={
                    <span class="chat-attachment-icon">
                      <FileText size={15} />
                    </span>
                  }
                >
                  <img
                    class="chat-attachment-thumb"
                    src={attachment.preview_url}
                    alt=""
                  />
                </Show>
                <div class="chat-attachment-info">
                  <span class="chat-attachment-name">{attachment.name}</span>
                  <span class="chat-attachment-size">{formatBytes(attachment.size)}</span>
                </div>
                <button
                  class="chat-attachment-remove"
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    props.onRemoveAttachment(attachment.id);
                  }}
                  disabled={sendDisabled()}
                  title="Remove file"
                  aria-label={`Remove ${attachment.name}`}
                >
                  <X size={13} />
                </button>
              </div>
            )}
          </For>
        </div>
      </Show>
      <Show when={props.queue}>
        {(queue) => <ChatMessageQueue {...queue()} />}
      </Show>
      <div class="chat-prompt-wrapper">
        <Show when={skillSuggestions.open()}>
          <div class="chat-skill-suggestions">
            <div class="chat-skill-suggestions-header">
              <span>{skillSuggestions.showWorkspaceCommands() ? "Commands and skills" : "Skills"}</span>
              <span>↑ ↓ to navigate · Enter or Tab to select · Esc to dismiss</span>
            </div>
            <Show when={skillSuggestions.loading()}>
              <div class="chat-skill-suggestions-status" role="status">Loading suggestions...</div>
            </Show>
            <Show when={skillSuggestions.error()}>
              <div class="chat-skill-suggestions-status" role="alert">{skillSuggestions.error()}</div>
            </Show>
            <Show when={!skillSuggestions.loading() && !skillSuggestions.error() && !skillSuggestions.matches().length}>
              <div class="chat-skill-suggestions-status" role="status">
                {skillSuggestions.showWorkspaceCommands() ? "No matching commands or skills for this workspace." : "No matching skills available for this workspace."}
              </div>
            </Show>
            <div id="chat-skill-suggestions" class="chat-skill-suggestions-list" role="listbox" aria-label="Slash command suggestions" aria-busy={skillSuggestions.loading()}>
              <For each={skillSuggestions.matches()}>
                {(item, index) => (
                  <button
                    id={`chat-skill-option-${index()}`}
                    class="chat-skill-suggestion"
                    classList={{ active: skillSuggestions.activeIndex() === index() }}
                    type="button"
                    role="option"
                    tabIndex={-1}
                    aria-selected={skillSuggestions.activeIndex() === index()}
                    onMouseDown={(event) => event.preventDefault()}
                    onMouseEnter={() => skillSuggestions.setActiveIndex(index())}
                    onClick={() => skillSuggestions.select(item)}
                  >
                    <strong>{item.kind === "command" ? `/${item.name}` : item.name}</strong>
                    <span>{item.description}</span>
                  </button>
                )}
              </For>
            </div>
          </div>
        </Show>
        <textarea
          ref={(el) => {
            chatPromptRef = el;
            props.setChatPromptRef?.(el);
            props.chatPromptRef?.(el);
          }}
          class="chat-prompt-input"
          rows={1}
          value={props.prompt}
          disabled={props.inputDisabled}
          placeholder={
            props.backgroundTaskActive
              ? "Background task is running..."
              : props.queueing
                ? "Queue a message or attach files..."
                : props.currentThreadId
                ? "Reply or attach files..."
                : "What would you like to work on?"
          }
          inputMode="text"
          enterkeyhint="send"
          aria-label="Chat message"
          aria-autocomplete="list"
          aria-controls={skillSuggestions.open() ? "chat-skill-suggestions" : undefined}
          aria-activedescendant={skillSuggestions.open() && skillSuggestions.matches().length ? `chat-skill-option-${skillSuggestions.activeIndex()}` : undefined}
          onFocus={() => {
            skillSuggestions.setFocused(true);
            skillSuggestions.syncSelection(true);
          }}
          onBlur={() => skillSuggestions.setFocused(false)}
          onClick={() => skillSuggestions.syncSelection(true)}
          onSelect={() => skillSuggestions.syncSelection()}
          onKeyUp={() => skillSuggestions.syncSelection()}
          onInput={(event) => {
            props.onPromptChange(event.currentTarget.value);
            skillSuggestions.syncSelection(true);
            resizeChatPromptInput();
          }}
          onPaste={(event) => {
            const clipboardFiles = event.clipboardData?.files;
            if (clipboardFiles && clipboardFiles.length > 0) {
              event.preventDefault();
              void props.onAddFiles(clipboardFiles);
              return;
            }

            const pastedText = event.clipboardData?.getData("text/plain") || "";
            if (pastedText.length > PASTE_AS_ATTACHMENT_THRESHOLD) {
              event.preventDefault();
              props.onPasteAsAttachment(pastedText);
            }
          }}
          onKeyDown={(event) => {
            if (event.isComposing || event.keyCode === 229) {
              return;
            }
            if (skillSuggestions.handleKeyDown(event)) return;
            if ((event.key === "Enter" && !event.shiftKey) || (event.key === "Enter" && (event.ctrlKey || event.metaKey))) {
              event.preventDefault();
              submitDraft();
            }
          }}
        />
      </div>
      <div class="chat-composer-toolbar">
        <div class="chat-composer-tier chat-composer-tier-selectors">
          <div class="chat-composer-more-wrapper">
            <button
              ref={moreTriggerRef}
              class={`chat-composer-icon ${showMoreMenu() ? "active" : ""}`}
              type="button"
              onClick={() => setShowMoreMenu(!showMoreMenu())}
              title="Add files and more"
              aria-label="Add files and more"
              aria-haspopup="menu"
              aria-expanded={showMoreMenu()}
            >
              <Plus size={18} />
            </button>
            <Show when={showMoreMenu()}>
              <Portal>
                <div
                  ref={moreMenuRef}
                  class="chat-composer-more-menu chat-composer-more-menu--portal"
                  role="menu"
                  style={{
                    top: `${moreMenuPos().top}px`,
                    left: `${moreMenuPos().left}px`,
                    "max-height": `${moreMenuPos().maxHeight}px`,
                    "overflow-y": "auto",
                  }}
                >
                  <button
                    class="chat-composer-menu-item"
                    type="button"
                    onClick={() => {
                      fileInputRef?.click();
                      setShowMoreMenu(false);
                    }}
                    disabled={sendDisabled()}
                  >
                    <Paperclip size={15} />
                    <span>Attach files</span>
                  </button>
                  <button
                    class="chat-composer-menu-item"
                    type="button"
                    onClick={() => {
                      setShowPasteDialog(true);
                      setShowMoreMenu(false);
                    }}
                    disabled={sendDisabled()}
                  >
                    <FileText size={15} />
                    <span>Paste as attachment</span>
                  </button>
                  <button
                    class="chat-composer-menu-item"
                    type="button"
                    onClick={() => {
                      props.onPromptChange("");
                      setShowMoreMenu(false);
                    }}
                    disabled={sendDisabled() || !props.prompt.trim()}
                  >
                    <Trash2 size={15} />
                    <span>Clear prompt</span>
                  </button>
                  <div class="chat-composer-menu-divider" />
                  <div class="chat-composer-menu-shortcuts">
                    <div class="chat-composer-shortcut-row">
                      <span>Send message</span>
                      <span class="chat-composer-kbd"><kbd>Enter</kbd></span>
                    </div>
                    <div class="chat-composer-shortcut-row">
                      <span>New line</span>
                      <span class="chat-composer-kbd"><kbd>Shift</kbd> + <kbd>Enter</kbd></span>
                    </div>
                    <div class="chat-composer-shortcut-row">
                      <span>Attach files</span>
                      <span class="chat-composer-kbd">Drag / Paste</span>
                    </div>
                  </div>
                </div>
              </Portal>
            </Show>
          </div>
          <Show when={props.payload} fallback={
            <Show when={!props.optionsError}>
              <span class="hint" role="status">Loading chat options...</span>
            </Show>
          }>
            {(payload) => (
              <AgentModelPicker
                hideModel={props.hideModelPicker}
                acpOptions={props.acpOptions}
                acpOptionValues={props.acpOptionValues}
                onAcpOptionChange={props.onAcpOptionChange}
                externalOptions={
                  <AcpSessionOptions
                    options={props.acpOptions ?? []}
                    values={props.acpOptionValues ?? {}}
                    onChange={(id, value) => props.onAcpOptionChange?.(id, value)}
                    disabled={props.composerDisabled}
                  />
                }
                agentName={props.agentName}
                agents={props.agents}
                onAgentChange={props.onAgentChange}
                provider={props.provider}
                model={props.model}
                onProviderModelChange={props.onProviderModelChange}
                catalogs={payload().model_catalogs}
                providerNames={payload().provider_names}
                defaultProvider={payload().default_provider}
                defaultModel={payload().default_model}
                reasoningEffort={props.reasoningEffort}
                reasoningEffortLevels={props.reasoningEffortLevels}
                reasoningEffortDefault={props.reasoningEffortDefault}
                onReasoningEffortChange={props.onReasoningEffortChange}
                disabled={props.composerDisabled}
              />
            )}
          </Show>
          <Show when={!awaitingToolApproval()}>
            <span class="agent-model-divider" aria-hidden="true" />
            {permissionPicker()}
          </Show>
        </div>
        <div class="chat-composer-actions">
          <Show when={props.currentThreadId}>
            <ContextWindowIndicator
              data={props.contextWindowData}
              onCompactClick={props.onCompactClick}
              compacting={props.compacting}
            />
          </Show>
          <div class="chat-composer-send-wrapper">
            <Show when={primaryAction() === "stop" && props.queueing && hasMessage()}>
              <button
                class="chat-composer-icon chat-composer-send"
                type="button"
                onClick={submitDraft}
                disabled={sendDisabled()}
                title="Queue message (Enter)"
                aria-label="Queue message"
              >
                <ListPlus size={16} strokeWidth={3} aria-hidden="true" />
              </button>
            </Show>
            <button
              class={`chat-composer-icon ${primaryAction() === "stop" ? "chat-composer-stop" : "chat-composer-send"}`}
              data-action={primaryAction()}
              type="button"
              onClick={activatePrimaryAction}
              disabled={primaryDisabled()}
              title={primaryAction() === "send" ? "Send message (Enter)" : actionDetails().label}
              aria-label={actionDetails().label}
              aria-busy={primaryAction() === "stopping"}
            >
              <Dynamic
                component={actionDetails().icon}
                size={primaryAction() === "stop" ? 14 : 16}
                strokeWidth={3}
                class={primaryAction() === "stopping" ? "spin-icon" : undefined}
                aria-hidden="true"
              />
            </button>
          </div>
        </div>
      </div>
      <Dialog
        open={previewAttachment() !== null}
        title={previewAttachment()?.name || "Preview"}
        subtitle={previewAttachment()?.kind === "image" ? "Image attachment preview" : "Text file preview"}
        size="lg"
        onClose={() => setPreviewAttachment(null)}
      >
        <Show
          when={previewAttachment()?.kind === "image"}
          fallback={
            <pre class="chat-attachment-preview-pre">
              {previewAttachment()?.content || "(empty)"}
            </pre>
          }
        >
          <img
            src={previewAttachment()?.preview_url}
            alt={previewAttachment()?.name}
            class="chat-attachment-preview-img"
          />
        </Show>
      </Dialog>
      <Dialog
        open={showPasteDialog()}
        title="Paste Text Attachment"
        subtitle="Paste code, logs, or large text to attach as a file"
        size="lg"
        onClose={() => {
          setShowPasteDialog(false);
          setCustomPasteText("");
        }}
      >
        <div class="chat-paste-dialog-content">
          <textarea
            class="chat-paste-dialog-textarea"
            rows={10}
            placeholder="Paste your code, log output, or text content here..."
            value={customPasteText()}
            onInput={(e) => setCustomPasteText(e.currentTarget.value)}
          />
          <div class="chat-paste-dialog-actions">
            <button
              class="btn"
              data-variant="secondary"
              type="button"
              onClick={() => {
                setShowPasteDialog(false);
                setCustomPasteText("");
              }}
            >
              Cancel
            </button>
            <button
              class="btn"
              data-variant="primary"
              type="button"
              disabled={!customPasteText().trim()}
              onClick={() => {
                props.onPasteAsAttachment(customPasteText());
                setShowPasteDialog(false);
                setCustomPasteText("");
              }}
            >
              Add as Attachment
            </button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
