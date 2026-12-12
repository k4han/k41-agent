import {
  JSX,
  Show,
  createEffect,
  createUniqueId,
  onCleanup,
} from "solid-js";
import { Portal } from "solid-js/web";
import { X } from "lucide-solid";
import { iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import { useBodyScrollLock } from "@/lib/useBodyScrollLock";

export type DialogSize = ControlSize | "xl" | "full";
export type DialogVariant = "default" | "primary" | "danger" | "warning" | "success";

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
  let dialogRef: HTMLElement | undefined;
  let previousFocusedElement: HTMLElement | null = null;
  let isBackdropTarget = false;

  const titleId = createUniqueId();
  const descId = createUniqueId();

  useBodyScrollLock(() => props.open);

  // Restore focus when the dialog closes.
  createEffect(() => {
    if (props.open) {
      if (typeof document !== "undefined") {
        previousFocusedElement = document.activeElement as HTMLElement | null;
      }
    } else {
      if (previousFocusedElement && typeof previousFocusedElement.focus === "function") {
        previousFocusedElement.focus();
        previousFocusedElement = null;
      }
    }
  });

  // Escape key and Focus Trap listener
  createEffect(() => {
    if (!props.open || typeof window === "undefined") return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && (props.closeOnEscape ?? true)) {
        event.preventDefault();
        event.stopPropagation();
        props.onClose();
        return;
      }

      if (event.key === "Tab" && dialogRef) {
        const focusableElements = dialogRef.querySelectorAll<HTMLElement>(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
        );

        if (!focusableElements || focusableElements.length === 0) {
          event.preventDefault();
          return;
        }

        const firstElement = focusableElements[0];
        const lastElement = focusableElements[focusableElements.length - 1];

        if (event.shiftKey) {
          if (document.activeElement === firstElement) {
            event.preventDefault();
            lastElement.focus();
          }
        } else {
          if (document.activeElement === lastElement) {
            event.preventDefault();
            firstElement.focus();
          }
        }
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    onCleanup(() => window.removeEventListener("keydown", handleKeyDown));
  });

  // Focus the first interactive element or close button upon open
  createEffect(() => {
    if (props.open && dialogRef) {
      const timer = setTimeout(() => {
        if (!dialogRef) return;
        const initialFocus = dialogRef.querySelector<HTMLElement>("[autofocus]")
          ?? dialogRef.querySelector<HTMLElement>(
            'input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled]), .dialog-close-btn, button:not([disabled])',
          );
        initialFocus?.focus();
      }, 40);
      onCleanup(() => clearTimeout(timer));
    }
  });

  const handleBackdropMouseDown = (event: MouseEvent) => {
    isBackdropTarget = event.target === event.currentTarget;
  };

  const handleBackdropMouseUp = (event: MouseEvent) => {
    if (isBackdropTarget && event.target === event.currentTarget && (props.closeOnBackdrop ?? true)) {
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
            ref={(el) => (dialogRef = el)}
            class={`dialog ${props.class || ""}`}
            data-variant={props.variant ?? "default"}
            data-size={props.size ?? "md"}
            data-icon-size={props.iconSize}
            data-state="open"
            role="dialog"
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

