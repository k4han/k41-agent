import { createMemo, createSignal, createUniqueId, JSX, Show, splitProps } from "solid-js";
import { Eye, EyeOff, Check, X } from "lucide-solid";

import type { ControlSize } from "@/components/controlAppearance";
import { classNames } from "@/lib/utils";

export type ValidationRule = {
  validate: (value: string) => boolean | string;
  message: string;
};

function validateTextLength(value: string, constraints: { required?: boolean; minLength?: number; maxLength?: number }): string {
  if (constraints.required && !value.trim()) {
    return "This field is required";
  }

  if (constraints.minLength && value.length < constraints.minLength) {
    return `Minimum length is ${constraints.minLength} characters`;
  }

  if (constraints.maxLength && value.length > constraints.maxLength) {
    return `Maximum length is ${constraints.maxLength} characters`;
  }
  return "";
}

function validateRules(value: string, rules?: ValidationRule[]): string {
  for (const rule of rules ?? []) {
    const result = rule.validate(value);
    if (result !== true) return typeof result === "string" ? result : rule.message;
  }
  return "";
}

export type FormInputProps = {
  invalid?: boolean;
  ariaDescribedBy?: string;
  size?: ControlSize;
  iconSize?: number;
  value: string;
  onChange: (value: string) => void;
  type?: "text" | "password" | "email" | "url" | "number";
  placeholder?: string;
  disabled?: boolean;
  readonly?: boolean;
  required?: boolean;
  minLength?: number;
  maxLength?: number;
  pattern?: string;
  min?: number;
  max?: number;
  step?: number;
  validation?: ValidationRule[];
  validateOnBlur?: boolean;
  validateOnChange?: boolean;
  showTogglePassword?: boolean;
  showValidationStatus?: boolean;
  class?: string;
  name?: string;
  id?: string;
  ariaLabel?: string;
  autoComplete?: string;
  ref?: HTMLInputElement | ((el: HTMLInputElement) => void);
  onBlur?: (event: FocusEvent) => void;
  onFocus?: (event: FocusEvent) => void;
};

