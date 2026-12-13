import { type JSXElement } from "solid-js";
import { iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import type { Tone } from "@/components/tone";
import { classNames } from "@/lib/utils";

export type BadgeVariant = Tone;

function statusVariant(status: string): BadgeVariant {
  if (["running", "in_progress"].includes(status)) return "info";
  if (["completed", "success", "valid", "active"].includes(status)) return "success";
  if (["failed", "error", "invalid"].includes(status)) return "danger";
  if (["pending", "starting", "stopping", "paused", "cancelled"].includes(status)) return "warning";
  return "default";
}

export function StatusBadge(props: {
  status: string;
  variant?: BadgeVariant;
  size?: ControlSize;
  iconSize?: number;
  class?: string;
  title?: string;
  leading?: JSXElement;
  children?: JSXElement;
}) {
  return (
    <span
      class={classNames("badge", props.class)}
      title={props.title}
      data-state={props.status}
      data-variant={props.variant ?? statusVariant(props.status)}
      data-size={props.size ?? "md"}
      data-icon-size={props.iconSize}
      style={iconSizeStyle(props.iconSize)}
    >
      {props.leading}
      {props.children ?? props.status}
    </span>
  );
}
