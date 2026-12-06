import { apiFetch } from "@/lib/api";
import type { ThreadMessage, ThreadMessagesPage, ThreadMessagesPayload } from "@/lib/chatThreads";
import { API_PATHS } from "@/lib/endpoints";

type ThreadMessageAction = Pick<ThreadMessage, "source_checkpoint_id" | "parent_checkpoint_id" | "branch">
  & { message_index: number };

export async function fetchThreadMessageActions(page: ThreadMessagesPage, signal?: AbortSignal) {
  const start = page.next_before ?? 0;
  const limit = page.messages.length;
  const end = start + limit;
  if (!page.active_checkpoint_id || !limit) return [];
  const result = await apiFetch<{
    thread_id: string; active_checkpoint_id: string; start: number; end: number; actions: ThreadMessageAction[];
  }>(API_PATHS.thread(page.thread_id, page.active_checkpoint_id, end, { view: "actions", limit }), { signal });
  if (result.thread_id !== page.thread_id || result.active_checkpoint_id !== page.active_checkpoint_id
    || result.start !== start || result.end !== end || !Array.isArray(result.actions)
    || result.actions.some(({ message_index }) => !Number.isInteger(message_index)
      || message_index < start || message_index >= end)) {
    throw new Error("Conversation history changed. Reload the conversation.");
  }
  return result.actions;
}

export async function fetchEarlierThreadPage(
  current: ThreadMessagesPage,
  signal?: AbortSignal,
  view?: "messages",
): Promise<ThreadMessagesPage> {
  const before = current.next_before;
  if (!current.has_more || !current.active_checkpoint_id || before == null || before <= 0) {
    throw new Error("Earlier conversation messages are unavailable. Reload the conversation.");
  }
  const page = await apiFetch<ThreadMessagesPage>(
    API_PATHS.thread(current.thread_id, current.active_checkpoint_id, before, view ? { view, previewToolOutputs: true } : undefined),
    { signal },
  );
  if (page.thread_id !== current.thread_id || page.active_checkpoint_id !== current.active_checkpoint_id
    || !page.messages.length || (page.has_more
      && (page.next_before == null || page.next_before <= 0 || page.next_before >= before))) {
    throw new Error("Conversation history changed. Reload the conversation.");
  }
  return page;
}

export async function fetchCompleteThread(
  threadId: string,
  checkpointId?: string,
  signal?: AbortSignal,
): Promise<ThreadMessagesPayload> {
  const latest = await apiFetch<ThreadMessagesPayload>(API_PATHS.thread(threadId, checkpointId), { signal });
  const pages = [latest.messages];
  let page: ThreadMessagesPage = latest;
  while (page.has_more) {
    page = await fetchEarlierThreadPage(page, signal);
    pages.push(page.messages);
  }
  return { ...latest, messages: pages.reverse().flat(), has_more: false, next_before: null };
}

export async function fetchThreadForRegeneration(
  current: ThreadMessagesPayload,
  messageIndex?: number,
  signal?: AbortSignal,
): Promise<ThreadMessagesPayload> {
  let expanded = current;
  while (!expanded.messages.some(message => message.role === "user"
    && message.message_index !== undefined && message.source_checkpoint_id
    && (messageIndex === undefined || message.message_index < messageIndex)) && expanded.has_more) {
    const page = await fetchEarlierThreadPage(expanded, signal);
    expanded = {
      ...expanded, messages: [...page.messages, ...expanded.messages],
      has_more: page.has_more, next_before: page.next_before,
    };
  }
  return expanded;
}
