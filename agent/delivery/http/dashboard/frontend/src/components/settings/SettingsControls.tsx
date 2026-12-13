import { createMemo, createUniqueId, For, type JSX, Show } from "solid-js";
import { ArrowRight, Check, RotateCcw, SearchX, TriangleAlert } from "lucide-solid";

import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { EmptyState } from "@/components/EmptyState";
import { InfoTooltip } from "@/components/InfoTooltip";

import { booleanValue, formatSettingValue, RESTART_REQUIRED_NOTICE, settingLabel, type PendingChange } from "@/lib/settingsData";
import type { SettingInfo } from "@/types";
import {
  FormField,
  FormInput,
  FormSection,
  FormSelect,
  FormTextarea,
  Switch,
  type ValidationRule,
} from "@/components/forms";

function displayDraft(value: unknown): string {
  if (Array.isArray(value)) {
    return value.join("\n");
  }
  if (value === null || value === undefined) {
    return "";
  }
  return String(value);
}

function controlInputType(info: SettingInfo): "password" | "number" | "url" | "text" {
  if (info.input_type === "password") {
    return "password";
  }
  if (info.input_type === "number") {
    return "number";
  }
  if (info.input_type === "url") {
    return "url";
  }
  return "text";
}

export function SettingControl(props: {
  info: SettingInfo;
  value: unknown;
  ariaLabel?: string;
  id?: string;
  onChange: (value: unknown) => void;
}) {
  const fallbackId = createUniqueId();
  const inputId = () => props.id ?? fallbackId;
  const ariaLabel = () => props.ariaLabel || props.info.label || props.info.key;
  if (props.info.key === "tools.permissions") {
    return <FormTextarea
      id={inputId()}
      ariaLabel={ariaLabel()}
      value={typeof props.value === "string" ? props.value : JSON.stringify(props.value ?? [], null, 2)}
      onChange={(value) => props.onChange(value)}
      rows={6}
      placeholder='[{"action":"shell","resource":"*","effect":"ask"}]'
      validation={[{
        validate: (value) => {
          try { return Array.isArray(JSON.parse(String(value || "[]"))); }
          catch { return false; }
        },
        message: "Enter a JSON array of permission rules.",
      }]}
      showValidationStatus={true}
    />;
  }
  const validationRules = createMemo<ValidationRule[]>(() => {
    const rules: ValidationRule[] = [];

    if (props.info.required) {
      rules.push({
        validate: (value) => {
          if (props.info.input_type === "boolean") return true;
          return value !== null && value !== undefined && String(value).trim().length > 0;
        },
        message: "This field is required",
      });
    }

    return rules;
  });

  const selectOptions = createMemo(() => {
    const opts = props.info.options;
    if (!Array.isArray(opts) || opts.length === 0) {
      return null;
    }
    return opts.map((opt) => typeof opt === "object" && opt !== null ? opt : ({
      value: String(opt),
      label: opt === "__default__" ? "Use shared default" : String(opt),
    }));
  });

  return (
    <Show
      when={props.info.input_type === "boolean"}
      fallback={
        <Show
          when={props.info.input_type === "select" && Boolean(selectOptions())}
          fallback={
            <Show
              when={props.info.key.endsWith(".models")}
              fallback={
                <FormInput
                  id={inputId()}
                  name={props.info.key}
                  ariaLabel={ariaLabel()}
                  value={displayDraft(props.value)}
                  onChange={(value) => props.onChange(value)}
                  type={controlInputType(props.info)}
                  placeholder={props.info.required ? "Required" : "Not set"}
                  min={props.info.min}
                  max={props.info.max}
                  step={props.info.step}
                  validation={validationRules()}
                  showValidationStatus={props.info.required}
                  showTogglePassword={props.info.input_type === "password"}
                />
              }
            >
              <FormTextarea
                id={inputId()}
                ariaLabel={ariaLabel()}
                value={displayDraft(props.value)}
                onChange={(value) => props.onChange(value)}
                rows={4}
                placeholder={props.info.required ? "Required — one per line" : "Not set — one per line"}
                validation={validationRules()}
                showValidationStatus={props.info.required}
              />
            </Show>
          }
        >
          <FormSelect
            id={inputId()}
            value={displayDraft(props.value)}
            options={selectOptions()!}
            onChange={(value) => props.onChange(value)}
            placeholder={props.info.required ? "Required" : "Not set"}
            required={props.info.required}
            showValidationStatus={props.info.required}
            ariaLabel={ariaLabel()}
          />
        </Show>
      }
    >
      <Switch id={inputId()} ariaLabel={ariaLabel()} checked={booleanValue(props.value)}
        stateText={booleanValue(props.value) ? "Enabled" : "Disabled"} onChange={props.onChange} />
    </Show>
  );
}

