import { createComputed, createMemo, untrack } from "solid-js";
import { createStore, reconcile, unwrap } from "solid-js/store";
import { useToast } from "@/components/Toast";
import { putJson } from "@/lib/api";
import { useDashboardData } from "@/lib/dashboardData";
import { isModelProfilesKey, readModelProfiles } from "@/lib/modelProfiles";
import { RESTART_REQUIRED_NOTICE } from "@/lib/uiConstants";
import { cloneValue, formatValue, parseModelList, sameJsonValue } from "@/lib/utils";
import type { SettingInfo, SettingsPayload } from "@/types";

export { RESTART_REQUIRED_NOTICE };
export type PendingChange = {
  key: string;
  oldValue: unknown;
  newValue: unknown;
};

// --- Helpers -------------------------------------------------------------

export function sameValue(a: unknown, b: unknown): boolean {
  return sameJsonValue(a, b);
}

export function booleanValue(value: unknown): boolean {
  if (typeof value === "string") {
    return ["1", "true", "yes", "on"].includes(value.trim().toLowerCase());
  }
  return Boolean(value);
}

function providerNameFromKey(settingKey: string): string | null {
  const match = /^llm\.providers\.([^.]+)\./.exec(settingKey);
  return match?.[1] ?? null;
}

function toolNameFromKey(settingKey: string): string | null {
  const match = /^tools\.([^.]+)\./.exec(settingKey);
  return match?.[1] ?? null;
}

