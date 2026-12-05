import { createEffect, createMemo, createSignal, For, onCleanup, Show } from "solid-js";

import { highlightCode, languageFromPath } from "@/lib/codeHighlight";
import { getSharedDarkMode } from "@/lib/theme";
import {
  escapeDiffText,
  type DiffCell,
  type ParsedToolDiff,
} from "@/lib/toolDiff";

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
  const [highlighted, setHighlighted] = createSignal<{ old: string[]; added: string[] }>(
    { old: [], added: [] },
  );

  createEffect(() => {
    const diff = props.diff;
    const lang = language();
    const isDark = dark();
    let cancelled = false;
    setHighlighted({ old: [], added: [] });
    const oldSource = diff.oldText.join("\n");
    const addedSource = diff.newText.join("\n");
    if (!oldSource && !addedSource) {
      return;
    }
    const request = (source: string) => (source
      ? highlightCode(source, lang, isDark)
      : Promise.resolve(
        `<pre class="shiki"><code>${escapeDiffText(source)}</code></pre>`,
      ));
    void Promise.all([request(oldSource), request(addedSource)]).then(([oldHtml, addedHtml]) => {
      if (cancelled) {
        return;
      }
      setHighlighted({
        old: splitHighlightedLines(oldHtml),
        added: splitHighlightedLines(addedHtml),
      });
    });
    onCleanup(() => {
      cancelled = true;
    });
  });

  const cellHtml = (cell: DiffCell): string => {
    const source = cell.kind === "del" ? "old" : "added";
    const lines = highlighted()[source];
    const html = lines[cell.index] ?? escapeDiffText(cell.text);
    // Keep the line box alive for blank lines so rows never collapse.
    return html || "&#8203;";
  };

  return (
    <div class="tool-call-diff">
      <div class="tool-call-diff-scroll">
        <table class="tool-call-diff-table">
          <colgroup>
            <col class="tool-call-diff-gutter" />
            <col />
          </colgroup>
          <tbody>
            <For each={props.diff.hunks}>{(hunk) => (
              <>
                <tr class="tool-call-diff-hunk">
                  <td colSpan={2}>{hunk.header}</td>
                </tr>
                <For each={hunk.lines}>{(cell) => (
                  <tr>
                    <td class="tool-call-diff-lineno">{cell.number}</td>
                    <td
                      class="tool-call-diff-code"
                      classList={{
                        "is-removed": cell.kind === "del",
                        "is-added": cell.kind === "add",
                      }}
                      innerHTML={cellHtml(cell)}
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