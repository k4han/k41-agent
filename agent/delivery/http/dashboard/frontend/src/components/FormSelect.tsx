import { createEffect, createMemo, createSignal, createUniqueId, For, Show } from "solid-js";
import { Portal } from "solid-js/web";
import { ChevronDown, Check, AlertCircle, Search } from "lucide-solid";

import type { ControlSize } from "@/components/controlAppearance";
import { filterListboxOptions, useListbox } from "@/lib/useListbox";
import { classNames } from "@/lib/utils";
import type { SelectControlOption } from "./SelectControl";

type FormSelectAppearanceProps = {
  size?: ControlSize;
  iconSize?: number;
};

export type FormSelectProps = {
  value: string;
  onChange: (value: string) => void;
  options: SelectControlOption[];
  placeholder?: string;
  disabled?: boolean;
  required?: boolean;
  error?: string;
  helper?: string;
  label?: string;
  showValidationStatus?: boolean;
  class?: string;
  name?: string;
  id?: string;
  ariaLabel?: string;
  ref?: HTMLDivElement | ((el: HTMLDivElement) => void);
} & FormSelectAppearanceProps;

export function FormSelect(props: FormSelectProps) {
  const iconSize = () => props.iconSize ?? 14;

  const [touched, setTouched] = createSignal(false);
  const [filter, setFilter] = createSignal("");
  const id = createUniqueId();
  const triggerId = () => props.id || id;
  const menuId = `${id}-listbox`;
  let controlRef: HTMLDivElement | undefined;
  let triggerRef: HTMLButtonElement | undefined;
  let filterInputRef: HTMLInputElement | undefined;
  let menuRef: HTMLDivElement | undefined;

  const selectedOption = createMemo(() =>
    props.options.find((option) => option.value === props.value),
  );
  const selectedLabel = createMemo(() => selectedOption()?.label || props.placeholder || "Select...");
  const hasError = createMemo(() => Boolean(props.error || (props.required && touched() && !props.value)));
  const isValid = createMemo(() => !hasError() && touched() && props.value);
  const isSearchable = createMemo(() => props.options.length > 20);
  const filteredOptions = createMemo(() => filterListboxOptions(
    props.options, isSearchable() ? filter() : "", (option) => [option.label, option.value],
  ));
  const listbox = useListbox({
    root: () => controlRef,
    trigger: () => triggerRef,
    anchor: () => triggerRef,
    menu: () => menuRef,
    disabled: () => props.disabled,
    position: () => ({ align: "left", defaultMaxHeight: 240, minWidth: isSearchable() ? 440 : undefined }),
    onOpen: () => {
      setTouched(true);
      queueMicrotask(() => { if (listbox.open()) filterInputRef?.focus(); });
    },
  });
  createEffect(() => { if (!listbox.open()) setFilter(""); });
  const selectOption = (option: SelectControlOption) => {
    if (option.disabled) return;
    props.onChange(option.value);
    listbox.close(true);
  };

  return (
    <div
      ref={(el) => {
        if (typeof props.ref === "function") props.ref(el);
      }}
      class={classNames("form-select-wrapper", props.class)}
    >
      <Show when={props.label}>
        <label class="form-select-label" for={triggerId()}>
          {props.label}
          <Show when={props.required}>
            <span class="form-field-required" aria-label="required">
              *
            </span>
          </Show>
        </label>
      </Show>

      <div
        class="form-select"
        data-variant="default"
        data-size={props.size ?? "md"}
        data-icon-size={iconSize()}
        data-state={listbox.open() ? "open" : props.disabled ? "disabled" : "closed"}
        data-validation={hasError() ? "error" : isValid() && props.showValidationStatus ? "valid" : undefined}
        ref={controlRef}
      >
        <button
          ref={triggerRef}
          id={triggerId()}
          class="form-select-trigger"
          type="button"
          disabled={props.disabled}
          aria-label={props.ariaLabel}
          aria-haspopup="listbox"
          aria-expanded={listbox.open()}
          aria-controls={listbox.open() ? menuId : undefined}
          aria-invalid={hasError() || undefined}
          aria-describedby={hasError() ? `${triggerId()}-error` : props.helper ? `${triggerId()}-helper` : undefined}
          onClick={listbox.toggle}
          onKeyDown={listbox.onTriggerKeyDown}
        >
          <span class="form-select-value">
            <Show when={!props.value && props.placeholder} fallback={selectedLabel()}>
              <span class="form-select-placeholder">{props.placeholder}</span>
            </Show>
          </span>
          <ChevronDown class="form-select-caret" size={iconSize()} />
        </button>

        <Show when={listbox.open()}>
          <Portal>
            <div
              ref={menuRef}
              id={menuId}
              class="form-select-menu"
              data-state="open"
              role="listbox"
              aria-label={props.ariaLabel || props.label}
              style={listbox.style()}
              onKeyDown={listbox.onMenuKeyDown}
            >
              <Show when={isSearchable()}>
                <div class="form-select-search">
                  <Search size={props.iconSize ?? 13} class="form-select-search-icon" />
                  <input
                    ref={filterInputRef}
                    class="form-select-search-input"
                    type="text"
                    placeholder="Search..."
                    value={filter()}
                    onInput={(e) => setFilter(e.currentTarget.value)}
                    onClick={(e) => e.stopPropagation()}
                    aria-label="Search options"
                    onKeyDown={(event) => {
                      if (event.key === "Home" || event.key === "End") event.stopPropagation();
                    }}
                  />
                </div>
              </Show>
              <Show
                when={filteredOptions().length > 0}
                fallback={<div class="form-select-empty">No results</div>}
              >
                <For each={filteredOptions()}>
                  {(option) => (
                    <button
                      class="form-select-option"
                      data-state={option.value === props.value ? "selected" : option.disabled ? "disabled" : "idle"}
                      type="button"
                      disabled={option.disabled}
                      role="option"
                      aria-selected={option.value === props.value}
                      title={option.title || option.label}
                      onClick={() => selectOption(option)}
                    >
                      <span class="form-select-option-label">{option.label}</span>
                      <Show when={option.value === props.value}>
                        <Check size={iconSize()} class="form-select-option-check" />
                      </Show>
                    </button>
                  )}
                </For>
              </Show>
            </div>
          </Portal>
        </Show>

        <Show when={props.showValidationStatus && touched()}>
          <div class="form-select-status">
            <Show when={hasError()}>
              <div class="form-select-status-icon" data-state="error">
                <AlertCircle size={iconSize()} />
              </div>
            </Show>
            <Show when={isValid()}>
              <div class="form-select-status-icon" data-state="valid">
                <Check size={iconSize()} />
              </div>
            </Show>
          </div>
        </Show>
      </div>

      <Show when={hasError()}>
        <div
          id={`${triggerId()}-error`}
          class="form-select-error"
          role="alert"
        >
          {props.error || (props.required && "This field is required")}
        </div>
      </Show>

      <Show when={props.helper && !hasError()}>
        <div id={`${triggerId()}-helper`} class="form-select-helper">
          {props.helper}
        </div>
      </Show>
    </div>
  );
}

