import { A } from "@solidjs/router";
import { For, Show, type JSXElement } from "solid-js";
import type { Tone } from "@/components/tone";

export function MetricCard(props: {
  value: JSXElement;
  label: string;
  tone?: Extract<Tone, "info" | "warning" | "danger"> | "neutral";
  href?: string;
}) {
  const card = () => (
    <div class={props.tone ? `panel metric metric-card metric-${props.tone}` : "panel metric"}>
      <div class="metric-value">{props.value}</div>
      <div class="metric-label">{props.label}</div>
    </div>
  );
  return (
    <Show when={props.href} fallback={card()}>
      {(href) => <A class="metric-link" href={href()}>{card()}</A>}
    </Show>
  );
}

export function MetricsRow(props: { children: JSXElement }) {
  return <div class="grid-3">{props.children}</div>;
}

export function MetricGrid(props: {
  items: { value: JSXElement; label: string }[];
}) {
  return (
    <MetricsRow>
      <For each={props.items}>
        {(item) => <MetricCard value={item.value} label={item.label} />}
      </For>
    </MetricsRow>
  );
}
