import { STORAGE_KEYS } from "./storage";
import { usePointerResize } from "@/lib/usePointerResize";
import { createSignal, onCleanup, onMount } from "solid-js";

import {
  CHAT_PANEL_MIN_WIDTH,
  WORKSPACE_EXPLORER_DEFAULT_WIDTH,
  WORKSPACE_EXPLORER_MAX_WIDTH,
  WORKSPACE_EXPLORER_MIN_WIDTH,
} from "@/lib/chatTypes";

export function useWorkspaceExplorer(getShellRef: () => HTMLDivElement | undefined) {
  const [open, setOpen] = createSignal(false);
  const [width, setWidth] = createSignal(WORKSPACE_EXPLORER_DEFAULT_WIDTH);
  const [justResized, setJustResized] = createSignal(false);
  const [fullscreen, setFullscreen] = createSignal(false);
  let justResizedTimer: number | null = null;

  const clampWidth = (value: number, availableWidth = Infinity) => {
    const viewportMax = Math.max(WORKSPACE_EXPLORER_MIN_WIDTH, availableWidth - CHAT_PANEL_MIN_WIDTH);
    const maxWidth = Math.min(WORKSPACE_EXPLORER_MAX_WIDTH, viewportMax);
    return Math.min(maxWidth, Math.max(WORKSPACE_EXPLORER_MIN_WIDTH, Math.round(value)));
  };

  const setExplorerOpen = (next: boolean) => {
    setOpen(next);
    if (!next) {
      setFullscreen(false);
    }
    window.localStorage.setItem(STORAGE_KEYS.WORKSPACE_EXPLORER_OPEN, next ? "open" : "closed");
  };

  const toggle = () => {
    setExplorerOpen(!open());
  };

  const toggleFullscreen = () => {
    setFullscreen((prev) => !prev);
  };

  const applyWidth = (value: number, availableWidth: number) => {
    const nextWidth = clampWidth(value, availableWidth);
    setWidth(nextWidth);
    window.localStorage.setItem(STORAGE_KEYS.WORKSPACE_EXPLORER_WIDTH, String(nextWidth));
  };

  const { resizing, startResize } = usePointerResize({
    enabled: open, bodyClass: "workspace-resizing",
    onStart: (event) => {
      if (!getShellRef()) return;
      event.stopPropagation();
      return (next) => {
        const rect = getShellRef()?.getBoundingClientRect();
        if (rect) applyWidth(rect.right - next.clientX, rect.width);
      };
    },
    onFinish: () => {
      setJustResized(true);
      if (justResizedTimer !== null) window.clearTimeout(justResizedTimer);
      justResizedTimer = window.setTimeout(() => setJustResized(false), 300);
    },
  });

  onMount(() => {
    const savedWidth = Number(window.localStorage.getItem(STORAGE_KEYS.WORKSPACE_EXPLORER_WIDTH));
    if (Number.isFinite(savedWidth) && savedWidth > 0) {
      setWidth(clampWidth(savedWidth));
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      const terminalFocused = event.target instanceof Element && event.target.closest('[data-remote-keyboard="terminal"]');
      if (event.key === "Escape" && fullscreen() && !terminalFocused) {
        event.preventDefault();
        setFullscreen(false);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    onCleanup(() => window.removeEventListener("keydown", handleKeyDown));
  });

  onCleanup(() => {
    if (justResizedTimer !== null) window.clearTimeout(justResizedTimer);
  });

  return { open, width, resizing, justResized, fullscreen, setFullscreen, toggleFullscreen, toggle, startResize };
}
