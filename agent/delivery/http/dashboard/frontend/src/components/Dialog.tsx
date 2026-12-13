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
import { iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import type { Tone } from "@/components/tone";
import { useBodyScrollLock } from "@/lib/useBodyScrollLock";

const openDialogs: HTMLElement[] = [];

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

  createEffect(() => {
    if (!props.open) return;
    const dialog = dialogRef();
    if (!dialog) return;
    const previousFocus = document.activeElement;
    openDialogs.push(dialog);
    const isTop = () => openDialogs.at(-1) === dialog;

    const focusable = () => Array.from(dialog.querySelectorAll<HTMLElement>(
      'button:not(:disabled), [href], input:not(:disabled):not([type="hidden"]), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
    )).filter((element) => element.tabIndex >= 0 && element.getClientRects().length > 0);

    const handleKeyDown = (event: KeyboardEvent) => {
      if (!isTop() || event.defaultPrevented || event.isComposing) return;
      if (event.key === "Escape" && (props.closeOnEscape ?? true)) {
        event.preventDefault();
        event.stopPropagation();
        props.onClose();
        return;
      }
      if (event.key !== "Tab") return;
      const elements = focusable();
      const first = elements[0];
      const last = elements.at(-1);
      if (!first) {
        event.preventDefault();
        return;
      }
      if (!dialog.contains(document.activeElement) || document.activeElement === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last : first)?.focus();
      }
    };

    const timer = window.setTimeout(() => {
      if (!isTop()) return;
      const elements = focusable();
      const initialFocus = elements.find((element) => element.hasAttribute("autofocus")) ?? elements[0];
      (initialFocus ?? dialog).focus();
    }, 40);
    window.addEventListener("keydown", handleKeyDown);
    onCleanup(() => {
      const wasTop = isTop();
      openDialogs.splice(openDialogs.indexOf(dialog), 1);
      window.clearTimeout(timer);
      window.removeEventListener("keydown", handleKeyDown);
      const top = openDialogs.at(-1);
      if (wasTop && previousFocus instanceof HTMLElement && previousFocus.isConnected && (!top || top.contains(previousFocus))) {
        previousFocus.focus({ preventScroll: true });
      }
    });
  });

  const handleBackdropMouseDown = (event: MouseEvent) => {
    isBackdropTarget = event.target === event.currentTarget;
  };

  const handleBackdropMouseUp = (event: MouseEvent) => {
    if (isBackdropTarget && event.target === event.currentTarget && openDialogs.at(-1) === dialogRef() && (props.closeOnBackdrop ?? true)) {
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
                <button
                  class="dialog-close-btn"
                  type="button"
                  onClick={props.onClose}
                  aria-label="Close dialog"
                  title="Close"
                >
                  <X size={15} />
                </button>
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

