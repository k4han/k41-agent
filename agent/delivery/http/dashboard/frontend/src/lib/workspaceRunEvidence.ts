import type { ChatTranscriptItem } from "@/lib/chatStreamStore";
import type { TodoItem } from "@/components/ChatTodos";
import { shellToolResult } from "@/lib/shellToolResult";
import { hasToolCallResult } from "@/lib/toolCallStatus";
import { parseToolDiff, toolDiffPath } from "@/lib/toolDiff";
import type { ToolOutputReference } from "@/lib/toolOutput";
import { isEmptyTranscriptRow } from "@/lib/transcriptActivity";

type ProcessEvidence = {
  kind: "process";
  process_id: string;
  state: "running" | "completed" | "timeout" | "cancelled" | "error";
  exit_code: number | null;
};

export type ToolWorkEvidence = { kind: "file"; path: string; target?: string | null } | ProcessEvidence;

type Command = { id: number; command: string; outcome: string };
export type ChangeCounts = { additions: number; deletions: number };
export type WorkspaceFileEdit = {
  content: string;
  reference?: ToolOutputReference;
  counts?: ChangeCounts;
};
type ChangedFile = { path: string; edits: WorkspaceFileEdit[]; counts?: ChangeCounts };
export type WorkspaceRunEvidence = { files: ChangedFile[]; commands: Command[]; remaining: string[] };

const FILE_TOOLS = new Set(["edit", "write", "edit_file", "write_file", "apply_patch"]);
const COMMAND_TOOLS = new Set(["bash", "run_bash", "exec_command"]);
const CHANGE_RECEIPT = /^Changed ([^\r\n]+): \+(\d+)\/-(\d+); version=/;

export function sumChangeCounts(changes: readonly { counts?: ChangeCounts }[]): ChangeCounts | undefined {
  if (!changes.length) return;
  const total = { additions: 0, deletions: 0 };
  for (const { counts } of changes) {
    if (!counts) return;
    total.additions += counts.additions;
    total.deletions += counts.deletions;
  }
  return total;
}

function fileChange(item: ChatTranscriptItem & { type: "tool" }) {
  const evidence = item.workEvidence;
  const content = typeof item.result === "string" ? item.result : "";
  const receipt = CHANGE_RECEIPT.exec(content);
  const reference = item.resultReference;
  let path = "";
  if (evidence?.kind === "file") {
    path = evidence.target ? `${evidence.target}/${evidence.path}` : evidence.path;
  } else if (FILE_TOOLS.has(item.name ?? "") && content.startsWith("Changed ")) {
    path = receipt?.[1] ?? toolDiffPath(item.args);
  }
  if (!path) return;

  let counts: ChangeCounts | undefined;
  if (receipt) {
    counts = { additions: Number(receipt[2]), deletions: Number(receipt[3]) };
  } else if (!reference) {
    const diff = parseToolDiff(content);
    if (diff && !diff.notice) {
      counts = { additions: 0, deletions: 0 };
      for (const { lines } of diff.hunks) {
        for (const line of lines) {
          if (line.kind === "add") counts.additions += 1;
          if (line.kind === "del") counts.deletions += 1;
        }
      }
    }
  }
  return { path: path.replaceAll("\\", "/"), edit: { content, reference, counts } };
}

function processOutcome(evidence: ProcessEvidence): string {
  switch (evidence.state) {
    case "running": return "Last seen running";
    case "timeout": return "Timed out";
    case "cancelled": return "Cancelled";
    case "error": return "Monitoring failed";
    case "completed": return evidence.exit_code === null ? "Exit code unavailable" : `Exit code ${evidence.exit_code}`;
  }
}

export function workspaceRunEvidence(
  items: readonly ChatTranscriptItem[],
  visible: (item: ChatTranscriptItem) => boolean,
  includeTail: boolean,
): Map<number, WorkspaceRunEvidence> {
  const summaries = new Map<number, WorkspaceRunEvidence>();
  let anchor: number | undefined;
  const files = new Map<string, WorkspaceFileEdit[]>();
  let commands: Command[] = [];
  let remaining: string[] = [];
  const processes = new Map<string, Command>();

  function finishTurn() {
    if (anchor !== undefined && (files.size || commands.length || remaining.length)) {
      summaries.set(anchor, {
        files: Array.from(files, ([path, edits]) => ({ path, edits, counts: sumChangeCounts(edits) })),
        commands,
        remaining,
      });
    }
    anchor = undefined;
    files.clear();
    commands = [];
    remaining = [];
  }

  for (const item of items) {
    const reply = item.type === "message" && item.controlReply;
    if (item.type === "async_wakeup" || (item.type === "message" && item.role === "user" && !reply)) finishTurn();
    if (!reply && !isEmptyTranscriptRow(item) && visible(item)) anchor = item.id;
    if (item.type !== "tool" || !item.name || !hasToolCallResult(item)) continue;
    if (item.name === "write_todos" && item.executionStatus !== "failed") {
      const todos = (item.args as { todos?: TodoItem[] } | null)?.todos;
      if (Array.isArray(todos)) {
        remaining = todos.filter(todo => todo?.status === "pending" || todo?.status === "in_progress")
          .map(todo => todo.content);
      }
    }
    const evidence = item.workEvidence;
    if (item.executionStatus !== "failed" && (evidence?.kind === "file" || FILE_TOOLS.has(item.name))) {
      const change = fileChange(item);
      if (change) {
        const edits = files.get(change.path);
        if (edits) edits.push(change.edit);
        else files.set(change.path, [change.edit]);
      }
    }

    const process = evidence?.kind === "process" ? evidence : undefined;
    if (COMMAND_TOOLS.has(item.name)) {
      const args = item.args as { command?: unknown; cmd?: unknown } | null;
      const command = args?.command ?? args?.cmd;
      if (typeof command !== "string" || !command.trim()) continue;
      const result = !process && shellToolResult(item.result, item.name);
      const outcome = process ? processOutcome(process)
        : result ? (result.running ? "Last seen running" : result.outcome)
        : item.executionStatus === "failed" ? "Tool failed" : "Exit code unavailable";
      const entry = { id: item.id, command, outcome };
      commands.push(entry);
      if (process) processes.set(process.process_id, entry);
    } else if (process) {
      const entry = processes.get(process.process_id);
      if (entry) entry.outcome = processOutcome(process);
    }
  }
  if (includeTail) finishTurn();
  return summaries;
}
