import { createEffect, createSignal, onCleanup, type Accessor } from "solid-js";

export function usePointerResize(options: {
  enabled: Accessor<boolean>;
  bodyClass: string;
  onStart: (event: PointerEvent) => ((event: PointerEvent) => void) | undefined;
  onFinish?: () => void;
}) {
  const [resizing, setResizing] = createSignal(false);
  let stop: ((notify: boolean) => void) | undefined;
  const startResize = (event: PointerEvent) => {
    if (!options.enabled() || event.button !== 0 || !event.isPrimary) return;
    const resize = options.onStart(event);
    if (!resize) return;
    event.preventDefault();
    stop?.(false);
    const handle = event.currentTarget as HTMLElement;
    const pointerId = event.pointerId;
    try { handle.setPointerCapture(pointerId); } catch { /* Window listeners cover releases without capture. */ }
    setResizing(true);
    document.body.classList.add(options.bodyClass);

    const move = (next: PointerEvent) => {
      if (next.pointerId === pointerId) resize(next);
    };
    const finish = (next: PointerEvent) => {
      if (next.pointerId === pointerId) stop?.(true);
    };
    const blur = () => stop?.(true);
    stop = (notify) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", finish);
      window.removeEventListener("blur", blur);
      handle.removeEventListener("lostpointercapture", finish);
      stop = undefined;
      if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId);
      setResizing(false);
      document.body.classList.remove(options.bodyClass);
      if (notify) options.onFinish?.();
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", finish);
    window.addEventListener("pointercancel", finish);
    window.addEventListener("blur", blur);
    handle.addEventListener("lostpointercapture", finish);
  };
  createEffect(() => {
    if (!options.enabled()) stop?.(false);
  });
  onCleanup(() => stop?.(false));

  return { resizing, startResize };
}
