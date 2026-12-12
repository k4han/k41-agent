import { For, JSX, Show, splitProps } from "solid-js";
import { Loader2, Check, CircleAlert, RefreshCw } from "lucide-solid";

import type { ButtonAppearanceProps } from "@/components/Button";
import { BUTTON_ICON_SIZE, iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import { classNames } from "@/lib/utils";

const LOADING_ICON_SIZE = { sm: 16, md: 20, lg: 24 };

export type FormLoadingProps = {
  loading?: boolean;
  size?: ControlSize;
  iconSize?: number;
  text?: string;
  class?: string;
};

export function FormLoading(props: FormLoadingProps) {
  const size = () => props.size ?? "md";
  const iconSize = () => props.iconSize ?? LOADING_ICON_SIZE[size()];

  return (
    <Show when={props.loading}>
      <div class={classNames("form-loading", props.class)} data-state="loading" data-size={size()} data-icon-size={iconSize()}>
        <Loader2 class="form-loading-spinner" size={iconSize()} />
        <Show when={props.text}>
          <span class="form-loading-text">{props.text}</span>
        </Show>
      </div>
    </Show>
  );
}

export type FormButtonProps = Omit<JSX.ButtonHTMLAttributes<HTMLButtonElement>, "size"> & ButtonAppearanceProps & {
  loading?: boolean;
  loadingText?: string;
  children: JSX.Element;
};

export function FormButton(props: FormButtonProps) {
  const [local, others] = splitProps(props, [
    "loading", "disabled", "variant", "size", "iconSize", "iconOnly", "loadingText", "children", "class", "style", "type",
  ]);
  const size = () => local.size ?? "md";
  const spinnerSize = () => local.iconSize ?? BUTTON_ICON_SIZE[size()];

  return (
    <button
      {...others}
      type={local.type || "button"}
      disabled={local.disabled || local.loading}
      aria-busy={local.loading ? "true" : others["aria-busy"]}
      class={classNames("form-button", local.class)}
      data-variant={local.variant ?? "primary"}
      data-size={size()}
      data-icon-size={local.iconSize}
      data-icon-only={local.iconOnly ? "true" : undefined}
      data-state={local.loading ? "loading" : local.disabled ? "disabled" : "idle"}
      style={iconSizeStyle(local.iconSize, local.style)}
    >
      <Show when={local.loading}>
        <Loader2 class="form-button-spinner" size={spinnerSize()} />
      </Show>
      <span class="form-button-content">
        {local.loading && local.loadingText ? local.loadingText : local.children}
      </span>
    </button>
  );
}

export type FormStateProps = {
  state: "idle" | "loading" | "success" | "error";
  iconSize?: number;
  loadingText?: string;
  successText?: string;
  errorText?: string;
  onRetry?: () => void;
  class?: string;
};

export function FormState(props: FormStateProps) {
  const iconSize = () => props.iconSize ?? 20;
  const getIcon = () => {
    switch (props.state) {
      case "loading":
        return <Loader2 size={iconSize()} class="form-state-icon" />;
      case "success":
        return <Check size={iconSize()} class="form-state-icon" />;
      case "error":
        return <CircleAlert size={iconSize()} class="form-state-icon" />;
      default:
        return null;
    }
  };

  const getText = () => {
    switch (props.state) {
      case "loading":
        return props.loadingText || "Loading...";
      case "success":
        return props.successText || "Success!";
      case "error":
        return props.errorText || "Something went wrong";
      default:
        return "";
    }
  };

  return (
    <Show when={props.state !== "idle"}>
      <div class={classNames("form-state", props.class)} data-state={props.state} data-icon-size={iconSize()}>
        {getIcon()}
        <span class="form-state-text">{getText()}</span>
        <Show when={props.state === "error" && props.onRetry}>
          <button
            type="button"
            class="form-state-retry"
            onClick={props.onRetry}
            aria-label="Retry"
          >
            <RefreshCw size={14} />
            Retry
          </button>
        </Show>
      </div>
    </Show>
  );
}

export type FormFieldLoadingProps = {
  loading?: boolean;
  iconSize?: number;
  class?: string;
  children: JSX.Element;
};

export function FormFieldLoading(props: FormFieldLoadingProps) {
  return (
    <div
      class={classNames("form-field-loading-wrapper", props.class)}
      data-state={props.loading ? "loading" : "idle"}
      data-icon-size={props.iconSize ?? 16}
    >
      <div class="form-field-loading-content">
        {props.children}
      </div>
      <Show when={props.loading}>
        <div class="form-field-loading-overlay">
          <div class="form-field-loading-spinner">
            <Loader2 size={props.iconSize ?? 16} class="form-field-loading-icon" />
          </div>
        </div>
      </Show>
    </div>
  );
}

export type FormSkeletonProps = {
  lines?: number;
  class?: string;
};

export function FormSkeleton(props: FormSkeletonProps) {
  const lineCount = () => props.lines || 3;

  return (
    <div class={classNames("form-skeleton", props.class)}>
      <For each={Array.from({ length: lineCount() })}>
        {() => (
          <div class="form-skeleton-line" />
        )}
      </For>
    </div>
  );
}

export type FormInputSkeletonProps = {
  class?: string;
  label?: boolean;
  helper?: boolean;
};

export function FormInputSkeleton(props: FormInputSkeletonProps) {
  return (
    <div class={classNames("form-input-skeleton", props.class)}>
      <Show when={props.label}>
        <div class="form-input-skeleton-label" />
      </Show>
      <div class="form-input-skeleton-input" />
      <Show when={props.helper}>
        <div class="form-input-skeleton-helper" />
      </Show>
    </div>
  );
}
