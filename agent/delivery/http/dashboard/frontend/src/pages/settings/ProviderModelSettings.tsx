import { createMemo, createResource, createSignal, createUniqueId, For, Show } from "solid-js";

import { Button } from "@/components/Button";
import { SelectControl } from "@/components/SelectControl";
import { apiFetch } from "@/lib/api";
import { isContextWindow, readModelProfiles, type ModelProfileDraft } from "@/lib/modelProfiles";

type ModelCapabilities = {
  context_window: number;
  reasoning_effort_levels: string[] | null;
  reasoning_effort_default: string | null;
};

const COMMON_LEVELS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const EFFORT_PATTERN = /^[a-z][a-z0-9_-]{0,63}$/;
const INHERIT_DEFAULT = "";
const PROVIDER_DEFAULT = "@provider";

export function ProviderModelSettings(props: {
  provider: string;
  defaultModel: string;
  modelIds: string[];
  savedValue: unknown;
  draft: unknown;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const id = createUniqueId();
  const firstModel = props.defaultModel || props.modelIds[0] || "";
  const [modelId, setModelId] = createSignal(firstModel);
  const [modelInput, setModelInput] = createSignal(firstModel);
  const [newLevel, setNewLevel] = createSignal("");
  const [levelError, setLevelError] = createSignal("");
  const profiles = createMemo(() => readModelProfiles(props.draft));
  const savedProfiles = createMemo(() => readModelProfiles(props.savedValue));
  const profile = () => Object.hasOwn(profiles(), modelId()) ? profiles()[modelId()] || {} : {};
  const [lookup] = createResource(
    () => modelId() || false,
    async (model) => {
      const endpoint = `/dashboard-api/providers/${encodeURIComponent(props.provider)}/model-capabilities`;
      try {
        const capabilities = await apiFetch<ModelCapabilities>(`${endpoint}?${new URLSearchParams({ model })}`);
        return { model, capabilities };
      } catch {
        return { model, capabilities: undefined };
      }
    },
  );
  const result = () => lookup.latest?.model === modelId() ? lookup.latest : undefined;
  const automatic = () => result()?.capabilities;
  const automaticWindow = () => automatic()?.context_window?.toLocaleString();
  const automaticLevels = () => automatic()?.reasoning_effort_levels;
  const custom = () => profile().reasoning_effort_levels !== undefined;
  const selectedLevels = () => profile().reasoning_effort_levels ?? automaticLevels() ?? [];
  const candidates = createMemo(() => {
    const saved = Object.hasOwn(savedProfiles(), modelId()) ? savedProfiles()[modelId()] : undefined;
    return [...new Set([...COMMON_LEVELS, ...(automaticLevels() ?? []), ...(saved?.reasoning_effort_levels ?? []), ...selectedLevels()])];
  });
  const contextInvalid = () => profile().context_window !== undefined && !isContextWindow(profile().context_window);
  const defaultValue = () => {
    const value = profile().reasoning_effort_default;
    return value === null ? PROVIDER_DEFAULT : value ?? INHERIT_DEFAULT;
  };
  const defaultOptions = createMemo(() => {
    const inferred = automatic()?.reasoning_effort_default;
    const levels = selectedLevels();
    const options = [
      { value: INHERIT_DEFAULT, label: inferred && levels.includes(inferred) ? `Automatic (${inferred})` : "Automatic" },
      { value: PROVIDER_DEFAULT, label: "Provider default" },
      ...levels.map((level) => ({ value: level, label: level })),
    ];
    const value = defaultValue();
    if (!options.some((option) => option.value === value)) {
      options.push({ value, label: `${value} (unavailable)` });
    }
    return options;
  });

  const selectModel = () => {
    const next = modelInput().trim();
    if (!next) return;
    setModelId(next);
    setModelInput(next);
    setNewLevel("");
    setLevelError("");
  };

  const updateProfile = (change: Partial<ModelProfileDraft>) => {
    const next = { ...profile(), ...change };
    const updated = { ...profiles(), [modelId()]: next };
    if (Object.values(next).every((value) => value === undefined)) delete updated[modelId()];
    props.onChange(JSON.stringify(updated));
  };

  const updateLevels = (levels: string[] | undefined) => {
    const currentDefault = profile().reasoning_effort_default;
    const effectiveLevels = levels ?? automaticLevels() ?? [];
    updateProfile({
      reasoning_effort_levels: levels,
      reasoning_effort_default: currentDefault && !effectiveLevels.includes(currentDefault) ? undefined : currentDefault,
    });
  };

  const addLevel = () => {
    const level = newLevel().trim();
    if (!EFFORT_PATTERN.test(level) || level === "auto") {
      setLevelError("Use a lowercase identifier starting with a letter, up to 64 characters. Auto is reserved.");
      return;
    }
    if (candidates().includes(level)) {
      setLevelError("This level is already in the checklist.");
      return;
    }
    updateLevels([...selectedLevels(), level]);
    setNewLevel("");
    setLevelError("");
  };

  return (
    <section class="panel provider-detail-panel" aria-labelledby={`${id}-heading`}>
      <h3 class="provider-section-heading" id={`${id}-heading`}>Model Settings</h3>
      <div class="stack provider-model-settings">
        <div class="field">
          <label for={`${id}-model`}>Model ID</label>
          <div class="provider-model-settings-row">
            <input id={`${id}-model`} class="input" value={modelInput()} list={`${id}-models`} disabled={props.disabled}
              placeholder="Select or enter a model ID"
              onInput={(event) => setModelInput(event.currentTarget.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  selectModel();
                }
              }} />
            <datalist id={`${id}-models`}>
              <For each={props.modelIds}>{(model) => <option value={model} />}</For>
            </datalist>
            <Button type="button" onClick={selectModel}
              disabled={props.disabled || !modelInput().trim() || modelInput().trim() === modelId()}>
              Edit model
            </Button>
          </div>
        </div>
        <Show when={modelId()}>
          <h4 class="provider-model-settings-id mono">{modelId()}</h4>
          <div class="field">
            <label for={`${id}-context`}>Max context (tokens)</label>
            <input id={`${id}-context`} class="input" inputmode="numeric" disabled={props.disabled}
              value={profile().context_window ?? ""}
              placeholder={automaticWindow() ?? "Automatic"}
              aria-invalid={contextInvalid()}
              aria-describedby={`${id}-context-hint`}
              onInput={(event) => {
                const value = event.currentTarget.value.trim();
                const number = Number(value);
                const valid = /^\d+$/.test(value) && isContextWindow(number);
                updateProfile({ context_window: valid ? number : value || undefined });
              }} />
            <span id={`${id}-context-hint`} class={contextInvalid() ? "form-field-error" : "hint"}>
              {contextInvalid()
                ? "Enter a positive whole number of tokens."
                : automaticWindow()
                  ? `Automatic limit: ${automaticWindow()} tokens. Leave blank to use it.`
                  : "Leave blank to use the automatic limit."}
            </span>
          </div>
          <fieldset class="provider-thinking-settings stack" disabled={props.disabled}>
            <legend>Thinking levels</legend>
            <Show when={!custom()}>
              <span class="hint" role="status">
                {automaticLevels()?.length
                  ? `Detected: ${automaticLevels()!.join(", ")}`
                  : lookup.loading
                    ? "Loading model capabilities…"
                    : automaticLevels()?.length === 0
                      ? "This model has no detected selectable thinking levels."
                      : "Thinking levels are unknown for this model."}
              </span>
            </Show>
            <label class="provider-model-checkbox">
              <input type="checkbox" checked={custom()} disabled={lookup.loading && !custom()} onChange={(event) => {
                updateLevels(event.currentTarget.checked ? [...selectedLevels()] : undefined);
                setLevelError("");
              }} />
              Customize thinking levels
            </label>
            <Show when={custom()}>
              <div class="row-wrap" role="group" aria-label="Supported thinking levels">
                <For each={candidates()}>{(level) => (
                  <label class="provider-model-checkbox">
                    <input type="checkbox" checked={selectedLevels().includes(level)}
                      onChange={(event) => updateLevels(event.currentTarget.checked
                        ? [...selectedLevels(), level]
                        : selectedLevels().filter((item) => item !== level))} />
                    {level}
                  </label>
                )}</For>
              </div>
              <div class="field">
                <label for={`${id}-level`}>Custom level</label>
                <div class="provider-model-settings-row">
                  <input id={`${id}-level`} class="input" value={newLevel()} placeholder="e.g. extra-high"
                    aria-invalid={Boolean(levelError())}
                    aria-describedby={levelError() ? `${id}-level-error` : undefined}
                    onInput={(event) => { setNewLevel(event.currentTarget.value); setLevelError(""); }}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault();
                        if (newLevel().trim()) addLevel();
                      }
                    }} />
                  <Button type="button" onClick={addLevel} disabled={!newLevel().trim()}>Add level</Button>
                </div>
                <Show when={levelError()}><span id={`${id}-level-error`} class="form-field-error" role="alert">{levelError()}</span></Show>
              </div>
            </Show>
            <Show when={selectedLevels().length > 0 || defaultValue() !== INHERIT_DEFAULT}>
              <div class="field">
                <label>Default thinking level</label>
                <SelectControl ariaLabel="Default thinking level" value={defaultValue()}
                  options={defaultOptions()} disabled={props.disabled}
                  onChange={(value) => updateProfile({
                    reasoning_effort_default: value === PROVIDER_DEFAULT ? null : value || undefined,
                  })} />
              </div>
            </Show>
          </fieldset>
        </Show>
      </div>
    </section>
  );
}
