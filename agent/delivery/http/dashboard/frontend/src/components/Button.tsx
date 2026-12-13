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

type ButtonCommonProps = ButtonAppearanceProps & {
  disabled?: boolean;
  loading?: boolean;
  loadingText?: string;
  icon?: JSX.Element;
  fullWidthOnMobile?: boolean;
  "data-state"?: string;
};

export type ButtonProps = ButtonCommonProps & (
  | (Omit<JSX.ButtonHTMLAttributes<HTMLButtonElement>, "size"> & { href?: never })
  | (JSX.AnchorHTMLAttributes<HTMLAnchorElement> & { href: string })
);

export function Button(props: ButtonProps) {
  const [local, others] = splitProps(props, [
    "href",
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
    "fullWidthOnMobile",
    "data-state",
  ]);

  const disabled = () => local.disabled || local.loading;
  const appearance = {
    get "aria-busy"() { return local.loading || others["aria-busy"]; },
    get class() { return classNames("btn", local.class); },
    get "data-variant"() { return local.variant ?? "default"; },
    get "data-size"() { return local.size ?? "md"; },
    get "data-icon-size"() { return local.iconSize; },
    get "data-icon-only"() { return local.iconOnly ? "true" : undefined; },
    get "data-state"() { return local["data-state"] ?? (local.loading ? "loading" : local.disabled ? "disabled" : "idle"); },
    get "data-full-width-on-mobile"() { return local.fullWidthOnMobile ? "true" : undefined; },
    get style() { return iconSizeStyle(local.iconSize, local.style); },
  };
  const content = () => (
    <>
      <Show when={local.loading} fallback={local.icon}>
        <Loader2 class="spin-icon" size={local.iconSize ?? BUTTON_ICON_SIZE[local.size ?? "md"]} />
      </Show>
      <Show when={local.loading && local.loadingText} fallback={local.loading && local.iconOnly ? undefined : local.children}>
        <span>{local.loadingText}</span>
      </Show>
    </>
  );

  if (local.href !== undefined) {
    const link = others as JSX.AnchorHTMLAttributes<HTMLAnchorElement>;
    const handleClick: JSX.EventHandler<HTMLAnchorElement, MouseEvent> = (event) => {
      if (disabled()) {
        event.preventDefault();
        return;
      }
      const handler = link.onClick;
      if (typeof handler === "function") handler(event);
      else if (handler) handler[0](handler[1], event);
    };

    return (
      <a
        {...link}
        {...appearance}
        href={disabled() ? undefined : local.href}
        role={link.role ?? (disabled() ? "link" : undefined)}
        tabIndex={disabled() ? -1 : link.tabIndex}
        aria-disabled={disabled() ? "true" : link["aria-disabled"]}
        onClick={handleClick}
      >
        {content()}
      </a>
    );
  }

  const button = others as JSX.ButtonHTMLAttributes<HTMLButtonElement>;
  return (
    <button {...button} {...appearance} type={button.type || "button"} disabled={disabled()}>
      {content()}
    </button>
  );
}
