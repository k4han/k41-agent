import { For, Show } from "solid-js";

import { Button } from "@/components/Button";
import { InfoTooltip } from "@/components/InfoTooltip";
import { PromptVariableTextarea } from "@/components/PromptVariableTextarea";
import type { PromptVariable } from "@/types";

export function AgentPromptTab(props: {
  readOnly: boolean;
  value: string;
  variables: PromptVariable[];
  onChange: (value: string) => void;
  onInsertVariable: (name: string) => void;
  textareaRef?: HTMLTextAreaElement | undefined;
}) {
  return (
    <div class="agent-prompt-grid">
      <div
        class="field"
        style={{
          display: "flex",
          "flex-direction": "column",
          "min-height": "420px",
        }}
      >
        <label class="settings-label-row">
          System Prompt
          <InfoTooltip label="About System Prompt">
            Use prompt variables with double braces, for example <code>{"{{common_rules}}"}</code>. Type <code>{"{{"}</code> to see suggestions.
          </InfoTooltip>
        </label>
        <PromptVariableTextarea
          ref={props.textareaRef}
          containerClass="full-height"
          value={props.value}
          disabled={props.readOnly}
          variables={props.variables}
          onChange={props.onChange}
        />
      </div>
      <div
        style={{
          display: "flex",
          "flex-direction": "column",
          gap: "8px",
          "border-left": "1px solid var(--border, rgba(255, 255, 255, 0.08))",
          "padding-left": "20px",
          "max-height": "480px",
        }}
      >
        <label
          class="settings-label-row"
          style={{
            color: "var(--muted)",
            "font-size": "0.75rem",
            "font-weight": "650",
            "text-transform": "uppercase",
            "letter-spacing": "0.05em",
          }}
        >
          Prompt Variables
          <InfoTooltip
            text="Click a variable to insert it at the cursor position."
            label="About Prompt Variables"
          />
        </label>
        <div
          style={{
            display: "flex",
            "flex-direction": "column",
            gap: "6px",
            flex: "1",
            "overflow-y": "auto",
            "padding-right": "4px",
          }}
        >
          <For each={props.variables}>
            {(variable) => (
              <Button
                type="button"
                size="sm"
                style={{
                  "justify-content": "space-between",
                  "text-align": "left",
                  "font-family": "monospace",
                  "font-size": "0.8125rem",
                  width: "100%",
                  overflow: "hidden",
                  "text-overflow": "ellipsis",
                  "white-space": "nowrap",
                  border: "1px solid var(--border, rgba(255, 255, 255, 0.08))",
                  "border-radius": "var(--radius-sm)",
                  padding: "6px 10px",
                  background: variable.is_system
                    ? "color-mix(in srgb, var(--accent, #3b82f6) 5%, var(--surface-2, rgba(255, 255, 255, 0.02)))"
                    : "var(--surface-2, rgba(255, 255, 255, 0.02))",
                  cursor: "pointer",
                  "flex-shrink": "0",
                  display: "flex",
                  "align-items": "center",
                  gap: "6px",
                }}
                title={variable.value ? `${variable.name}: ${variable.value}` : variable.name}
                disabled={props.readOnly}
                onClick={() => props.onInsertVariable(variable.name)}
              >
                <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
                  {`{{${variable.name}}}`}
                </span>
                <Show when={variable.is_system}>
                  <span
                    style={{
                      "font-size": "0.75rem",
                      opacity: "0.75",
                      "text-transform": "uppercase",
                      "font-weight": "bold",
                      background: "var(--surface-3)",
                      padding: "1px 5px",
                      "border-radius": "calc(var(--radius) * 0.375)",
                      border: "1px solid var(--border)",
                      "flex-shrink": "0",
                    }}
                  >
                    sys
                  </span>
                </Show>
              </Button>
            )}
          </For>
          <Show when={props.variables.length === 0}>
            <span class="hint" style="text-align: center; padding: 12px 0;">
              No variables available
            </span>
          </Show>
        </div>
      </div>
    </div>
  );
}
