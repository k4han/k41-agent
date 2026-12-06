export type ToolOutputReference =
  | { checkpoint_id: string; message_index: number }
  | { run_id: string; seq: number; message_id: string };

export const TOOL_OUTPUT_PREVIEW_HEADERS = {
  "content-type": "application/json",
  "x-k41-tool-output": "preview",
};

export function toolOutputUrl(threadId: string, ref: ToolOutputReference): string {
  if ("checkpoint_id" in ref) {
    const query = new URLSearchParams({ checkpoint_id: ref.checkpoint_id, message_index: String(ref.message_index) });
    return `/dashboard-api/chat-tool-output/${encodeURIComponent(threadId)}?${query}`;
  }
  const query = new URLSearchParams({
    thread_id: threadId, run_id: ref.run_id, seq: String(ref.seq), message_id: ref.message_id,
  });
  return `/v2/api/chat/events/tool-output?${query}`;
}
