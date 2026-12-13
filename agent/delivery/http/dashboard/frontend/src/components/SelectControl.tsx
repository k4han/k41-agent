import { ChevronDown } from "lucide-solid";
import { createMemo, createSelector, createUniqueId, For, JSX, Show } from "solid-js";
import { Portal } from "solid-js/web";

import { iconSizeStyle, type ControlSize } from "@/components/controlAppearance";
import { useListbox } from "@/lib/useListbox";
import { classNames } from "@/lib/utils";

export type SelectControlOption = {
  value: string;
  label: string;
  shortLabel?: string;
  disabled?: boolean;
  title?: string;
  icon?: JSX.Element;
  class?: string;
  group?: string;
  variant?: "default" | "warning";
};

export function SelectControl(props: {
  value: string;
  options: SelectControlOption[];
  onChange: (value: string) => void;
  ariaLabel: string;
  id?: string;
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
  let controlRef: HTMLDivElement | undefined;
  let triggerRef: HTMLButtonElement | undefined;
  let menuRef: HTMLDivElement | undefined;
  const menuId = createUniqueId();
  const listbox = useListbox({
    root: () => controlRef,
    trigger: () => triggerRef,
    anchor: () => triggerRef,
    menu: () => menuRef,
    disabled: () => props.disabled,
    portalMount: () => props.portalMount,
    position: () => ({
      preferred: controlRef?.closest(".chat-agent-picker, .chat-composer") ? "top" : "bottom",
      align: props.align ?? ((triggerRef?.getBoundingClientRect().left ?? 0) < window.innerWidth / 2 ? "left" : "right"),
      minWidth: 220,
    }),
  });

  const selectedOption = createMemo(() =>
    props.options.find((option) => option.value === props.value),
  );
  const selectedLabel = createMemo(() => selectedOption()?.label || props.value || "");
  const isSelected = createSelector(() => props.value);

  const selectOption = (option: SelectControlOption) => {
    if (option.disabled) return;
    props.onChange(option.value);
    listbox.close(true);
  };

  return (
    <div
      ref={controlRef}
      class={classNames("select-control", props.class)}
      data-state={listbox.open() ? "open" : props.disabled ? "disabled" : "closed"}
      data-size={props.size ?? "md"}
      data-icon-size={props.iconSize}
      title={props.title}
      style={iconSizeStyle(props.iconSize, props.style)}
    >
      <button
        ref={triggerRef}
        id={props.id}
        class={classNames("select-control-trigger", selectedOption()?.class)}
        data-variant={selectedOption()?.variant ?? "default"}
        data-has-icon={props.icon || selectedOption()?.icon ? "true" : undefined}
        data-value={props.value}
        value={props.value}
        type="button"
        disabled={props.disabled}
        aria-label={props.ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={listbox.open()}
        aria-controls={listbox.open() ? menuId : undefined}
        onClick={listbox.toggle}
        onKeyDown={listbox.onTriggerKeyDown}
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
      <Show when={listbox.open()}>
        <Portal mount={props.portalMount}>
          <div
            ref={menuRef}
            id={menuId}
            class="select-control-menu"
            data-state="open"
            data-icon-size={props.iconSize}
            role="listbox"
            aria-label={props.ariaLabel}
            onKeyDown={listbox.onMenuKeyDown}
            style={{
              ...listbox.style(),
              "--control-icon-size": props.iconSize === undefined ? undefined : `${props.iconSize}px`,
            }}
          >
            <For each={props.options}>
              {(option, index) => (
                <>
                  <Show when={option.group && option.group !== props.options[index() - 1]?.group}>
                    <div class="select-control-group-label" role="presentation">{option.group}</div>
                  </Show>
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
                </>
              )}
            </For>
          </div>
        </Portal>
      </Show>
    </div>
  );
}
