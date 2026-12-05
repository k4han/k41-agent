/** Parsing helpers for the unified diffs returned by the coding edit tools. */

export type DiffLineKind = "context" | "add" | "del";

export interface DiffCell {
  kind: DiffLineKind;
  /** 1-based line number in the file this side represents. */
  number: number;
  /** Line content without the unified diff prefix. */
  text: string;
  /** Index into the highlightable side text (oldText/newText). */
  index: number;
}

export interface DiffRow {
  left?: DiffCell;
  right?: DiffCell;
}

export interface DiffHunk {
  header: string;
  rows: DiffRow[];
}

export interface ParsedToolDiff {
  /** Tool summary printed before the unified diff header, if any. */
  summary: string;
  /** Path taken from the ``+++`` header, if any. */
  path: string;
  hunks: DiffHunk[];
  /** Left-hand code lines, in highlight order. */
  oldText: string[];
  /** Right-hand code lines, in highlight order. */
  newText: string[];
  /** Trailing text that is not part of the diff (for example a truncation marker). */
  notice: string;
}

const HUNK_HEADER = /^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/;
const HUNK_RANGE = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;

const SUMMARY_KEYS = ["file_path", "filePath", "path", "filename", "target"];

function cleanDiffPath(raw: string): string {
  let value = raw.split("\t")[0].trim();
  if (value.startsWith('"') && value.endsWith('"') && value.length > 1) {
    value = value.slice(1, -1);
  }
  if (value.startsWith("a/") || value.startsWith("b/")) {
    value = value.slice(2);
  }
  return value;
}

export function escapeDiffText(text: string): string {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

/** Extract the edited file path from a coding tool's arguments. */
export function toolDiffPath(args: unknown): string {
  let value = args;
  if (typeof value === "string") {
    try {
      value = JSON.parse(value);
    } catch {
      return "";
    }
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return "";
  }
  const record = value as Record<string, unknown>;
  const paths = record.paths;
  if (Array.isArray(paths) && typeof paths[0] === "string" && paths[0].trim()) {
    return paths[0];
  }
  for (const key of SUMMARY_KEYS) {
    const candidate = record[key];
    if (typeof candidate === "string" && candidate.trim()) {
      return candidate;
    }
  }
  return "";
}

/** Parse a tool result that embeds a unified diff, or ``null`` when there is none. */
export function parseToolDiff(content: string): ParsedToolDiff | null {
  if (!content) {
    return null;
  }
  const lines = content.replace(/\r\n?/g, "\n").split("\n");
  const firstHunk = lines.findIndex((line) => HUNK_HEADER.test(line));
  if (firstHunk < 0) {
    return null;
  }

  const path = (() => {
    for (let index = 0; index < firstHunk; index += 1) {
      if (lines[index].startsWith("+++ ")) {
        return cleanDiffPath(lines[index].slice(4));
      }
    }
    return "";
  })();

  const summaryLines: string[] = [];
  for (let index = 0; index < firstHunk; index += 1) {
    const line = lines[index];
    if (line.startsWith("--- ") || line.startsWith("+++ ")) continue;
    if (line.startsWith("diff --git ") || line.startsWith("index ") || line.startsWith("new file mode ")
      || line.startsWith("deleted file mode ")) continue;
    summaryLines.push(line);
  }

  const oldText: string[] = [];
  const newText: string[] = [];
  const hunks: DiffHunk[] = [];
  let hunk: DiffHunk | null = null;
  let oldNumber = 0;
  let newNumber = 0;
  let oldRemaining = 0;
  let newRemaining = 0;
  let hunkComplete = false;
  let pendingDel: DiffCell[] = [];
  let pendingAdd: DiffCell[] = [];
  let notice = "";

  const flush = () => {
    if (!hunk) {
      pendingDel = [];
      pendingAdd = [];
      return;
    }
    const count = Math.max(pendingDel.length, pendingAdd.length);
    for (let index = 0; index < count; index += 1) {
      hunk.rows.push({ left: pendingDel[index], right: pendingAdd[index] });
    }
    pendingDel = [];
    pendingAdd = [];
  };

  for (let index = firstHunk; index < lines.length; index += 1) {
    const line = lines[index];
    const range = HUNK_RANGE.exec(line);
    if (range) {
      flush();
      oldNumber = Number(range[1]);
      newNumber = Number(range[3]);
      oldRemaining = range[2] === undefined ? 1 : Number(range[2]);
      newRemaining = range[4] === undefined ? 1 : Number(range[4]);
      hunk = { header: line.trimEnd(), rows: [] };
      hunkComplete = oldRemaining <= 0 && newRemaining <= 0;
      hunks.push(hunk);
      continue;
    }
    if (!hunk || line.startsWith("\\")) {
      continue;
    }
    if (hunkComplete) {
      if (index === lines.length - 1 && line === "") {
        continue;
      }
      flush();
      notice = lines.slice(index).join("\n").trim();
      break;
    }
    if (index === lines.length - 1 && line === "") {
      // The trailing newline of a well-formed diff.
      continue;
    }
    const prefix = line[0];
    if (prefix === "-") {
      const cell: DiffCell = { kind: "del", number: oldNumber, text: line.slice(1), index: oldText.length };
      oldText.push(cell.text);
      oldNumber += 1;
      oldRemaining -= 1;
      pendingDel.push(cell);
    } else if (prefix === "+") {
      const cell: DiffCell = { kind: "add", number: newNumber, text: line.slice(1), index: newText.length };
      newText.push(cell.text);
      newNumber += 1;
      newRemaining -= 1;
      pendingAdd.push(cell);
    } else if (prefix === " ") {
      flush();
      const text = line.slice(1);
      const left: DiffCell = { kind: "context", number: oldNumber, text, index: oldText.length };
      const right: DiffCell = { kind: "context", number: newNumber, text, index: newText.length };
      oldText.push(text);
      newText.push(text);
      oldNumber += 1;
      newNumber += 1;
      oldRemaining -= 1;
      newRemaining -= 1;
      hunk.rows.push({ left, right });
    } else {
      flush();
      notice = lines.slice(index).join("\n").trim();
      break;
    }
    hunkComplete = oldRemaining <= 0 && newRemaining <= 0;
  }
  flush();

  if (hunks.length === 0 || hunks.every((item) => item.rows.length === 0)) {
    return null;
  }

  return {
    summary: summaryLines.join("\n").trim(),
    path,
    hunks,
    oldText,
    newText,
    notice,
  };
}
