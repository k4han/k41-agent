import { createMemo, createSignal, createUniqueId, JSX, Show, splitProps } from "solid-js";
import { ChevronDown } from "lucide-solid";
import type { ControlSize } from "@/components/controlAppearance";
import { classNames } from "@/lib/utils";

export type FormGridProps = {
  columns?: number | "auto" | "responsive";
  gap?: number;
  class?: string;
  children: JSX.Element;
};

export function FormGrid(props: FormGridProps) {
  const [local] = splitProps(props, ["columns", "gap", "class", "children"]);

  const gridStyle = createMemo(() => {
    const gap = local.gap ?? 16;
    const columns = local.columns ?? "responsive";

    let gridTemplateColumns = "1fr";

    switch (columns) {
      case "auto":
        gridTemplateColumns = "repeat(auto-fit, minmax(200px, 1fr))";
        break;
      case "responsive":
        gridTemplateColumns = "repeat(auto-fit, minmax(250px, 1fr))";
        break;
      default:
        if (typeof columns === "number") {
          gridTemplateColumns = `repeat(${columns}, 1fr)`;
        }
        break;
    }

    return {
      gap: `${gap}px`,
      "grid-template-columns": gridTemplateColumns,
    };
  });

  return (
    <div
      class={classNames("form-grid", local.class)}
      data-columns={local.columns ?? "responsive"}
      style={gridStyle()}
    >
      {local.children}
    </div>
  );
}

export type FormSectionProps = {
  title?: string;
  description?: string;
  collapsible?: boolean;
  defaultCollapsed?: boolean;
  open?: boolean;
  onToggle?: (open: boolean) => void;
  titleAccessory?: JSX.Element;
  actions?: JSX.Element;
  keepMounted?: boolean;
  class?: string;
  children: JSX.Element;
};

export function FormSection(props: FormSectionProps) {
  const bodyId = createUniqueId();
  const [internalOpen, setInternalOpen] = createSignal(!props.defaultCollapsed);
  const expanded = () => !props.collapsible || (props.open ?? internalOpen());
  const toggle = () => {
    const next = !expanded();
    if (props.open === undefined) setInternalOpen(next);
    props.onToggle?.(next);
  };

  return (
    <section class={classNames("form-section", props.class)}>
      <Show when={props.title || props.actions}>
        <div class="form-section-header">
          <div class="form-section-header-content">
            <div class="form-section-heading-row">
              <h3 class="form-section-title">
                <Show when={props.collapsible} fallback={props.title}>
                  <button type="button" class="form-section-toggle" aria-expanded={expanded()} aria-controls={bodyId} onClick={toggle}>
                    <ChevronDown size={14} class="form-section-collapse-icon" aria-hidden="true" />
                    {props.title}
                  </button>
                </Show>
              </h3>
              {props.titleAccessory}
            </div>
            <Show when={props.description}>
              <p class="form-section-description">{props.description}</p>
            </Show>
          </div>
          {props.actions}
        </div>
      </Show>
      <Show when={props.keepMounted || expanded()}>
        <div id={bodyId} class="form-section-body" hidden={!expanded()}>{props.children}</div>
      </Show>
    </section>
  );
}

export type FormRowProps = {
  align?: "start" | "center" | "end" | "stretch";
  justify?: "start" | "center" | "end" | "between" | "around";
  gap?: number;
  class?: string;
  children: JSX.Element;
};

export function FormRow(props: FormRowProps) {
  const [local] = splitProps(props, ["align", "justify", "gap", "class", "children"]);

  const rowStyle = createMemo(() => {
    const gap = local.gap ?? 12;
    return {
      gap: `${gap}px`,
      "align-items": local.align ?? "start",
      "justify-content": local.justify ?? "start",
    };
  });

  return (
    <div
      class={classNames("form-row", local.class)}
      style={rowStyle()}
    >
      {local.children}
    </div>
  );
}

export type FormColumnProps = {
  width?: string | number;
  flex?: boolean;
  class?: string;
  children: JSX.Element;
};

export function FormColumn(props: FormColumnProps) {
  const [local] = splitProps(props, ["width", "flex", "class", "children"]);

  const columnStyle = createMemo(() => {
    const style: Record<string, string> = {};

    if (local.width !== undefined) {
      style.width = typeof local.width === "number" ? `${local.width}px` : local.width;
    }

    if (local.flex) {
      style.flex = "1";
      style["min-width"] = "0";
    }

    return style;
  });

  return (
    <div
      class={classNames("form-column", local.class)}
      data-variant={local.flex ? "flex" : "default"}
      style={columnStyle()}
    >
      {local.children}
    </div>
  );
}

export type FormSpacerProps = {
  size?: number;
  class?: string;
};

export function FormSpacer(props: FormSpacerProps) {
  const size = () => props.size ?? 16;

  return (
    <div
      class={classNames("form-spacer", props.class)}
      style={{ height: `${size()}px` }}
    />
  );
}

export type FormDividerProps = {
  label?: string;
  class?: string;
};

export function FormDivider(props: FormDividerProps) {
  return (
    <div class={classNames("form-divider", props.class)}>
      <Show when={props.label}>
        <span class="form-divider-label">{props.label}</span>
      </Show>
    </div>
  );
}

export type FormActionsProps = {
  align?: "left" | "center" | "right";
  sticky?: boolean;
  class?: string;
  children: JSX.Element;
};

export function FormActions(props: FormActionsProps) {
  const [local] = splitProps(props, ["align", "sticky", "class", "children"]);

  return (
    <div
      class={classNames("form-actions", local.class)}
      data-align={local.align ?? "left"}
      data-variant={local.sticky ? "sticky" : "default"}
    >
      {local.children}
    </div>
  );
}

export type FormCardProps = {
  title?: string;
  description?: string;
  variant?: "default" | "elevated";
  size?: ControlSize;
  class?: string;
  children: JSX.Element;
};

export function FormCard(props: FormCardProps) {
  const [local] = splitProps(props, ["title", "description", "variant", "size", "class", "children"]);

  return (
    <div
      class={classNames("form-card", local.class)}
      data-variant={local.variant ?? "default"}
      data-size={local.size ?? (local.variant === "elevated" ? "lg" : "md")}
    >
      <Show when={local.title || local.description}>
        <div class="form-card-header">
          <Show when={local.title}>
            <h3 class="form-card-title">{local.title}</h3>
          </Show>
          <Show when={local.description}>
            <p class="form-card-description">{local.description}</p>
          </Show>
        </div>
      </Show>
      <div class="form-card-body">
        {local.children}
      </div>
    </div>
  );
}
