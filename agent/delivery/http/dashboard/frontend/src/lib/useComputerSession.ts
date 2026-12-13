import { createEffect, createMemo, createSignal, on, onCleanup, onMount } from "solid-js";
import { computerApi, type ComputerState } from "@/lib/computers";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { useRefreshable } from "@/lib/useRefreshable";
import { useVisiblePolling } from "@/lib/useVisiblePolling";
import { WORKSPACE_IDLE_POLL_MS } from "@/lib/workspaceRefresh";

export function useComputerSession(backend: () => string, locator: () => string, visible: () => boolean) {
  const [state, setState] = createSignal<ComputerState | null>(null);
  const scope = createMemo(() => backend() && locator() ? [backend(), locator()] as const : undefined);
  const { refresh, invalidate, cancelScheduled } = useRefreshable({
    scope, auto: visible,
    fetcher: ([currentBackend, currentLocator], signal) => computerApi.status(currentBackend, currentLocator, signal),
    onResult: (result) => setState(result),
    onScopeChange: () => setState(null),
  });
  useVisiblePolling({
    intervalMs: () => visible() && scope() ? WORKSPACE_IDLE_POLL_MS : 0,
    immediate: true, onTick: () => refresh(),
  });
  createEffect(on(visible, (isVisible) => { if (!isVisible) cancelScheduled(); }));
  onMount(() => {
    const changed = (event: Event) => {
      const detail = (event as CustomEvent<{ backend?: string; locator?: string; reset?: boolean }>).detail;
      if (!detail || detail.backend === backend() && detail.locator === locator()) {
        if (detail?.reset) setState(previous => previous ? { ...previous, running: false } : previous);
        invalidate();
      }
    };
    window.addEventListener(CUSTOM_DOM_EVENTS.COMPUTER_SESSION_CHANGED, changed);
    window.addEventListener(CUSTOM_DOM_EVENTS.SESSIONS_RECONNECTED, changed);
    onCleanup(() => {
      window.removeEventListener(CUSTOM_DOM_EVENTS.COMPUTER_SESSION_CHANGED, changed);
      window.removeEventListener(CUSTOM_DOM_EVENTS.SESSIONS_RECONNECTED, changed);
    });
  });
  return { state, refresh, invalidate };
}
