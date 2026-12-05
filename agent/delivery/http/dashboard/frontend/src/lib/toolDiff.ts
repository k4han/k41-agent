/** Parsing helpers for the unified diffs returned by the coding edit tools. */

export type DiffLineKind = "context" | "add" | "del";

export interface DiffCell {
  kind: DiffLineKind;
  /** 1-based line number for the side this row belongs to. */
  number: number;
  /** Line content without the unified diff prefix. */
  text: string;
  /** Index into the highlightable source text for this side. */
  index: number;
}

export interface DiffHunk {
  header: string;
  lines: DiffCell[];
}

export interface ParsedToolDiff {
  /** Path taken from the ``+++`` header, if any. */
  path: string;
  hunks: DiffHunk[];
  /** Removed-side code lines, in highlight order. */
  oldText: string[];
  /** Added-side code lines, in highlight order. */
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

  const oldText: string[] = [];
  const newText: string[] = [];
  const hunks: DiffHunk[] = [];
  let hunk: DiffHunk | null = null;
  let oldNumber = 0;
  let newNumber = 0;
  let oldRemaining = 0;
  let newRemaining = 0;
  let hunkComplete = false;
  let notice = "";

  for (let index = firstHunk; index < lines.length; index += 1) {
    const line = lines[index];
    const range = HUNK_RANGE.exec(line);
    if (range) {
      oldNumber = Number(range[1]);
      newNumber = Number(range[3]);
      oldRemaining = range[2] === undefined ? 1 : Number(range[2]);
      newRemaining = range[4] === undefined ? 1 : Number(range[4]);
      hunk = { header: line.trimEnd(), lines: [] };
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
      notice = lines.slice(index).join("\n").trim();
      break;
    }
    if (index === lines.length - 1 && line === "") {
      // The trailing newline of a well-formed diff.
      continue;
    }
    const prefix = line[0];
    if (prefix === "-" || prefix === "+") {
      const added = prefix === "+";
      const source = added ? newText : oldText;
      const cell: DiffCell = {
        kind: added ? "add" : "del",
        number: added ? newNumber : oldNumber,
        text: line.slice(1),
        index: source.length,
      };
      source.push(cell.text);
      if (added) {
        newNumber += 1;
        newRemaining -= 1;
      } else {
        oldNumber += 1;
        oldRemaining -= 1;
      }
      hunk.lines.push(cell);
    } else if (prefix === " ") {
      // Context highlights identically on both sides, so one cell is enough.
      const cell: DiffCell = {
        kind: "context",
        number: newNumber,
        text: line.slice(1),
        index: newText.length,
      };
      oldText.push(cell.text);
      newText.push(cell.text);
      oldNumber += 1;
      newNumber += 1;
      oldRemaining -= 1;
      newRemaining -= 1;
      hunk.lines.push(cell);
    } else {
      notice = lines.slice(index).join("\n").trim();
      break;
    }
    hunkComplete = oldRemaining <= 0 && newRemaining <= 0;
  }

  if (hunks.length === 0 || hunks.every((item) => item.lines.length === 0)) {
    return null;
  }

  return { path, hunks, oldText, newText, notice };
}