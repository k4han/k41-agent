import { createSignal } from "solid-js";

import { STORAGE_KEYS } from "@/lib/uiConstants";

export type ChatTranscriptDisplayMode = "default" | "compact";

export const CHAT_TRANSCRIPT_DISPLAY_OPTIONS = [
  { value: "default", label: "Default" },
  { value: "compact", label: "Compact" },
];

function displayMode(value: string | null): ChatTranscriptDisplayMode {
  return value === "compact" ? "compact" : "default";
}

function readDisplayMode(): ChatTranscriptDisplayMode {
  try {
    return displayMode(window.localStorage.getItem(STORAGE_KEYS.CHAT_TRANSCRIPT_DISPLAY));
  } catch {
    return "default";
  }
}

const [chatTranscriptDisplayMode, setDisplayMode] = createSignal(readDisplayMode());

export { chatTranscriptDisplayMode };

export function setChatTranscriptDisplayMode(value: string): void {
  const mode = displayMode(value);
  setDisplayMode(mode);
  try {
    window.localStorage.setItem(STORAGE_KEYS.CHAT_TRANSCRIPT_DISPLAY, mode);
  } catch {
    // Keep the in-memory preference when browser storage is unavailable.
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEYS.CHAT_TRANSCRIPT_DISPLAY || event.key === null) {
      setDisplayMode(readDisplayMode());
    }
  });
}
