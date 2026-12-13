import { resolveTone } from "@/components/tone";
import { createMemo, For, JSX, Show } from "solid-js";
import { CircleAlert, CheckCircle, Info, TriangleAlert } from "lucide-solid";

import { classNames } from "@/lib/utils";

export type ValidationMessage = {
  type: "error" | "warning" | "info" | "success";
  message: string;
  field?: string;
};

export type FormValidationProps = {
  messages: ValidationMessage[];
  class?: string;
  showSummary?: boolean;
  iconSize?: number;
  onDismiss?: (index: number) => void;
};

export function FormValidation(props: FormValidationProps) {
  const hasMessages = createMemo(() => props.messages.length > 0);
  const errorCount = createMemo(() =>
    props.messages.filter((m) => m.type === "error").length,
  );
  const warningCount = createMemo(() =>
    props.messages.filter((m) => m.type === "warning").length,
  );

  const getIcon = (type: ValidationMessage["type"]) => {
    const size = props.iconSize ?? 14;
    switch (type) {
      case "error":
        return <CircleAlert size={size} />;
      case "warning":
        return <TriangleAlert size={size} />;
      case "info":
        return <Info size={size} />;
      case "success":
        return <CheckCircle size={size} />;
      default:
        return null;
    }
  };

  return (
    <Show when={hasMessages()}>
      <div class={classNames("form-validation", props.class)} data-icon-size={props.iconSize ?? 14}>
        <Show when={props.showSummary}>
          <div class="form-validation-summary">
            <Show when={errorCount() > 0}>
              <span class="form-validation-summary-count" data-variant="danger">
                {errorCount()} error{errorCount() !== 1 ? "s" : ""}
              </span>
            </Show>
            <Show when={warningCount() > 0}>
              <span class="form-validation-summary-count" data-variant="warning">
                {warningCount()} warning{warningCount() !== 1 ? "s" : ""}
              </span>
            </Show>
          </div>
        </Show>

        <div class="form-validation-messages">
          <For each={props.messages}>
            {(message, index) => (
              <div class="form-validation-message" data-variant={resolveTone(message.type)}>
                <div class="form-validation-message-icon">
                  {getIcon(message.type)}
                </div>
                <div class="form-validation-message-content">
                  <Show when={message.field}>
                    <span class="form-validation-message-field">{message.field}</span>
                  </Show>
                  <span class="form-validation-message-text">{message.message}</span>
                </div>
                <Show when={props.onDismiss}>
                  <button
                    type="button"
                    class="form-validation-message-dismiss"
                    onClick={() => props.onDismiss?.(index())}
                    aria-label="Dismiss message"
                  >
                    ×
                  </button>
                </Show>
              </div>
            )}
          </For>
        </div>
      </div>
    </Show>
  );
}

export type FormFieldErrorProps = {
  error?: string;
  warning?: string;
  iconSize?: number;
  class?: string;
};

export function FormFieldError(props: FormFieldErrorProps) {
  return (
    <Show when={props.error || props.warning}>
      <div
        class={classNames("form-field-error-inline", props.class)}
        data-variant={props.error ? "danger" : "warning"}
        data-icon-size={props.iconSize ?? 12}
      >
        <Show when={props.error}>
          <CircleAlert size={props.iconSize ?? 12} class="form-field-error-icon" />
        </Show>
        <Show when={props.warning && !props.error}>
          <TriangleAlert size={props.iconSize ?? 12} class="form-field-error-icon" />
        </Show>
        <span class="form-field-error-text">
          {props.error || props.warning}
        </span>
      </div>
    </Show>
  );
}

export type FormSuccessProps = {
  message: string;
  show?: boolean;
  iconSize?: number;
  class?: string;
  onDismiss?: () => void;
};

export function FormSuccess(props: FormSuccessProps) {
  return (
    <Show when={props.show}>
      <div class={classNames("form-success", props.class)} data-state="success" data-icon-size={props.iconSize ?? 14}>
        <CheckCircle size={props.iconSize ?? 14} class="form-success-icon" />
        <span class="form-success-message">{props.message}</span>
        <Show when={props.onDismiss}>
          <button
            type="button"
            class="form-success-dismiss"
            onClick={props.onDismiss}
            aria-label="Dismiss"
          >
            ×
          </button>
        </Show>
      </div>
    </Show>
  );
}

export type FormProgressProps = {
  steps: Array<{ label: string; completed: boolean; current?: boolean }>;
  class?: string;
};

export function FormProgress(props: FormProgressProps) {
  const completedSteps = createMemo(() =>
    props.steps.filter((step) => step.completed).length,
  );
  const progress = createMemo(() =>
    (completedSteps() / props.steps.length) * 100,
  );

  return (
    <div class={classNames("form-progress", props.class)}>
      <div class="form-progress-bar">
        <div
          class="form-progress-fill"
          style={{ width: `${progress()}%` }}
        />
      </div>
      <div class="form-progress-steps">
        <For each={props.steps}>
          {(step, index) => (
            <div
              class="form-progress-step"
              data-state={step.current ? "current" : step.completed ? "completed" : "pending"}
            >
              <div class="form-progress-step-indicator">
                <Show when={step.completed}>
                  <CheckCircle size={12} />
                </Show>
                <Show when={!step.completed}>
                  <span>{index() + 1}</span>
                </Show>
              </div>
              <span class="form-progress-step-label">{step.label}</span>
            </div>
          )}
        </For>
      </div>
    </div>
  );
}
