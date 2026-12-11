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

function readShowWorkspaceResults(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEYS.SHOW_WORKSPACE_RESULTS) === "true";
  } catch {
    return false;
  }
}

const [chatTranscriptDisplayMode, setDisplayMode] = createSignal(readDisplayMode());
const [showWorkspaceResults, setWorkspaceResultsVisibility] = createSignal(readShowWorkspaceResults());

export { chatTranscriptDisplayMode, showWorkspaceResults };

export function setChatTranscriptDisplayMode(value: string): void {
  const mode = displayMode(value);
  setDisplayMode(mode);
  try {
    window.localStorage.setItem(STORAGE_KEYS.CHAT_TRANSCRIPT_DISPLAY, mode);
  } catch {
    // Keep the in-memory preference when browser storage is unavailable.
  }
}

export function setShowWorkspaceResults(show: boolean): void {
  setWorkspaceResultsVisibility(show);
  try {
    window.localStorage.setItem(STORAGE_KEYS.SHOW_WORKSPACE_RESULTS, String(show));
  } catch {
    // Keep the in-memory preference when browser storage is unavailable.
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEYS.CHAT_TRANSCRIPT_DISPLAY || event.key === null) {
      setDisplayMode(readDisplayMode());
    }
    if (event.key === STORAGE_KEYS.SHOW_WORKSPACE_RESULTS || event.key === null) {
      setWorkspaceResultsVisibility(readShowWorkspaceResults());
    }
  });
}
