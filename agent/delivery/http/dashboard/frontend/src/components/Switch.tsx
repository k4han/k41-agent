import { Show } from "solid-js";

export function Switch(props: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  ariaLabel?: string;
  ariaLabelledBy?: string;
  ariaDescribedBy?: string;
  id?: string;
  disabled?: boolean;
  stateText?: string;
  title?: string;
}) {
  return (
    <button
      id={props.id}
      class="toggle-control"
      data-state={props.checked ? "checked" : "unchecked"}
      type="button"
      role="switch"
      aria-checked={props.checked}
      aria-label={props.ariaLabel}
      aria-labelledby={props.ariaLabelledBy}
      aria-describedby={props.ariaDescribedBy}
      disabled={props.disabled}
      title={props.title}
      onClick={() => props.onChange(!props.checked)}
    >
      <span class="toggle-track" aria-hidden="true">
        <span class="toggle-thumb" />
      </span>
      <Show when={props.stateText}>
        <span class="toggle-text" aria-hidden="true">{props.stateText}</span>
      </Show>
    </button>
  );
}
