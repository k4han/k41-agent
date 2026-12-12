import { ChevronDown } from "lucide-solid";
import { createEffect, createMemo, createSelector, createSignal, For, JSX, onCleanup, onMount, Show } from "solid-js";
import { Portal } from "solid-js/web";

import { iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import { computeFloatingPosition, fixedContainingBlockOrigin, type FloatingPlacement } from "@/lib/floating";
import { classNames } from "@/lib/utils";

export type SelectControlOption = {
  value: string;
  label: string;
  shortLabel?: string;
  disabled?: boolean;
  title?: string;
  icon?: JSX.Element;
  class?: string;
  variant?: "default" | "warning";
};

export function SelectControl(props: {
  value: string;
  options: SelectControlOption[];
  onChange: (value: string) => void;
  ariaLabel: string;
  class?: string;
  disabled?: boolean;
  icon?: JSX.Element;
  size?: ControlSize;
  iconSize?: number;
  title?: string;
  style?: JSX.CSSProperties | string;
  align?: "left" | "right";
  portalMount?: HTMLElement;
}) {
  const [open, setOpen] = createSignal(false);
  const [menuPos, setMenuPos] = createSignal<{
    top?: number;
    bottom?: number;
    left: number;
    width: number;
    maxHeight: number;
    placement: FloatingPlacement;
  }>({
    top: 0,
    left: 0,
    width: 0,
    maxHeight: 260,
    placement: "bottom",
  });
  let controlRef: HTMLDivElement | undefined;
  let triggerRef: HTMLButtonElement | undefined;
  let menuRef: HTMLDivElement | undefined;

  const resolveAlign = (): "left" | "right" => {
    if (props.align) return props.align;
    const anchor = triggerRef ?? controlRef;
    if (anchor) {
      const rect = anchor.getBoundingClientRect();
      if (rect.left < window.innerWidth / 2) {
        return "left";
      }
    }
    return "right";
  };

  const updateMenuPosition = (force = false) => {
    if (!triggerRef || (!open() && !force)) return;
    const prefersTop = Boolean(controlRef?.closest(".chat-agent-picker, .chat-composer"));
    const rect = computeFloatingPosition(triggerRef, {
      preferred: prefersTop ? "top" : "bottom",
      defaultMaxHeight: 260,
      minWidth: 220,
      align: resolveAlign(),
    });
    // When the portal mount lives inside a transformed ancestor (for example
    // the centered project popover), position: fixed coordinates resolve
    // against that ancestor instead of the viewport, so subtract its origin.
    const origin = fixedContainingBlockOrigin(props.portalMount);
    if (rect.placement === "top" && rect.bottom !== undefined) {
      const bottom = origin.height !== undefined
        ? origin.height - (triggerRef.getBoundingClientRect().top - origin.top) + 6
        : rect.bottom;
      setMenuPos({
        bottom,
        left: rect.left - origin.left,
        width: rect.width,
        maxHeight: rect.maxHeight,
        placement: "top",
      });
    } else {
      setMenuPos({
        top: rect.top - origin.top,
        left: rect.left - origin.left,
        width: rect.width,
        maxHeight: rect.maxHeight,
        placement: "bottom",
      });
    }
  };

  createEffect(() => {
    if (!open()) return;
    updateMenuPosition();
    const handler = () => updateMenuPosition();
    window.addEventListener("scroll", handler, true);
    window.addEventListener("resize", handler);
    onCleanup(() => {
      window.removeEventListener("scroll", handler, true);
      window.removeEventListener("resize", handler);
    });
  });

  const selectedOption = createMemo(() =>
    props.options.find((option) => option.value === props.value),
  );
  const selectedLabel = createMemo(() => selectedOption()?.label || props.value || "");
  const isSelected = createSelector(() => props.value);

  const close = () => setOpen(false);
  const toggle = () => {
    if (!props.disabled) {
      const next = !open();
      if (next) {
        updateMenuPosition(true);
      }
      setOpen(next);
    }
  };

  const focusOption = (index: number) => {
    if (!menuRef) return;
    const items = Array.from(menuRef.querySelectorAll<HTMLButtonElement>(".select-control-option:not(:disabled)"));
    if (items.length === 0) return;
    const target = items[Math.max(0, Math.min(index, items.length - 1))];
    target?.focus();
  };

  const moveFocus = (delta: number) => {
    if (!menuRef) return;
    const items = Array.from(menuRef.querySelectorAll<HTMLButtonElement>(".select-control-option:not(:disabled)"));
    if (items.length === 0) return;
    const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement);
    if (currentIndex === -1) {
      focusOption(delta > 0 ? 0 : items.length - 1);
    } else {
      const nextIndex = (currentIndex + delta + items.length) % items.length;
      items[nextIndex]?.focus();
    }
  };

  const selectOption = (option: SelectControlOption) => {
    if (option.disabled) {
      return;
    }
    props.onChange(option.value);
    close();
    triggerRef?.focus();
  };

  const handleDocumentPointerDown = (event: PointerEvent) => {
    const target = event.target;
    if (target instanceof Node) {
      if (controlRef?.contains(target)) return;
      if (menuRef?.contains(target)) return;
    }
    close();
  };

  const handleKeyDown = (event: KeyboardEvent) => {
    if (props.disabled) {
      return;
    }
    if (event.key === "Escape" && open()) {
      event.preventDefault();
      event.stopPropagation();
      close();
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!open()) {
        toggle();
      }
      queueMicrotask(() => {
        focusOption(event.key === "ArrowDown" ? 0 : props.options.length - 1);
      });
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      toggle();
      if (open()) {
        queueMicrotask(() => focusOption(0));
      }
      return;
    }
    if (event.key === "Tab" && open()) {
      close();
    }
  };

  onMount(() => {
    document.addEventListener("pointerdown", handleDocumentPointerDown);
  });

  onCleanup(() => {
    document.removeEventListener("pointerdown", handleDocumentPointerDown);
  });

  return (
    <div
      ref={controlRef}
      class={classNames("select-control", props.class)}
      data-state={open() ? "open" : props.disabled ? "disabled" : "closed"}
      data-size={props.size ?? "md"}
      data-icon-size={props.iconSize}
      title={props.title}
      style={iconSizeStyle(props.iconSize, props.style)}
    >
      <button
        ref={triggerRef}
        class={classNames("select-control-trigger", selectedOption()?.class)}
        data-variant={selectedOption()?.variant ?? "default"}
        data-has-icon={props.icon || selectedOption()?.icon ? "true" : undefined}
        data-value={props.value}
        type="button"
        disabled={props.disabled}
        aria-label={props.ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open()}
        onClick={toggle}
        onKeyDown={handleKeyDown}
      >
        <Show when={props.icon}>
          <span class="select-control-icon">{props.icon}</span>
        </Show>
        <Show when={selectedOption()?.icon && !props.icon}>
          <span class="select-control-icon select-control-option-icon">
            {selectedOption()?.icon}
          </span>
        </Show>
        <span class="select-control-value" data-variant={selectedOption()?.shortLabel ? "full" : undefined}>
          {selectedLabel()}
        </span>
        <Show when={selectedOption()?.shortLabel}>
          <span class="select-control-value" data-variant="short">
            {selectedOption()?.shortLabel}
          </span>
        </Show>
        <ChevronDown class="select-control-caret" size={props.iconSize ?? 14} />
      </button>
      <Show when={open()}>
        <Portal mount={props.portalMount}>
          <div
            ref={menuRef}
            class="select-control-menu"
            data-state="open"
            data-icon-size={props.iconSize}
            role="listbox"
            aria-label={props.ariaLabel}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                close();
                triggerRef?.focus();
              } else if (event.key === "ArrowDown") {
                event.preventDefault();
                moveFocus(1);
              } else if (event.key === "ArrowUp") {
                event.preventDefault();
                moveFocus(-1);
              } else if (event.key === "Home") {
                event.preventDefault();
                focusOption(0);
              } else if (event.key === "End") {
                event.preventDefault();
                focusOption(props.options.length - 1);
              } else if (event.key === "Tab") {
                event.preventDefault();
                close();
                triggerRef?.focus();
              }
            }}
            style={{
              top: menuPos().placement === "top" ? "auto" : `${menuPos().top}px`,
              bottom: menuPos().placement === "top" ? `${menuPos().bottom}px` : "auto",
              left: `${menuPos().left}px`,
              width: `${menuPos().width}px`,
              "max-height": `${menuPos().maxHeight}px`,
              "--control-icon-size": props.iconSize === undefined ? undefined : `${props.iconSize}px`,
            }}
          >
            <For each={props.options}>
              {(option) => (
                <button
                  class={classNames("select-control-option", option.class)}
                  data-variant={option.variant ?? "default"}
                  data-state={isSelected(option.value) ? "selected" : option.disabled ? "disabled" : "idle"}
                  data-value={option.value}
                  type="button"
                  disabled={option.disabled}
                  role="option"
                  aria-selected={isSelected(option.value)}
                  title={option.title || option.label}
                  onClick={() => selectOption(option)}
                >
                  <Show when={option.icon}>
                    <span class="select-control-icon select-control-option-icon" aria-hidden="true">
                      {option.icon}
                    </span>
                  </Show>
                  {option.label}
                </button>
              )}
            </For>
          </div>
        </Portal>
      </Show>
    </div>
  );
}
