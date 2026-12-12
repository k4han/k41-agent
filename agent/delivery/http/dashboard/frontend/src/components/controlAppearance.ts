import type { JSX } from "solid-js";

export type ControlSize = "sm" | "md" | "lg";

export const BUTTON_ICON_SIZE: Record<ControlSize, number> = { sm: 14, md: 16, lg: 18 };

export function iconSizeStyle(
  iconSize: number | undefined,
  style?: JSX.CSSProperties | string,
): JSX.CSSProperties | string | undefined {
  if (iconSize === undefined) return style;
  const value = `${iconSize}px`;
  if (typeof style === "string") return `${style};--control-icon-size:${value}`;
  return { ...style, "--control-icon-size": value };
}