export function categoryLabel(category: string): string {
  return category
    .replace(/[_-]/g, " ")
    .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

export function settingLabel(
  settingKey: string,
  info?: Pick<SettingInfo, "label">,
  options: { trimProviderPrefix?: boolean; trimToolPrefix?: boolean } = {},
): string {
  let label = info?.label || settingKey;
  if (options.trimProviderPrefix) {
    const providerName = providerNameFromKey(settingKey);
    const providerPrefix = providerName ? `${providerName}: ` : "";
    if (providerPrefix && label.startsWith(providerPrefix)) {
      label = label.slice(providerPrefix.length);
    }
  }
  if (options.trimToolPrefix) {
    const toolName = toolNameFromKey(settingKey);
    const toolPrefix = toolName ? `${toolName}: ` : "";
    if (toolPrefix && label.startsWith(toolPrefix)) {
      label = label.slice(toolPrefix.length);
    }
  }
  return label;
}

export function formatSettingValue(info: SettingInfo | undefined, value: unknown): string {
  if (info?.input_type === "password" && value) {
    return "••••••••";
  }
  return formatValue(value);
}

export function typedValue(info: SettingInfo, raw: unknown): unknown {
  if (isModelProfilesKey(info.key)) {
    if (raw === null || raw === undefined || raw === "") return {};
    if (typeof raw === "object") return raw;
    try { return JSON.parse(String(raw)); } catch { return raw; }
  }
  if (raw === null || raw === undefined) {
    return null;
  }
  if (info.input_type === "boolean") {
    return booleanValue(raw);
  }
  const text = String(raw ?? "");
  if (info.key.endsWith(".models")) {
    const models = parseModelList(text);
    return models.length ? models : Array.isArray(info.value) ? [] : null;
  }
  if (!text.trim()) {
    return typeof info.value === "string" ? "" : null;
  }
  if (info.input_type === "number") {
    const value = Number(text);
    return Number.isNaN(value) ? null : value;
  }
  return text;
}

function settingDraft(key: string, value: unknown): unknown {
  // Model IDs are arbitrary keys, including names reserved by the reactive store.
  return isModelProfilesKey(key) && value && typeof value === "object" ? JSON.stringify(value) : value;
}

export function settingsFromPayload(payload: SettingsPayload): Record<string, SettingInfo> {
  const settings = { ...payload.settings };
  for (const provider of payload.provider_rows || []) {
    for (const entry of Object.values(provider.fields)) {
      settings[entry.key] = entry.info;
    }
  }
  return settings;
}

// --- Hooks ---------------------------------------------------------------

export function useSettingsData<T extends SettingsPayload = SettingsPayload>(endpoint: string, options: { saveEndpoint?: string } = {}) {
  const { data, error, load } = useDashboardData<T>(endpoint, { defer: true });
  const [draftState, setDraftState] = createStore<{ values: Record<string, unknown> }>({ values: {} });
  const drafts = () => draftState.values;
  const setDrafts = (values: Record<string, unknown>) =>
    setDraftState("values", reconcile(cloneValue(unwrap(values))));
  const { showToast } = useToast();
  let lastSynced: Record<string, unknown> | undefined;

  // Synchronize drafts before downstream computations and form controls read the payload.
  createComputed(() => {
    const payload = data();
    if (!payload) {
      return;
    }
    const settings = settingsFromPayload(payload);
    const serverValues = Object.fromEntries(
      Object.entries(settings).map(([key, info]) => [key, settingDraft(key, info.value)]),
    );
    if (!lastSynced) {
      setDrafts(serverValues);
      lastSynced = cloneValue(unwrap(serverValues));
      return;
    }
    // Merge server refresh without dropping unsaved edits: only clean keys
    // (draft matches the previous server baseline) follow the new payload.
    const currentDrafts = untrack(() => unwrap(draftState.values));
    const next: Record<string, unknown> = { ...currentDrafts };
    let changed = false;
    for (const [key, serverValue] of Object.entries(serverValues)) {
      const cleanModelProfiles = isModelProfilesKey(key)
        && sameJsonValue(readModelProfiles(currentDrafts[key]), readModelProfiles(lastSynced[key]));
      if (!(key in next) || sameJsonValue(currentDrafts[key], lastSynced[key]) || cleanModelProfiles) {
        if (!sameJsonValue(next[key], serverValue)) {
          next[key] = serverValue;
          changed = true;
        }
      }
    }
    for (const key of Object.keys(next)) {
      if (!(key in serverValues)) {
        delete next[key];
        changed = true;
      }
    }
    if (changed) {
      setDrafts(next);
    }
    lastSynced = cloneValue(unwrap(serverValues));
  });

  const serverSettings = createMemo(() => {
    const payload = data();
    return payload ? settingsFromPayload(payload) : {};
  });

  const pendingChanges = createMemo<PendingChange[]>(() => {
    const payload = data();
    if (!payload) {
      return [];
    }
    return Object.entries(serverSettings())
      .map(([key, info]) => {
        const settingInfo = { ...info, key };
        const oldValue = typedValue(settingInfo, info.value);
        const newValue = typedValue(settingInfo, drafts()[key]);
        return {
          change: { key, oldValue: info.value, newValue },
          changed: !sameValue(oldValue, newValue),
        };
      })
      .filter(({ changed }) => changed)
      .map(({ change }) => change);
  });

  const setDraft = (key: string, value: unknown) => {
    setDraftState("values", key, reconcile(cloneValue(unwrap(value))));
  };

  const restoreDraft = (key: string) => {
    const payload = data();
    const settings = payload ? settingsFromPayload(payload) : {};
    if (!settings[key]) {
      showToast("No server value to restore.", "warning");
      return;
    }
    const current = settings[key].value ?? null;
    setDraft(key, settingDraft(key, current));
    showToast("Change reverted.", "warning");
  };

  const discardAll = () => {
    const payload = data();
    if (!payload) return;
    const settings = settingsFromPayload(payload);
    setDrafts(Object.fromEntries(Object.entries(settings).map(([key, info]) => [key, settingDraft(key, info.value)])));
    showToast("All changes discarded.", "warning");
  };

  const saveChanges = async (onSuccess?: () => void) => {
    const changes = pendingChanges();
    const payload = data();
    const settings = payload ? settingsFromPayload(payload) : {};
    const restartRequired = changes.some(
      (change: PendingChange) => settings[change.key]?.restart_required === true,
    );
    const values = Object.fromEntries(
      changes.map((change: PendingChange) => [change.key, change.newValue]),
    );
    try {
      await putJson(options.saveEndpoint || "/settings", { values });
      showToast(
        restartRequired
          ? `Updated ${changes.length} setting(s). ${RESTART_REQUIRED_NOTICE}`
          : `Updated ${changes.length} setting(s).`,
        restartRequired ? "warning" : "success",
      );
      onSuccess?.();
      await load();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "Failed to save settings",
        "error",
      );
    }
  };

  return {
    data,
    error,
    drafts,
    load,
    pendingChanges,
    setDraft,
    restoreDraft,
    discardAll,
    saveChanges,
  };
}