export type FormMultiSelectProps = {
  values: string[];
  onChange: (values: string[]) => void;
  options: SelectControlOption[];
  placeholder?: string;
  disabled?: boolean;
  required?: boolean;
  error?: string;
  helper?: string;
  label?: string;
  maxSelections?: number;
  class?: string;
  name?: string;
  id?: string;
  ariaLabel?: string;
} & FormSelectAppearanceProps;

export function FormMultiSelect(props: FormMultiSelectProps) {
  const iconSize = () => props.iconSize ?? 14;

  const [touched, setTouched] = createSignal(false);
  const id = createUniqueId();
  const triggerId = () => props.id || id;
  const menuId = `${id}-listbox`;
  let controlRef: HTMLDivElement | undefined;
  let triggerBoxRef: HTMLDivElement | undefined;
  let triggerRef: HTMLButtonElement | undefined;
  let menuRef: HTMLDivElement | undefined;
  const listbox = useListbox({
    root: () => controlRef,
    trigger: () => triggerRef,
    anchor: () => triggerBoxRef,
    menu: () => menuRef,
    disabled: () => props.disabled,
    position: () => ({ align: "left", defaultMaxHeight: 240 }),
    onOpen: () => setTouched(true),
  });

  const selectedOptions = createMemo(() =>
    props.options.filter((option) => props.values.includes(option.value)),
  );
  const hasError = createMemo(() => Boolean(props.error || (props.required && touched() && props.values.length === 0)));
  const canSelectMore = createMemo(() => !props.maxSelections || props.values.length < props.maxSelections);

  const toggleOption = (option: SelectControlOption) => {
    const isSelected = props.values.includes(option.value);
    if (option.disabled || (!isSelected && !canSelectMore())) {
      return;
    }
    if (isSelected) {
      props.onChange(props.values.filter((v) => v !== option.value));
    } else {
      props.onChange([...props.values, option.value]);
    }
  };

  const removeOption = (optionValue: string) => {
    props.onChange(props.values.filter((v) => v !== optionValue));
  };

  return (
    <div
      ref={controlRef}
      class={classNames("form-select-wrapper", props.class)}
    >
      <Show when={props.label}>
        <label class="form-select-label" for={triggerId()}>
          {props.label}
          <Show when={props.required}>
            <span class="form-field-required" aria-label="required">
              *
            </span>
          </Show>
        </label>
      </Show>

      <div
        ref={triggerBoxRef}
        class="form-select"
        data-variant="multiple"
        data-size={props.size ?? "md"}
        data-icon-size={iconSize()}
        data-state={listbox.open() ? "open" : props.disabled ? "disabled" : "closed"}
        data-validation={hasError() ? "error" : undefined}
      >
        <div class="form-select-multi-control">
          <button
            ref={triggerRef}
            id={triggerId()}
            class="form-select-trigger"
            type="button"
            disabled={props.disabled}
            aria-label={props.ariaLabel}
            aria-haspopup="listbox"
            aria-expanded={listbox.open()}
            aria-controls={listbox.open() ? menuId : undefined}
            aria-invalid={hasError() || undefined}
            aria-describedby={hasError() ? `${triggerId()}-error` : props.helper ? `${triggerId()}-helper` : undefined}
            onClick={listbox.toggle}
            onKeyDown={listbox.onTriggerKeyDown}
          >
            <Show when={!selectedOptions().length}>
              <span class="form-select-placeholder">{props.placeholder || "Select..."}</span>
            </Show>
            <ChevronDown class="form-select-caret" size={iconSize()} />
          </button>
          <Show when={selectedOptions().length}>
            <div class="form-select-multi-values" data-disabled={props.disabled ? "true" : undefined}>
              <For each={selectedOptions()}>{(option) => (
                <span class="form-select-tag">
                  {option.label}
                  <button type="button" class="form-select-tag-remove" disabled={props.disabled}
                    onClick={() => { removeOption(option.value); triggerRef?.focus({ preventScroll: true }); }}
                    aria-label={`Remove ${option.label}`}>
                    ×
                  </button>
                </span>
              )}</For>
            </div>
          </Show>
        </div>

        <Show when={listbox.open()}>
          <Portal>
            <div
              ref={menuRef}
              id={menuId}
              class="form-select-menu"
              data-state="open"
              role="listbox"
              aria-multiselectable="true"
              aria-label={props.ariaLabel || props.label}
              style={listbox.style()}
              onKeyDown={listbox.onMenuKeyDown}
            >
              <For each={props.options}>
                {(option) => {
                  const isSelected = createMemo(() => props.values.includes(option.value));
                  const isDisabled = () => option.disabled || (!isSelected() && !canSelectMore());
                  return (
                    <button
                      class="form-select-option"
                      data-state={isSelected() ? "selected" : isDisabled() ? "disabled" : "idle"}
                      type="button"
                      disabled={isDisabled()}
                      role="option"
                      aria-selected={isSelected()}
                      title={option.title || option.label}
                      onClick={() => toggleOption(option)}
                    >
                      <span class="form-select-option-label">{option.label}</span>
                      <Show when={isSelected()}>
                        <Check size={iconSize()} class="form-select-option-check" />
                      </Show>
                    </button>
                  );
                }}
              </For>
            </div>
          </Portal>
        </Show>
      </div>

      <Show when={hasError()}>
        <div
          id={`${triggerId()}-error`}
          class="form-select-error"
          role="alert"
        >
          {props.error || (props.required && "At least one option must be selected")}
        </div>
      </Show>

      <Show when={props.helper && !hasError()}>
        <div id={`${triggerId()}-helper`} class="form-select-helper">
          {props.helper}
        </div>
      </Show>
    </div>
  );
}
