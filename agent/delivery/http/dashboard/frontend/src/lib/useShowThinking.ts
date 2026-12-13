import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { createPersistentSignal } from "@/lib/persistentSignal";
import { STORAGE_KEYS } from "@/lib/storage";

const [showThinking, setShowThinking] = createPersistentSignal({
  key: STORAGE_KEYS.SHOW_THINKING,
  parse: (value) => value !== "false",
  changedEvent: CUSTOM_DOM_EVENTS.SHOW_THINKING_CHANGED,
});
const [autoExpandThinking, setAutoExpandThinking] = createPersistentSignal({
  key: STORAGE_KEYS.AUTO_EXPAND_THINKING,
  parse: (value) => value === "true",
});

/** Shared per-browser preferences for displaying model thinking. */
export function useShowThinking() {
  return {
    showThinking,
    setShowThinking,
    toggleShowThinking: () => setShowThinking(!showThinking()),
    autoExpandThinking,
    toggleAutoExpandThinking: () => setAutoExpandThinking(!autoExpandThinking()),
  };
}
