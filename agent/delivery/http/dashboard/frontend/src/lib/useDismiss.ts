import { createEffect, onCleanup, type Accessor } from "solid-js";

const escapeListeners: ((event: KeyboardEvent) => void)[] = [];

export function useDismiss(options: {
  open: Accessor<boolean>;
  refs: Accessor<HTMLElement | undefined>[];
  enabled?: Accessor<boolean>;
  onDismiss: (reason: "outside" | "escape") => void;
}) {
  createEffect(() => {
    if (!options.open() || options.enabled?.() === false) return;
    const pointerDown = (event: PointerEvent) => {
      if (options.enabled?.() === false) return;
      const path = event.composedPath();
      if (!options.refs.some((ref) => {
        const element = ref();
        return element && path.includes(element);
      })) options.onDismiss("outside");
    };
    const keyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || escapeListeners.at(-1) !== keyDown) return;
      if (options.enabled?.() === false) return;
      event.preventDefault();
      event.stopPropagation();
      options.onDismiss("escape");
    };
    escapeListeners.push(keyDown);
    document.addEventListener("pointerdown", pointerDown);
    document.addEventListener("keydown", keyDown);
    onCleanup(() => {
      escapeListeners.splice(escapeListeners.indexOf(keyDown), 1);
      document.removeEventListener("pointerdown", pointerDown);
      document.removeEventListener("keydown", keyDown);
    });
  });
}