export function FormInput(props: FormInputProps) {
  const [local, others] = splitProps(props, [
    "invalid",
    "ariaDescribedBy",
    "size",
    "iconSize",
    "value",
    "onChange",
    "type",
    "placeholder",
    "disabled",
    "readonly",
    "required",
    "minLength",
    "maxLength",
    "pattern",
    "min",
    "max",
    "step",
    "validation",
    "validateOnBlur",
    "validateOnChange",
    "showTogglePassword",
    "showValidationStatus",
    "class",
    "name",
    "id",
    "ariaLabel",
    "autoComplete",
    "ref",
    "onBlur",
    "onFocus",
  ]);

  const [showPassword, setShowPassword] = createSignal(false);
  const [touched, setTouched] = createSignal(false);
  const [error, setError] = createSignal("");
  const validId = createUniqueId();
  const errorId = () => `${local.id || local.name || validId}-error`;
  const invalid = () => local.invalid ?? Boolean(error());
  const describedBy = () => [local.ariaDescribedBy, local.invalid === undefined && error() && errorId()].filter(Boolean).join(" ") || undefined;

  const inputType = createMemo(() => {
    if (local.type === "password" && showPassword()) {
      return "text";
    }
    return local.type || "text";
  });

  const isValid = createMemo(() => {
    if (!touched() || invalid()) {
      return false;
    }
    return local.value.length > 0;
  });

  const validate = (value: string): string => {
    const message = validateTextLength(value, local);
    if (message) return message;

    if (local.pattern && !new RegExp(local.pattern).test(value)) {
      return "Invalid format";
    }

    if (local.type === "number" && value) {
      const num = Number(value);
      if (local.min !== undefined && num < local.min) {
        return `Minimum value is ${local.min}`;
      }
      if (local.max !== undefined && num > local.max) {
        return `Maximum value is ${local.max}`;
      }
    }

    return validateRules(value, local.validation);
  };

  const handleChange = (event: Event & { currentTarget: HTMLInputElement }) => {
    const newValue = event.currentTarget.value;
    local.onChange(newValue);

    if (local.invalid === undefined && local.validateOnChange && touched()) {
      setError(validate(newValue));
    }
  };

  const handleBlur = (event: FocusEvent) => {
    setTouched(true);
    if (local.invalid === undefined && local.validateOnBlur !== false) setError(validate(local.value));

    if (local.onBlur) {
      local.onBlur(event);
    }
  };

  const handleFocus = (event: FocusEvent) => {
    if (local.onFocus) {
      local.onFocus(event);
    }
  };

  const togglePassword = () => {
    setShowPassword((prev) => !prev);
  };

  return (
    <div class={classNames("form-input-wrapper", local.class)} data-icon-size={local.iconSize ?? 14}>
      <div class="form-input-control">
        <input
          {...others}
          type={inputType()}
          value={local.value}
          placeholder={local.placeholder}
          disabled={local.disabled}
          readonly={local.readonly}
          required={local.required}
          minLength={local.minLength}
          maxLength={local.maxLength}
          pattern={local.pattern}
          name={local.name}
          id={local.id}
          aria-label={local.ariaLabel}
          aria-invalid={invalid()}
          aria-describedby={describedBy()}
          autocomplete={local.autoComplete}
          min={local.min}
          max={local.max}
          step={local.step}
          class="input"
          data-size={local.size ?? "md"}
          data-state={invalid() ? "error" : isValid() && local.showValidationStatus ? "valid" : local.disabled ? "disabled" : "idle"}
          ref={(el) => {
            if (typeof local.ref === "function") {
              local.ref(el);
            } else if (local.ref) {
              (local as any).ref = el;
            }
          }}
          onInput={handleChange}
          onBlur={handleBlur}
          onFocus={handleFocus}
        />

        <div class="form-input-actions">
          <Show when={local.type === "password" && local.showTogglePassword}>
            <button
              type="button"
              class="form-input-action"
              data-state={showPassword() ? "visible" : "hidden"}
              onClick={togglePassword}
              aria-label={showPassword() ? "Hide password" : "Show password"}
              disabled={local.disabled}
            >
              <Show when={showPassword()} fallback={<Eye size={local.iconSize ?? 14} />}>
                <EyeOff size={local.iconSize ?? 14} />
              </Show>
            </button>
          </Show>

          <Show when={local.showValidationStatus && touched()}>
            <Show when={invalid()}>
              <div class="form-input-status-icon" data-state="error">
                <X size={local.iconSize ?? 14} />
              </div>
            </Show>
            <Show when={isValid()}>
              <div class="form-input-status-icon" data-state="valid">
                <Check size={local.iconSize ?? 14} />
              </div>
            </Show>
          </Show>
        </div>
      </div>

      <Show when={local.invalid === undefined && error()}>
        <div
          id={errorId()}
          class="form-input-error"
          role="alert"
        >
          {error()}
        </div>
      </Show>
    </div>
  );
}

export type FormTextareaProps = {
  invalid?: boolean;
  ariaDescribedBy?: string;
  size?: ControlSize;
  iconSize?: number;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  readonly?: boolean;
  required?: boolean;
  minLength?: number;
  maxLength?: number;
  rows?: number;
  resize?: "none" | "vertical" | "horizontal" | "both";
  validation?: ValidationRule[];
  validateOnBlur?: boolean;
  validateOnChange?: boolean;
  showValidationStatus?: boolean;
  class?: string;
  name?: string;
  id?: string;
  ariaLabel?: string;
  ref?: HTMLTextAreaElement | ((el: HTMLTextAreaElement) => void);
  onBlur?: (event: FocusEvent) => void;
  onFocus?: (event: FocusEvent) => void;
};

