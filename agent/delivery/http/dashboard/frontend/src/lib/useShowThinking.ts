import { createSignal } from "solid-js";

import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { STORAGE_KEYS } from "@/lib/uiConstants";

function readPreference(key: string, fallback: boolean): boolean {
  try {
    const saved = window.localStorage.getItem(key);
    return fallback ? saved !== "false" : saved === "true";
  } catch {
    return fallback;
  }
}

const readShowThinking = () => readPreference(STORAGE_KEYS.SHOW_THINKING, true);
const readAutoExpandThinking = () => readPreference(STORAGE_KEYS.AUTO_EXPAND_THINKING, false);
const [showThinking, setShowThinkingSignal] = createSignal(readShowThinking());
const [autoExpandThinking, setAutoExpandThinkingSignal] = createSignal(readAutoExpandThinking());

if (typeof window !== "undefined") {
  const refresh = () => setShowThinkingSignal(readShowThinking());
  window.addEventListener(CUSTOM_DOM_EVENTS.SHOW_THINKING_CHANGED, refresh);
  // Keep other tabs of the dashboard in sync with the latest choice.
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEYS.SHOW_THINKING || event.key === null) refresh();
    if (event.key === STORAGE_KEYS.AUTO_EXPAND_THINKING || event.key === null) {
      setAutoExpandThinkingSignal(readAutoExpandThinking());
    }
  });
}

function setShowThinking(next: boolean): void {
  setShowThinkingSignal(next);
  try {
    window.localStorage.setItem(STORAGE_KEYS.SHOW_THINKING, String(next));
  } catch {
    return;
  }
  window.dispatchEvent(new Event(CUSTOM_DOM_EVENTS.SHOW_THINKING_CHANGED));
}

function toggleAutoExpandThinking(): void {
  const next = !autoExpandThinking();
  setAutoExpandThinkingSignal(next);
  try {
    window.localStorage.setItem(STORAGE_KEYS.AUTO_EXPAND_THINKING, String(next));
  } catch {
    // Keep the in-memory preference when browser storage is unavailable.
  }
}

/** Shared per-browser preferences for displaying model thinking. */
export function useShowThinking() {
  return {
    showThinking,
    setShowThinking,
    toggleShowThinking: () => setShowThinking(!showThinking()),
    autoExpandThinking,
    toggleAutoExpandThinking,
  };
}
