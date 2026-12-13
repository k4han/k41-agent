import { createPersistentSignal } from "@/lib/persistentSignal";
import { STORAGE_KEYS } from "@/lib/storage";

export type ChatTranscriptDisplayMode = "default" | "compact";

export const CHAT_TRANSCRIPT_DISPLAY_OPTIONS = [
  { value: "default", label: "Default" },
  { value: "compact", label: "Compact" },
];

function displayMode(value: string | null): ChatTranscriptDisplayMode {
  return value === "compact" ? "compact" : "default";
}

const [chatTranscriptDisplayMode, setDisplayMode] = createPersistentSignal({ key: STORAGE_KEYS.CHAT_TRANSCRIPT_DISPLAY, parse: displayMode });
const [showWorkspaceResults, setShowWorkspaceResults] = createPersistentSignal({
  key: STORAGE_KEYS.SHOW_WORKSPACE_RESULTS,
  parse: (value) => value === "true",
});

export { chatTranscriptDisplayMode, showWorkspaceResults, setShowWorkspaceResults };

export function setChatTranscriptDisplayMode(value: string): void {
  setDisplayMode(displayMode(value));
}
