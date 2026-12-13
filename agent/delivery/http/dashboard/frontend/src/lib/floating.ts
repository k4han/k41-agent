export type FloatingPlacement = "top" | "bottom";

export type FloatingRect = {
  top: number;
  left: number;
  width: number;
  maxHeight: number;
  placement: FloatingPlacement;
  bottom?: number;
};

const GAP = 6;
const MIN_MENU_HEIGHT = 120;
const DEFAULT_MAX_HEIGHT = 260;
const VIEWPORT_MARGIN = 8;

export function computeFloatingPosition(
  trigger: HTMLElement,
  options?: {
    preferred?: FloatingPlacement;
    defaultMaxHeight?: number;
    minWidth?: number;
    align?: "left" | "right";
    gap?: number;
    viewportMargin?: number;
  },
): FloatingRect {
  const rect = trigger.getBoundingClientRect();
  const viewportHeight = window.innerHeight;
  const viewportWidth = window.innerWidth;
  const defaultMax = options?.defaultMaxHeight ?? DEFAULT_MAX_HEIGHT;
  const preferred = options?.preferred ?? "bottom";
  const gap = options?.gap ?? GAP;
  const margin = options?.viewportMargin ?? VIEWPORT_MARGIN;
  const spaceBelow = viewportHeight - rect.bottom - margin;
  const spaceAbove = rect.top - margin;

  let placement: FloatingPlacement = preferred;
  if (preferred === "bottom" && spaceBelow < 140 && spaceAbove > spaceBelow) {
    placement = "top";
  } else if (preferred === "top" && spaceAbove < 140 && spaceBelow > spaceAbove) {
    placement = "bottom";
  }

  let maxHeight = defaultMax;
  let top = rect.bottom + gap;
  let bottom: number | undefined;
  if (placement === "top") {
    maxHeight = Math.min(defaultMax, Math.max(MIN_MENU_HEIGHT, spaceAbove - gap));
    bottom = viewportHeight - rect.top + gap;
    top = rect.top - maxHeight - gap;
    if (top < margin) {
      top = margin;
      maxHeight = Math.max(MIN_MENU_HEIGHT, rect.top - margin * 2);
    }
  } else {
    maxHeight = Math.min(defaultMax, Math.max(MIN_MENU_HEIGHT, spaceBelow - gap));
  }

  const minWidth = options?.minWidth ?? rect.width;
  let width = Math.max(rect.width, minWidth);
  const maxAllowedWidth = Math.max(0, viewportWidth - margin * 2);
  width = Math.min(width, maxAllowedWidth);

  let left = options?.align === "right" ? rect.right - width : rect.left;
  if (left + width > viewportWidth - margin) {
    left = Math.max(margin, viewportWidth - width - margin);
  }
  if (left < margin) {
    left = margin;
  }

  return { top, left, width, maxHeight, placement, bottom };
}

export function floatingMenuStyle(rect: FloatingRect): Record<string, string> {
  if (rect.placement === "top" && rect.bottom !== undefined) {
    return {
      top: "auto",
      bottom: `${Math.round(rect.bottom)}px`,
      left: `${Math.round(rect.left)}px`,
      width: `${Math.round(rect.width)}px`,
      "max-height": `${Math.round(rect.maxHeight)}px`,
    };
  }
  return {
    top: `${Math.round(rect.top)}px`,
    bottom: "auto",
    left: `${Math.round(rect.left)}px`,
    width: `${Math.round(rect.width)}px`,
    "max-height": `${Math.round(rect.maxHeight)}px`,
  };
}

function establishesFixedContainingBlock(style: CSSStyleDeclaration): boolean {
  if (style.transform !== "none" || style.translate !== "none"
    || style.rotate !== "none" || style.scale !== "none"
    || style.perspective !== "none" || style.filter !== "none") {
    return true;
  }
  const willChange = (style.willChange || "").toLowerCase();
  if (/(transform|perspective|filter)/.test(willChange)) return true;
  const contain = (style.contain || "").toLowerCase();
  return /(^|\s)(paint|layout|strict|content)(\s|$)/.test(contain);
}

/**
 * position: fixed descendants resolve against the nearest ancestor that
 * establishes a containing block (transform, filter, contain, ...) instead of
 * the viewport. Viewport coordinates must therefore be converted into that
 * ancestor's coordinate space, otherwise the element renders displaced.
 */
export function fixedContainingBlockOrigin(element?: HTMLElement | null): { left: number; top: number; height?: number } {
  let node: HTMLElement | null = element ?? null;
  while (node && node !== document.documentElement) {
    if (establishesFixedContainingBlock(getComputedStyle(node))) {
      const rect = node.getBoundingClientRect();
      // clientLeft/clientTop convert from border box to the padding box,
      // which is the actual containing block for fixed descendants.
      return {
        left: rect.left + node.clientLeft,
        top: rect.top + node.clientTop,
        height: node.clientHeight,
      };
    }
    node = node.parentElement;
  }
  return { left: 0, top: 0, height: undefined };
}
