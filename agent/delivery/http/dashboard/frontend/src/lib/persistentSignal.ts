import { createSignal } from "solid-js";

const refreshPreferences = new Map<string, () => void>();

function handleStorage(event: StorageEvent) {
  if (event.key === null) refreshPreferences.forEach((refresh) => refresh());
  else refreshPreferences.get(event.key)?.();
}

// Browser preferences with one shared value per module and tab.
export function createPersistentSignal<T>(options: {
  key: string;
  parse: (value: string | null) => T;
  serialize?: (value: T) => string;
  changedEvent?: string;
}) {
  const read = () => {
    try {
      return options.parse(window.localStorage.getItem(options.key));
    } catch {
      return options.parse(null);
    }
  };
  const [value, setValue] = createSignal(read());
  if (typeof window !== "undefined") {
    const refresh = () => setValue(() => read());
    if (!refreshPreferences.size) window.addEventListener("storage", handleStorage);
    refreshPreferences.set(options.key, refresh);
    if (options.changedEvent) window.addEventListener(options.changedEvent, refresh);
  }

  const set = (next: T) => {
    setValue(() => next);
    try {
      window.localStorage.setItem(options.key, options.serialize?.(next) ?? String(next));
    } catch {
      return;
    }
    if (options.changedEvent) window.dispatchEvent(new Event(options.changedEvent));
  };
  return [value, set] as const;
}
