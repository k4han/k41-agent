import { createMemo, createSignal, onCleanup, onMount, type Accessor } from "solid-js";

import { STORAGE_KEYS } from "@/lib/storage";
import { usePointerResize } from "@/lib/usePointerResize";

const DEFAULT_WIDTH = 290;
const MIN_WIDTH = 240;

export function useSidebarResize(enabled: Accessor<boolean>) {
  const savedWidth = Number(window.localStorage.getItem(STORAGE_KEYS.SIDEBAR_WIDTH));
  const [preferredWidth, setPreferredWidth] = createSignal(
    Number.isFinite(savedWidth) && savedWidth > 0 ? savedWidth : DEFAULT_WIDTH,
  );
  const [viewportWidth, setViewportWidth] = createSignal(window.innerWidth);
  const maxWidth = createMemo(() => Math.max(MIN_WIDTH, Math.floor(viewportWidth() / 4)));
  const clampWidth = (value: number) => Math.max(MIN_WIDTH, Math.min(maxWidth(), Math.round(value)));
  const width = createMemo(() => clampWidth(preferredWidth()));

  const applyWidth = (value: number) => {
    const next = clampWidth(value);
    setPreferredWidth(next);
    window.localStorage.setItem(STORAGE_KEYS.SIDEBAR_WIDTH, String(next));
  };

  const { resizing, startResize } = usePointerResize({
    enabled, bodyClass: "sidebar-resizing",
    onStart: (event) => {
      const startX = event.clientX;
      const startWidth = width();
      return (next) => applyWidth(startWidth + next.clientX - startX);
    },
  });

  const handleKeyDown = (event: KeyboardEvent) => {
    if (!enabled()) return;
    const step = event.shiftKey ? 32 : 16;
    const next = {
      ArrowLeft: width() - step,
      ArrowRight: width() + step,
      Home: MIN_WIDTH,
      End: maxWidth(),
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    applyWidth(next);
  };

  onMount(() => {
    const handleResize = () => setViewportWidth(window.innerWidth);
    window.addEventListener("resize", handleResize);
    onCleanup(() => window.removeEventListener("resize", handleResize));
  });

  return { width, minWidth: MIN_WIDTH, maxWidth, resizing, startResize, handleKeyDown, reset: () => applyWidth(DEFAULT_WIDTH) };
}