export function FormTextarea(props: FormTextareaProps) {
  const [local, others] = splitProps(props, [
    "invalid",
    "ariaDescribedBy",
    "size",
    "iconSize",
    "value",
    "onChange",
    "placeholder",
    "disabled",
    "readonly",
    "required",
    "minLength",
    "maxLength",
    "rows",
    "resize",
    "validation",
    "validateOnBlur",
    "validateOnChange",
    "showValidationStatus",
    "class",
    "name",
    "id",
    "ariaLabel",
    "ref",
    "onBlur",
    "onFocus",
  ]);

  const [touched, setTouched] = createSignal(false);
  const [error, setError] = createSignal("");
  const validId = createUniqueId();
  const errorId = () => `${local.id || local.name || validId}-error`;
  const invalid = () => local.invalid ?? Boolean(error());
  const describedBy = () => [local.ariaDescribedBy, local.invalid === undefined && error() && errorId()].filter(Boolean).join(" ") || undefined;

  const isValid = createMemo(() => {
    if (!touched() || invalid()) {
      return false;
    }
    return local.value.length > 0;
  });

  const validate = (value: string): string => {
    const message = validateTextLength(value, local);
    if (message) return message;

    return validateRules(value, local.validation);
  };

  const handleChange = (event: Event & { currentTarget: HTMLTextAreaElement }) => {
    const newValue = event.currentTarget.value;
    local.onChange(newValue);

    if (local.invalid === undefined && local.validateOnChange && touched()) {
      setError(validate(newValue));
    }
  };

  const handleBlur = (event: FocusEvent) => {
    setTouched(true);
    if (local.invalid === undefined && local.validateOnBlur !== false) setError(validate(local.value));

    if (local.onBlur) {
      local.onBlur(event);
    }
  };

  const handleFocus = (event: FocusEvent) => {
    if (local.onFocus) {
      local.onFocus(event);
    }
  };

  const resizeStyle = createMemo(() => {
    switch (local.resize) {
      case "none":
        return "resize: none";
      case "vertical":
        return "resize: vertical";
      case "horizontal":
        return "resize: horizontal";
      case "both":
        return "resize: both";
      default:
        return "resize: vertical";
    }
  });

  return (
    <div class={classNames("form-textarea-wrapper", local.class)} data-icon-size={local.iconSize ?? 14}>
      <div class="form-textarea-control">
        <textarea
          {...others}
          value={local.value}
          placeholder={local.placeholder}
          disabled={local.disabled}
          readonly={local.readonly}
          required={local.required}
          minLength={local.minLength}
          maxLength={local.maxLength}
          rows={local.rows || 4}
          name={local.name}
          id={local.id}
          aria-label={local.ariaLabel}
          aria-invalid={invalid()}
          aria-describedby={describedBy()}
          class="textarea"
          data-size={local.size ?? "md"}
          data-state={invalid() ? "error" : isValid() && local.showValidationStatus ? "valid" : local.disabled ? "disabled" : "idle"}
          style={resizeStyle()}
          ref={(el) => {
            if (typeof local.ref === "function") {
              local.ref(el);
            } else if (local.ref) {
              (local as any).ref = el;
            }
          }}
          onInput={handleChange}
          onBlur={handleBlur}
          onFocus={handleFocus}
        />

        <Show when={local.showValidationStatus && touched()}>
          <div class="form-textarea-status">
            <Show when={invalid()}>
              <div class="form-textarea-status-icon" data-state="error">
                <X size={local.iconSize ?? 14} />
              </div>
            </Show>
            <Show when={isValid()}>
              <div class="form-textarea-status-icon" data-state="valid">
                <Check size={local.iconSize ?? 14} />
              </div>
            </Show>
          </div>
        </Show>
      </div>

      <Show when={local.invalid === undefined && error()}>
        <div
          id={errorId()}
          class="form-textarea-error"
          role="alert"
        >
          {error()}
        </div>
      </Show>
    </div>
  );
}
