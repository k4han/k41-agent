import { Show, createMemo, type JSX } from "solid-js";
import { A } from "@solidjs/router";

import type { ShortcutAction } from "@/lib/keyboardShortcuts";
import { Button } from "@/components/Button";

export function EmptyState(props: {
  icon?: JSX.Element;
  title?: string;
  message?: string;
  panel?: boolean;
  hint?: string;
  href?: string;
  action?: JSX.Element;
  shortcutAction?: ShortcutAction;
  onAction?: () => void;
  children?: JSX.Element;
}) {
  const cta = createMemo(() =>
    props.href && typeof props.action === "string" && props.action
      ? { href: props.href, label: props.action }
      : undefined,
  );

  return (
    <div class={props.panel ? "panel empty-state" : "empty-state"} data-state="empty" data-variant={props.panel ? "panel" : "default"}>
      <Show when={props.icon}>
        <div class="empty-state-icon" aria-hidden="true">{props.icon}</div>
      </Show>
      <div class="empty-state-message">{props.title ?? props.message}</div>
      <Show when={props.hint}>
        <div class="empty-state-hint">{props.hint}</div>
      </Show>
      <Show when={cta()}>
        {(ctaValue) => (
          <A class="btn empty-state-action" data-size="sm" href={ctaValue().href} data-shortcut-action={props.shortcutAction}>
            {ctaValue().label}
          </A>
        )}
      </Show>
      <Show when={!props.href && props.action && props.onAction}>
        <Button
          class="empty-state-action"
          variant="primary"
          size="sm"
          type="button"
          onClick={props.onAction}
          data-shortcut-action={props.shortcutAction}
        >
          {props.action}
        </Button>
      </Show>
      <Show when={props.action && typeof props.action !== "string"}>
        <div class="empty-state-actions">{props.action}</div>
      </Show>
      <Show when={props.children}>
        {props.children}
      </Show>
    </div>
  );
}