export function SettingsSection(props: {
  title: string;
  count?: number;
  tooltip?: string | JSX.Element;
  actions?: JSX.Element;
  class?: string;
  collapsible?: boolean;
  defaultOpen?: boolean;
  isOpen?: boolean;
  onToggle?: () => void;
  children: JSX.Element;
}) {
  return (
    <FormSection
      class={`settings-group ${props.class || ""}`}
      title={props.title}
      collapsible={props.collapsible}
      defaultCollapsed={props.defaultOpen === false}
      open={props.isOpen}
      onToggle={props.onToggle}
      keepMounted
      titleAccessory={
        <>
          <Show when={props.tooltip}>
            <InfoTooltip text={typeof props.tooltip === "string" ? props.tooltip : undefined} label={`About ${props.title}`}>
              {typeof props.tooltip !== "string" ? props.tooltip : undefined}
            </InfoTooltip>
          </Show>
          <Show when={typeof props.count === "number"}>
            <span class="settings-section-count">{props.count}</span>
          </Show>
        </>
      }
      actions={<Show when={props.actions}><div class="row-wrap settings-section-actions">{props.actions}</div></Show>}
    >
      {props.children}
    </FormSection>
  );
}

export function SettingsEmptyState(props: {
  icon?: () => JSX.Element;
  title: string;
  hint?: string;
  action?: JSX.Element;
}) {
  return (
    <EmptyState panel icon={props.icon ? props.icon() : <SearchX size={28} />}
      title={props.title} hint={props.hint} action={props.action} />
  );
}

export function SettingRow(props: {
  settingKey: string;
  info: SettingInfo;
  draft: unknown;
  dirty: boolean;
  trimProviderPrefix?: boolean;
  trimToolPrefix?: boolean;
  tooltip?: string | JSX.Element;
  actions?: JSX.Element;
  control?: JSX.Element;
  showKey?: boolean;
  onChange: (value: unknown) => void;
  onRestore: () => void;
}) {
  const controlId = createUniqueId();
  const label = createMemo(() =>
    settingLabel(props.settingKey, props.info, {
      trimProviderPrefix: props.trimProviderPrefix,
      trimToolPrefix: props.trimToolPrefix,
    }),
  );

  const descriptionText = createMemo(() => {
    const desc = props.info.description?.trim();
    return desc && desc !== label() ? desc : undefined;
  });

  return (
    <div
      class={`setting-card setting-row ${props.dirty ? "setting-dirty" : ""} setting-row--compact`}
    >
      <div class="setting-card-accent" aria-hidden="true" />
      <FormField
        class="setting-card-main setting-row-main"
        labelClass="setting-title"
        labelGroupClass="setting-title-row"
        inputClass="setting-control-panel setting-row-controls"
        id={props.control ? undefined : controlId}
        label={label()}
        required={props.info.required}
        labelAccessory={
          <>
            <Show when={props.tooltip || descriptionText()}>
              <InfoTooltip label={`About ${label()}`}>
                <Show when={descriptionText()}>
                  <p>{descriptionText()}</p>
                </Show>
                <Show when={props.tooltip}>
                  {typeof props.tooltip === "string" ? <p>{props.tooltip}</p> : props.tooltip}
                </Show>
              </InfoTooltip>
            </Show>
            <Show when={props.showKey}>
              <span class="setting-key-tag mono" title={props.settingKey}>
                {props.settingKey}
              </span>
            </Show>
            <Show when={props.info.restart_required}>
              <span
                class="setting-restart-indicator"
                title={RESTART_REQUIRED_NOTICE}
                aria-label={RESTART_REQUIRED_NOTICE}
              >
                <TriangleAlert size={12} />
              </span>
            </Show>
            <Show when={props.dirty}>
              <span class="setting-dirty-dot" title="Unsaved changes" />
            </Show>
            <Show when={props.actions}>
              <div class="setting-inline-actions">{props.actions}</div>
            </Show>
          </>
        }
      >
          <div class="setting-control-wrapper">
            {props.control || (
              <SettingControl
                id={controlId}
                info={{ ...props.info, key: props.settingKey }}
                value={props.draft}
                ariaLabel={label()}
                onChange={props.onChange}
              />
            )}
          </div>
          <Show when={props.dirty}>
            <Button
              class="setting-undo-btn"
              variant="ghost"
              size="sm"
              type="button"
              title="Undo change"
              aria-label="Undo change"
              onClick={props.onRestore}
            >
              <RotateCcw size={13} />
            </Button>
          </Show>
      </FormField>
    </div>
  );
}

