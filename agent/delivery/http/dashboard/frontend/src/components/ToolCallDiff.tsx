import { createEffect, createMemo, createSignal, For, onCleanup, Show } from "solid-js";

import { highlightCode, languageFromPath } from "@/lib/codeHighlight";
import { getSharedDarkMode } from "@/lib/theme";
import {
  escapeDiffText,
  type DiffCell,
  type ParsedToolDiff,
} from "@/lib/toolDiff";

type DiffSide = "left" | "right";

interface HighlightedSides {
  left: string[];
  right: string[];
}

const EMPTY_SIDES: HighlightedSides = { left: [], right: [] };

/** Split Shiki output into one HTML fragment per source line. */
function splitHighlightedLines(html: string): string[] {
  const template = document.createElement("template");
  template.innerHTML = html;
  const code = template.content.querySelector("code");
  if (!code) {
    return [];
  }
  const lines = Array.from(code.children).filter(
    (child): child is HTMLElement => child.classList.contains("line"),
  );
  if (lines.length > 0) {
    return lines.map((line) => line.innerHTML);
  }
  // The plain-code fallback has no line wrappers.
  return (code.textContent ?? "").split("\n").map(escapeDiffText);
}

export function ToolCallDiff(props: { diff: ParsedToolDiff; path?: string }) {
  const dark = getSharedDarkMode();
  const language = createMemo(() => languageFromPath(props.path || props.diff.path));
  const [highlighted, setHighlighted] = createSignal<HighlightedSides>(EMPTY_SIDES);

  createEffect(() => {
    const diff = props.diff;
    const lang = language();
    const isDark = dark();
    let cancelled = false;
    setHighlighted(EMPTY_SIDES);
    const leftSource = diff.oldText.join("\n");
    const rightSource = diff.newText.join("\n");
    if (!leftSource && !rightSource) {
      return;
    }
    const request = (source: string) => (source
      ? highlightCode(source, lang, isDark)
      : Promise.resolve(
        `<pre class="shiki"><code>${escapeDiffText(source)}</code></pre>`,
      ));
    void Promise.all([request(leftSource), request(rightSource)]).then(([left, right]) => {
      if (cancelled) {
        return;
      }
      setHighlighted({
        left: splitHighlightedLines(left),
        right: splitHighlightedLines(right),
      });
    });
    onCleanup(() => {
      cancelled = true;
    });
  });

  const cellHtml = (side: DiffSide, cell: DiffCell | undefined): string => {
    if (!cell) {
      return "";
    }
    const lines = highlighted()[side];
    const html = lines[cell.index] ?? escapeDiffText(cell.text);
    // Keep the line box alive for blank lines so rows never collapse.
    return html || "&#8203;";
  };

  return (
    <div class="tool-call-diff">
      <Show when={props.diff.summary}>
        <div class="tool-call-diff-summary">{props.diff.summary}</div>
      </Show>
      <div class="tool-call-diff-scroll">
        <table class="tool-call-diff-table">
          <colgroup>
            <col class="tool-call-diff-gutter" />
            <col />
            <col class="tool-call-diff-gutter" />
            <col />
          </colgroup>
          <tbody>
            <For each={props.diff.hunks}>{(hunk) => (
              <>
                <tr class="tool-call-diff-hunk">
                  <td colSpan={4}>{hunk.header}</td>
                </tr>
                <For each={hunk.rows}>{(row) => (
                  <tr>
                    <td class="tool-call-diff-lineno">{row.left?.number ?? ""}</td>
                    <td
                      class="tool-call-diff-code"
                      classList={{
                        "is-removed": row.left?.kind === "del",
                        "is-empty": !row.left,
                      }}
                      innerHTML={cellHtml("left", row.left)}
                    />
                    <td class="tool-call-diff-lineno is-right">{row.right?.number ?? ""}</td>
                    <td
                      class="tool-call-diff-code"
                      classList={{
                        "is-added": row.right?.kind === "add",
                        "is-empty": !row.right,
                      }}
                      innerHTML={cellHtml("right", row.right)}
                    />
                  </tr>
                )}</For>
              </>
            )}</For>
          </tbody>
        </table>
      </div>
      <Show when={props.diff.notice}>
        <div class="tool-call-diff-notice">{props.diff.notice}</div>
      </Show>
    </div>
  );
}
