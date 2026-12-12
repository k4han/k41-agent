import { createEffect, createSignal, createUniqueId, JSX, onCleanup, onMount, Show } from "solid-js";
import { Dynamic, Portal } from "solid-js/web";
import { HelpCircle, type LucideIcon } from "lucide-solid";

import { classNames } from "@/lib/utils";

const TOOLTIP_GAP = 8;
const VIEWPORT_MARGIN = 12;

export type InfoTooltipProps = {
  text?: string;
  children?: JSX.Element;
  label?: string;
  class?: string;
  iconSize?: number;
  icon?: LucideIcon;
};

function positionPopover(trigger: HTMLElement, popover: HTMLElement) {
  const anchor = trigger.getBoundingClientRect();
  const rect = popover.getBoundingClientRect();
  const vw = document.documentElement.clientWidth;
  const vh = document.documentElement.clientHeight;

  const centeredLeft = anchor.left + (anchor.width - rect.width) / 2;
  const left = Math.max(VIEWPORT_MARGIN, Math.min(centeredLeft, vw - rect.width - VIEWPORT_MARGIN));

  const belowTop = anchor.bottom + TOOLTIP_GAP;
  const aboveTop = anchor.top - TOOLTIP_GAP - rect.height;
  const top =
    belowTop + rect.height + VIEWPORT_MARGIN <= vh || aboveTop < VIEWPORT_MARGIN
      ? Math.min(belowTop, Math.max(VIEWPORT_MARGIN, vh - rect.height - VIEWPORT_MARGIN))
      : aboveTop;

  popover.style.left = `${left}px`;
  popover.style.top = `${top}px`;
  popover.style.visibility = "visible";
}

export function InfoTooltip(props: InfoTooltipProps) {
  const popoverId = createUniqueId();
  const [open, setOpen] = createSignal(false);
  const [pinned, setPinned] = createSignal(false);

  let triggerRef: HTMLButtonElement | undefined;
  let popoverRef: HTMLDivElement | undefined;
  let openTimer: number | undefined;
  let closeTimer: number | undefined;

  const hasContent = () => Boolean(props.text || props.children);

  const clearTimers = () => {
    window.clearTimeout(openTimer);
    window.clearTimeout(closeTimer);
  };

  const closeImmediate = () => {
    clearTimers();
    setPinned(false);
    setOpen(false);
  };

  const scheduleOpen = (delay: number) => {
    clearTimers();
    if (open()) return;
    openTimer = window.setTimeout(() => setOpen(true), delay);
  };

  const scheduleClose = () => {
    if (pinned()) return;
    clearTimers();
    closeTimer = window.setTimeout(() => setOpen(false), 140);
  };

  const syncPosition = () => {
    if (open() && triggerRef && popoverRef) {
      positionPopover(triggerRef, popoverRef);
    }
  };

  createEffect(() => {
    if (!open()) return;
    queueMicrotask(syncPosition);
  });

  onMount(() => {
    const onPointerDown = (event: PointerEvent) => {
      if (!open()) return;
      const target = event.target as Node | null;
      if (target && (triggerRef?.contains(target) || popoverRef?.contains(target))) {
        return;
      }
      closeImmediate();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && open()) {
        event.stopPropagation();
        closeImmediate();
      }
    };
    const onScrollOrResize = () => {
      if (!open()) return;
      if (pinned()) syncPosition();
      else closeImmediate();
    };

    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("scroll", onScrollOrResize, true);
    window.addEventListener("resize", onScrollOrResize);
    onCleanup(() => {
      clearTimers();
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("scroll", onScrollOrResize, true);
      window.removeEventListener("resize", onScrollOrResize);
    });
  });

  return (
    <Show when={hasContent()}>
      <button
        ref={triggerRef}
        type="button"
        class={classNames("info-tooltip-trigger", props.class)}
        data-icon-size={props.iconSize ?? 14}
        data-state={pinned() ? "pinned" : open() ? "open" : "closed"}
        aria-label={props.label || "More information"}
        aria-expanded={open()}
        aria-controls={open() ? popoverId : undefined}
        onPointerEnter={(event) => {
          if (event.pointerType !== "touch") scheduleOpen(110);
        }}
        onPointerLeave={(event) => {
          if (event.pointerType !== "touch") scheduleClose();
        }}
        onFocus={(event) => {
          if (event.currentTarget.matches(":focus-visible")) scheduleOpen(0);
        }}
        onBlur={(event) => {
          const next = event.relatedTarget as Node | null;
          if (!pinned() && (!next || !popoverRef?.contains(next))) scheduleClose();
        }}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          clearTimers();
          if (pinned()) {
            setPinned(false);
            setOpen(false);
          } else {
            setPinned(true);
            setOpen(true);
          }
        }}
      >
        <Dynamic component={props.icon ?? HelpCircle} size={props.iconSize ?? 14} aria-hidden="true" />
      </button>
      <Show when={open()}>
        <Portal>
          <div
            ref={popoverRef}
            id={popoverId}
            role="tooltip"
            class="info-tooltip-popover"
            style={{ visibility: "hidden" }}
            onPointerEnter={() => clearTimers()}
            onPointerLeave={() => scheduleClose()}
            onClick={(event) => event.stopPropagation()}
          >
            <Show when={props.children} fallback={props.text}>
              {props.children}
            </Show>
          </div>
        </Portal>
      </Show>
    </Show>
  );
}
