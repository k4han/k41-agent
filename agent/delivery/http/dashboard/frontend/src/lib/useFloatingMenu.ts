import { createEffect, createSignal, onCleanup, type Accessor } from "solid-js";

import { computeFloatingPosition, fixedContainingBlockOrigin, floatingMenuStyle } from "@/lib/floating";

type PositionOptions = NonNullable<Parameters<typeof computeFloatingPosition>[1]>;

export function useFloatingUpdates(options: {
  open: Accessor<boolean>;
  update: () => void;
  observe?: Accessor<(HTMLElement | undefined)[]>;
  visualViewport?: boolean;
}) {
  createEffect(() => {
    if (!options.open()) return;
    const update = options.update;
    update();
    const observed = options.observe?.();
    const observer = observed && new ResizeObserver(update);
    for (const element of observed ?? []) {
      if (element) observer?.observe(element);
    }
    const viewport = options.visualViewport ? window.visualViewport : undefined;
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    viewport?.addEventListener("resize", update);
    viewport?.addEventListener("scroll", update);
    onCleanup(() => {
      observer?.disconnect();
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
      viewport?.removeEventListener("resize", update);
      viewport?.removeEventListener("scroll", update);
    });
  });
}

export function useFloatingMenu(options: {
  open: Accessor<boolean>;
  anchor: Accessor<HTMLElement | undefined>;
  position?: Accessor<PositionOptions>;
  portalMount?: Accessor<HTMLElement | undefined>;
}) {
  const [style, setStyle] = createSignal<Record<string, string>>({});
  const updatePosition = () => {
    const anchor = options.anchor();
    if (!anchor) return;
    const rect = computeFloatingPosition(anchor, options.position?.());
    const origin = fixedContainingBlockOrigin(options.portalMount?.());
    setStyle(floatingMenuStyle({
      ...rect,
      top: rect.top - origin.top,
      left: rect.left - origin.left,
      bottom: rect.bottom === undefined || origin.height === undefined
        ? rect.bottom
        : rect.bottom - window.innerHeight + origin.top + origin.height,
    }));
  };

  useFloatingUpdates({ open: options.open, update: updatePosition });

  return { style, updatePosition };
}
