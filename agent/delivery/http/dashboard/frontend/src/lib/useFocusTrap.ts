import { createEffect, onCleanup, untrack, type Accessor } from "solid-js";

const focusTraps: HTMLElement[] = [];
const focusableSelector = [
  "button",
  "[href]",
  'input:not([type="hidden"])',
  "select",
  "textarea",
  "[tabindex]",
].join(", ");

function getTabStops(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(focusableSelector)).filter(
    (element) => element.tabIndex >= 0
      && !element.matches(":disabled")
      && element.getClientRects().length > 0
      && window.getComputedStyle(element).visibility === "visible",
  );
}

export function useFocusTrap(options: {
  container: Accessor<HTMLElement | undefined>;
  active: Accessor<boolean>;
  initialFocus?: Accessor<HTMLElement | null>;
  initialFocusDelay?: number;
  restoreFocus?: boolean;
}): Accessor<boolean> {
  const isTop = () => {
    const container = options.container();
    return container !== undefined && options.active() && focusTraps.at(-1) === container;
  };

  createEffect(() => {
    if (!options.active()) return;
    const container = options.container();
    if (!container) return;

    const previousFocus = document.activeElement;
    focusTraps.push(container);

    const focusInitialElement = () => {
      if (focusTraps.at(-1) !== container) return;
      const controls = getTabStops(container);
      const initialFocus = untrack(() => options.initialFocus?.())
        ?? controls.find((element) => element.hasAttribute("autofocus"))
        ?? controls[0]
        ?? container;
      initialFocus.focus();
    };

    const handleTab = (event: KeyboardEvent) => {
      if (event.key !== "Tab" || event.defaultPrevented || event.isComposing || !isTop()) return;
      const controls = getTabStops(container);
      const first = controls[0];
      const last = controls.at(-1);
      const focused = document.activeElement;
      if (!first || !container.contains(focused) || focused === container || focused === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last ?? container : first ?? container).focus();
      }
    };

    const timer = options.initialFocusDelay === undefined
      ? undefined
      : window.setTimeout(focusInitialElement, options.initialFocusDelay);
    window.addEventListener("keydown", handleTab);
    onCleanup(() => {
      const wasTop = focusTraps.at(-1) === container;
      focusTraps.splice(focusTraps.lastIndexOf(container), 1);
      window.clearTimeout(timer);
      window.removeEventListener("keydown", handleTab);
      const top = focusTraps.at(-1);
      if (options.restoreFocus !== false && wasTop && previousFocus instanceof HTMLElement
        && previousFocus.isConnected && (!top || top.contains(previousFocus))) {
        previousFocus.focus({ preventScroll: true });
      }
    });

    if (timer === undefined) focusInitialElement();
  });

  return isTop;
}
