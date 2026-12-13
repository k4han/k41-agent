import { Check, ChevronRight } from "lucide-solid";
import { Show, type JSX } from "solid-js";

export function ModelOptionRow(props: {
  id: string;
  provider?: string;
  label: string;
  title?: string;
  selected: boolean;
  previewed: boolean;
  effortLabel?: string;
  effortActionLabel?: string;
  effortOpen?: boolean;
  favoriteAction?: JSX.Element;
  onSelect: () => void;
  onPreview: () => void;
  onFocusEffort: () => void;
}) {
  const focusEffort = () => {
    props.onPreview();
    props.onFocusEffort();
  };
  return (
    <div
      class="model-item-row"
      classList={{ selected: props.selected, "is-previewed": props.previewed }}
      role="group"
      data-provider={props.provider}
      data-model-id={props.id}
      aria-label={props.label}
      onMouseEnter={props.onPreview}
      onClick={props.onSelect}
    >
      <button
        type="button"
        class="model-item-select"
        aria-pressed={props.selected}
        onFocus={props.onPreview}
        title={props.title ?? props.label}
        onKeyDown={(event) => {
          if (event.key === "ArrowRight" && props.effortActionLabel) {
            event.preventDefault();
            focusEffort();
          }
        }}
      >
        <div class="model-item-row-info">
          <span class="model-item-row-name">{props.label}</span>
          <Show when={props.effortLabel}>
            <span class="model-item-row-effort">{props.effortLabel}</span>
          </Show>
        </div>
        <Show when={props.selected}>
          <span class="model-item-row-check"><Check size={14} /></span>
        </Show>
      </button>
      {props.favoriteAction}
      <Show when={props.effortActionLabel}>
        <button
          type="button"
          class="model-item-effort-trigger"
          aria-label={props.effortActionLabel}
          aria-haspopup="menu"
          aria-expanded={props.effortOpen}
          onFocus={props.onPreview}
          onClick={(event) => {
            event.stopPropagation();
            focusEffort();
          }}
        >
          <ChevronRight size={13} />
        </button>
      </Show>
    </div>
  );
}