export function ChangesPreview(props: {
  changes: PendingChange[];
  settings: Record<string, SettingInfo>;
}) {
  return (
    <div class="change-list">
      <For each={props.changes}>
        {(change: PendingChange) => {
          const info = () => props.settings[change.key];
          const isRestart = () => info()?.restart_required === true;
          return (
            <div class={`change-card ${isRestart() ? "change-card--restart" : ""}`}>
              <div class="change-card-head">
                <div class="change-card-title">
                  <span class="setting-title">{settingLabel(change.key, info())}</span>
                </div>
                <div class="mono hint change-card-key">{change.key}</div>
              </div>
              <div class="change-values">
                <div class="change-value change-value--old">
                  <span class="change-value-label">Current</span>
                  <span class="change-value-text">{formatSettingValue(info(), change.oldValue) || "—"}</span>
                </div>
                <div class="change-value-arrow" aria-hidden="true">
                  <ArrowRight size={14} />
                </div>
                <div class="change-value change-value--new">
                  <span class="change-value-label">New</span>
                  <span class="change-value-text">{formatSettingValue(info(), change.newValue) || "—"}</span>
                </div>
              </div>
            </div>
          );
        }}
      </For>
    </div>
  );
}

export function SettingsConfirmDialog(props: {
  open: boolean;
  saving?: boolean;
  changes: PendingChange[];
  settings: Record<string, SettingInfo>;
  restartRequired?: boolean;
  onClose: () => void;
  onConfirm: () => void;
}) {
  return (
    <ConfirmDialog
      open={props.open}
      title="Confirm Changes"
      description={`Review and apply ${props.changes.length} pending change${props.changes.length === 1 ? "" : "s"}`}
      icon={<Check size={17} />}
      variant="primary"
      size="md"
      loading={props.saving}
      loadingText="Saving…"
      confirmLabel={`Confirm Save (${props.changes.length})`}
      onClose={props.onClose}
      onConfirm={props.onConfirm}
    >
      <div class="stack">
        <p class="hint" style={{ "font-size": "0.8125rem" }}>
          You are about to update <strong>{props.changes.length} setting{props.changes.length === 1 ? "" : "s"}</strong>.
        </p>
        <Show when={props.restartRequired}>
          <div class="settings-restart-notice" role="status">
            <TriangleAlert size={14} />
            <span>{RESTART_REQUIRED_NOTICE} Some changes need a restart to take effect.</span>
          </div>
        </Show>
        <div class="change-list-scroll">
          <ChangesPreview changes={props.changes} settings={props.settings} />
        </div>
      </div>
    </ConfirmDialog>
  );
}

export function SettingsPendingBar(props: {
  count: number;
  saving?: boolean;
  disabled?: boolean;
  restartRequired?: boolean;
  onDiscard: () => void;
  onSave: () => void;
}) {
  return (
    <Show when={props.count > 0}>
      <div class="settings-pending-bar" role="status" aria-live="polite">
        <div class="settings-pending-bar-left">
          <span class="settings-pending-text">
            {props.count} unsaved change{props.count === 1 ? "" : "s"}
          </span>
          <Show when={props.restartRequired}>
            <span class="settings-pending-restart" title={RESTART_REQUIRED_NOTICE}>
              <TriangleAlert size={13} />
              Restart required
            </span>
          </Show>
        </div>
        <div class="settings-pending-actions">
          <Button size="sm" disabled={props.saving || props.disabled} onClick={props.onDiscard}>
            Discard
          </Button>
          <Button variant="primary" size="sm" disabled={props.disabled} loading={props.saving}
            loadingText="Saving…" icon={<Check size={14} />} onClick={props.onSave}>
            Save Changes
          </Button>
        </div>
      </div>
    </Show>
  );
}

// --- Segmented tab bar ---------------------------------------------------

export type SettingsTabItem<T extends string> = {
  value: T;
  label: string;
  icon: () => JSX.Element;
};

export function SettingsTabBar<T extends string>(props: {
  items: ReadonlyArray<SettingsTabItem<T>>;
  value: T;
  ariaLabel: string;
  onChange: (value: T) => void;
}) {
  return (
    <div class="settings-tabs" role="tablist" aria-label={props.ariaLabel}>
      <For each={props.items as SettingsTabItem<T>[]}>
        {(item: SettingsTabItem<T>) => (
          <button
            class={`settings-tab ${props.value === item.value ? "active" : ""}`}
            type="button"
            role="tab"
            data-variant="ghost"
            data-size="sm"
            aria-selected={props.value === item.value}
            onClick={() => props.onChange(item.value)}
          >
            <span class="settings-tab-icon" aria-hidden="true">
              {item.icon()}
            </span>
            <span>{item.label}</span>
          </button>
        )}
      </For>
    </div>
  );
}
