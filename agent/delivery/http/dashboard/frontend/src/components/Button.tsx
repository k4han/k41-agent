import { JSX, Show, splitProps } from "solid-js";
import { Loader2 } from "lucide-solid";
import { BUTTON_ICON_SIZE, iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import type { Tone } from "@/components/tone";
import { classNames } from "@/lib/utils";

export type ButtonVariant = Extract<Tone, "default" | "danger" | "warning"> | "primary" | "secondary" | "ghost";
export type ButtonSize = ControlSize;

export type ButtonAppearanceProps = {
  variant?: ButtonVariant;
  size?: ButtonSize;
  iconSize?: number;
  iconOnly?: boolean;
};

export type ButtonProps = Omit<JSX.ButtonHTMLAttributes<HTMLButtonElement>, "size"> & ButtonAppearanceProps & {
  loading?: boolean;
  loadingText?: string;
  icon?: JSX.Element;
  fullWidthOnMobile?: boolean;
  "data-state"?: string;
};

export function Button(props: ButtonProps) {
  const [local, others] = splitProps(props, [
    "loading",
    "disabled",
    "variant",
    "size",
    "iconSize",
    "iconOnly",
    "loadingText",
    "icon",
    "children",
    "class",
    "style",
    "type",
    "fullWidthOnMobile",
    "data-state",
  ]);

  return (
    <button
      {...others}
      type={local.type || "button"}
      disabled={local.disabled || local.loading}
      aria-busy={local.loading ? "true" : others["aria-busy"]}
      class={classNames("btn", local.class)}
      data-variant={local.variant ?? "default"}
      data-size={local.size ?? "md"}
      data-icon-size={local.iconSize}
      data-icon-only={local.iconOnly ? "true" : undefined}
      data-state={local["data-state"] ?? (local.loading ? "loading" : local.disabled ? "disabled" : "idle")}
      data-full-width-on-mobile={local.fullWidthOnMobile ? "true" : undefined}
      style={iconSizeStyle(local.iconSize, local.style)}
    >
      <Show when={local.loading} fallback={local.icon}>
        <Loader2 class="spin-icon" size={local.iconSize ?? BUTTON_ICON_SIZE[local.size ?? "md"]} />
      </Show>
      <Show when={local.loading && local.loadingText} fallback={local.loading && local.iconOnly ? undefined : local.children}>
        <span>{local.loadingText}</span>
      </Show>
    </button>
  );
}
