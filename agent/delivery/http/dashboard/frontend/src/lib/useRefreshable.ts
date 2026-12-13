import { createEffect, on, onCleanup, type Accessor } from "solid-js";
import { createRefreshQueue, WORKSPACE_REFRESH_DELAY_MS } from "@/lib/workspaceRefresh";

export function createRefreshDebounce(refresh: () => void) {
  let timer: number | undefined;
  const clear = () => {
    if (timer !== undefined) window.clearTimeout(timer);
    timer = undefined;
  };
  const schedule = () => {
    if (timer !== undefined) return;
    timer = window.setTimeout(() => {
      timer = undefined;
      refresh();
    }, WORKSPACE_REFRESH_DELAY_MS);
  };
  onCleanup(clear);
  return { clear, schedule };
}

export function useRefreshable<Key, Data>(options: {
  scope: Accessor<Key | undefined>;
  fetcher: (scope: Key, signal: AbortSignal) => Promise<Data>;
  onResult: (data: Data, scope: Key) => void;
  onError?: (error: unknown) => void;
  onScopeChange?: () => void;
  auto?: Accessor<boolean>;
}) {
  let queue: ReturnType<typeof createRefreshQueue> | undefined;
  let revision = 0;
  const bumpRevision = () => { revision++; };
  const refresh = (invalidate = false) => queue?.refresh(invalidate) ?? Promise.resolve();
  const debounce = createRefreshDebounce(() => { void refresh(true); });
  const invalidate = () => {
    bumpRevision();
    if (queue && (options.auto?.() ?? true)) debounce.schedule();
  };
  createEffect(on(options.scope, (scope) => {
    options.onScopeChange?.();
    if (scope === undefined) return;
    const controller = new AbortController();
    const current = createRefreshQueue(async () => {
      const requestRevision = revision;
      const isCurrent = () => !controller.signal.aborted && options.scope() === scope && requestRevision === revision;
      try {
        const result = await options.fetcher(scope, controller.signal);
        if (isCurrent()) options.onResult(result, scope);
      } catch (error) {
        if (isCurrent()) options.onError?.(error);
      }
    });
    queue = current;
    if (options.auto?.() ?? true) void current.refresh();
    onCleanup(() => {
      controller.abort();
      current.dispose();
      if (queue === current) queue = undefined;
      debounce.clear();
    });
  }));
  return { refresh, invalidate, bumpRevision, cancelScheduled: debounce.clear };
}
