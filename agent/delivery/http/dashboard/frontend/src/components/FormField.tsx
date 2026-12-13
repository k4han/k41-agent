import { createMemo, JSX, Show, splitProps } from "solid-js";
import { CircleAlert, HelpCircle } from "lucide-solid";

import { classNames } from "@/lib/utils";

export type FormFieldProps = {
  id?: string;
  label: string;
  error?: string;
  helper?: string;
  required?: boolean;
  class?: string;
  labelClass?: string;
  labelGroupClass?: string;
  labelAccessory?: JSX.Element;
  inputClass?: string;
  children: JSX.Element;
};

export function FormField(props: FormFieldProps) {
  const [local] = splitProps(props, [
    "id",
    "label",
    "error",
    "helper",
    "required",
    "class",
    "labelClass",
    "labelGroupClass",
    "labelAccessory",
    "inputClass",
    "children",
  ]);

  const hasError = createMemo(() => Boolean(local.error));
  const hasHelper = createMemo(() => Boolean(local.helper));
  const labelText = () => (
    <>
      {local.label}
      <Show when={local.required}>
        <span class="form-field-required" aria-label="required">*</span>
      </Show>
    </>
  );
  const label = () => (
    <Show when={local.label}>
      <Show
        when={local.id}
        fallback={<span class={classNames("form-field-label", local.labelClass)}>{labelText()}</span>}
      >
        <label class={classNames("form-field-label", local.labelClass)} for={local.id}>
          {labelText()}
        </label>
      </Show>
      {local.labelAccessory}
    </Show>
  );

  return (
    <div class={classNames("form-field", local.class)} data-state={hasError() ? "error" : "idle"}>
      <Show when={local.labelGroupClass} fallback={label()}>
        <div class={local.labelGroupClass}>{label()}</div>
      </Show>
      <div class={classNames("form-field-input", local.inputClass)}>{local.children}</div>
      <Show when={hasError()}>
        <div id={local.id ? `${local.id}-error` : undefined} class="form-field-error" role="alert">
          <CircleAlert size={12} />
          <span>{local.error}</span>
        </div>
      </Show>
      <Show when={hasHelper() && !hasError()}>
        <div id={local.id ? `${local.id}-helper` : undefined} class="form-field-helper">
          <HelpCircle size={12} />
          <span>{local.helper}</span>
        </div>
      </Show>
    </div>
  );
}

export type FormFieldGroupProps = {
  title?: string;
  description?: string;
  class?: string;
  children: JSX.Element;
};

export function FormFieldGroup(props: FormFieldGroupProps) {
  return (
    <div class={classNames("form-field-group", props.class)}>
      <Show when={props.title}>
        <div class="form-field-group-header">
          <h3 class="form-field-group-title">{props.title}</h3>
          <Show when={props.description}>
            <p class="form-field-group-description">{props.description}</p>
          </Show>
        </div>
      </Show>
      <div class="form-field-group-body">{props.children}</div>
    </div>
  );
}

export type FormFieldInlineProps = {
  id?: string;
  label: string;
  error?: string;
  helper?: string;
  required?: boolean;
  class?: string;
  children: JSX.Element;
};

export function FormFieldInline(props: FormFieldInlineProps) {
  const [local] = splitProps(props, [
    "id",
    "label",
    "error",
    "helper",
    "required",
    "class",
    "children",
  ]);

  const hasError = createMemo(() => Boolean(local.error));
  const hasHelper = createMemo(() => Boolean(local.helper));

  return (
    <div class={classNames("form-field-inline", local.class)} data-state={hasError() ? "error" : "idle"}>
      <label class="form-field-inline-label" for={local.id}>
        {local.label}
        <Show when={local.required}>
          <span class="form-field-required" aria-label="required">
            *
          </span>
        </Show>
      </label>
      <div class="form-field-inline-content">
        <div class="form-field-inline-input">{local.children}</div>
        <Show when={hasError()}>
          <div class="form-field-error" data-variant="inline" role="alert">
            <CircleAlert size={12} />
            <span>{local.error}</span>
          </div>
        </Show>
        <Show when={hasHelper() && !hasError()}>
          <div class="form-field-helper" data-variant="inline">
            <HelpCircle size={12} />
            <span>{local.helper}</span>
          </div>
        </Show>
      </div>
    </div>
  );
}
