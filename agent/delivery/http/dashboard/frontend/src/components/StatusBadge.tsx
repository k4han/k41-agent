import { type JSXElement } from "solid-js";
import { iconSizeStyle, type ControlSize } from "@/components/controlAppearance";

export type BadgeVariant = "default" | "info" | "success" | "danger" | "warning" | "muted";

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
  children?: JSXElement;
}) {
  return (
    <span
      class="badge"
      data-state={props.status}
      data-variant={props.variant ?? statusVariant(props.status)}
      data-size={props.size ?? "md"}
      data-icon-size={props.iconSize}
      style={iconSizeStyle(props.iconSize)}
    >
      {props.children || props.status}
    </span>
  );
}
