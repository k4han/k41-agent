import {
  JSX,
  Show,
  createEffect,
  createSignal,
  createUniqueId,
  onCleanup,
} from "solid-js";
import { Portal } from "solid-js/web";
import { X } from "lucide-solid";
import { Button } from "@/components/Button";
import { iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import type { Tone } from "@/components/tone";
import { useBodyScrollLock } from "@/lib/useBodyScrollLock";
import { useFocusTrap } from "@/lib/useFocusTrap";

export type DialogSize = ControlSize | "xl" | "full";
export type DialogVariant = Extract<Tone, "default" | "danger" | "warning" | "success"> | "primary";

export interface DialogProps {
  open: boolean;
  title: string | JSX.Element;
  /** Accessible name when the title contains interactive content that should not be announced. */
  ariaLabel?: string;
  subtitle?: string | JSX.Element;
  icon?: JSX.Element;
  variant?: DialogVariant;
  size?: DialogSize;
  iconSize?: number;
  class?: string;
  bodyClass?: string;
  headerClass?: string;
  footerClass?: string;
  children: JSX.Element;
  footer?: JSX.Element;
  showCloseButton?: boolean;
  closeOnBackdrop?: boolean;
  closeOnEscape?: boolean;
  onClose: () => void;
}

export function Dialog(props: DialogProps) {
  const [dialogRef, setDialogRef] = createSignal<HTMLElement>();
  let isBackdropTarget = false;

  const titleId = createUniqueId();
  const descId = createUniqueId();

  useBodyScrollLock(() => props.open);
  const isTop = useFocusTrap({
    container: dialogRef,
    active: () => props.open,
    initialFocusDelay: 40,
  });

  createEffect(() => {
    if (!props.open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || !isTop() || props.closeOnEscape === false) return;
      event.preventDefault();
      event.stopPropagation();
      props.onClose();
    };
    window.addEventListener("keydown", handleKeyDown);
    onCleanup(() => window.removeEventListener("keydown", handleKeyDown));
  });

  const handleBackdropMouseDown = (event: MouseEvent) => {
    isBackdropTarget = event.target === event.currentTarget;
  };

  const handleBackdropMouseUp = (event: MouseEvent) => {
    if (isBackdropTarget && event.target === event.currentTarget && isTop() && (props.closeOnBackdrop ?? true)) {
      props.onClose();
    }
    isBackdropTarget = false;
  };

  return (
    <Show when={props.open}>
      <Portal>
        <div
          class="dialog-backdrop"
          onMouseDown={handleBackdropMouseDown}
          onMouseUp={handleBackdropMouseUp}
        >
          <section
            ref={setDialogRef}
            class={`dialog ${props.class || ""}`}
            data-variant={props.variant ?? "default"}
            data-size={props.size ?? "md"}
            data-icon-size={props.iconSize}
            data-state="open"
            role="dialog"
            tabindex={-1}
            aria-modal="true"
            aria-label={props.ariaLabel}
            aria-labelledby={props.ariaLabel ? undefined : titleId}
            aria-describedby={props.subtitle ? descId : undefined}
            onClick={(e) => e.stopPropagation()}
          >
            <header class={`dialog-header ${props.headerClass || ""}`}>
              <div class="dialog-header-leading">
                <Show when={props.icon}>
                  <div class="dialog-header-icon" style={iconSizeStyle(props.iconSize)}>
                    {props.icon}
                  </div>
                </Show>
                <div class="dialog-header-text">
                  <div id={titleId} class="dialog-title panel-title">
                    {props.title}
                  </div>
                  <Show when={props.subtitle}>
                    <div id={descId} class="dialog-subtitle">
                      {props.subtitle}
                    </div>
                  </Show>
                </div>
              </div>
              <Show when={props.showCloseButton ?? true}>
                <Button
                  class="dialog-close-btn"
                  variant="ghost"
                  size="sm"
                  iconOnly
                  onClick={props.onClose}
                  aria-label="Close dialog"
                  title="Close"
                >
                  <X size={15} />
                </Button>
              </Show>
            </header>
            <div class={`dialog-body ${props.bodyClass || ""}`}>{props.children}</div>
            <Show when={props.footer}>
              <footer class={`dialog-footer ${props.footerClass || ""}`}>{props.footer}</footer>
            </Show>
          </section>
        </div>
      </Portal>
    </Show>
  );
}

