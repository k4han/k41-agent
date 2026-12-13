import { createEffect, createSignal, onCleanup, onMount, untrack, type Accessor } from "solid-js";

export function useDocumentVisibility(): Accessor<boolean> {
  const read = () => typeof document === "undefined" || document.visibilityState !== "hidden";
  const [visible, setVisible] = createSignal(read());
  onMount(() => {
    const update = () => setVisible(read());
    document.addEventListener("visibilitychange", update);
    update();
    onCleanup(() => document.removeEventListener("visibilitychange", update));
  });
  return visible;
}

export function useVisiblePolling(options: {
  intervalMs: Accessor<number>;
  visible?: Accessor<boolean>;
  immediate?: boolean;
  onTick: (signal: AbortSignal) => void | Promise<unknown>;
}) {
  const visible = options.visible ?? useDocumentVisibility();
  createEffect(() => {
    const interval = options.intervalMs();
    if (!interval || !visible()) return;
    const controller = new AbortController();
    let timer: number | undefined;
    const schedule = () => { timer = window.setTimeout(tick, interval); };
    const tick = async () => {
      try {
        await untrack(() => options.onTick(controller.signal));
      } finally {
        if (!controller.signal.aborted) schedule();
      }
    };
    if (options.immediate) void tick();
    else schedule();
    onCleanup(() => {
      controller.abort();
      window.clearTimeout(timer);
    });
  });
}
