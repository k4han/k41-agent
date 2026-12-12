import { createSignal, onCleanup, onMount, Show } from "solid-js";
import { Check, Clock, Eye, MessageSquare, Monitor, Moon, Sun } from "lucide-solid";

import { InfoTooltip } from "@/components/InfoTooltip";
import { useToast } from "@/components/Toast";
import { FormSelect } from "@/components/FormSelect";
import { apiFetch, putJson } from "@/lib/api";
import {
  CHAT_TRANSCRIPT_DISPLAY_OPTIONS, chatTranscriptDisplayMode, setChatTranscriptDisplayMode,
  setShowWorkspaceResults, showWorkspaceResults,
} from "@/lib/chatTranscriptPreference";
import { STORAGE_KEYS, THEME_OPTIONS } from "@/lib/uiConstants";
import { useShowThinking } from "@/lib/useShowThinking";
import type { SettingsPayload } from "@/types";

import { SettingsLayout } from "./SettingsLayout";

type ThemeMode = "light" | "dark" | "system";
const TERMINAL_TWO_LINE_PROMPT_KEY = "display.terminal_two_line_prompt";

export function AppearancePage() {
  const [dark, setDark] = createSignal(false);
  const [mode, setMode] = createSignal<ThemeMode>("system");
  const [systemDark, setSystemDark] = createSignal(false);

  const [timezone, setTimezone] = createSignal("UTC");
  const [timezoneOptions, setTimezoneOptions] = createSignal<string[]>(["UTC"]);
  const [twoLineTerminalPrompt, setTwoLineTerminalPrompt] = createSignal(false);
  const [loadingConfig, setLoadingConfig] = createSignal(false);
  const [configError, setConfigError] = createSignal("");
  const [savingTimezone, setSavingTimezone] = createSignal(false);
  const [savingTerminalPrompt, setSavingTerminalPrompt] = createSignal(false);
  const { showThinking, toggleShowThinking } = useShowThinking();

  const { showToast } = useToast();

  const syncFromStorage = () => {
    const stored = window.localStorage.getItem(STORAGE_KEYS.THEME) as ThemeMode | null;
    const sys = window.matchMedia("(prefers-color-scheme: dark)").matches;
    setSystemDark(sys);
    if (!stored || stored === THEME_OPTIONS.SYSTEM) {
      setMode("system");
      setDark(sys);
    } else {
      setMode(stored as ThemeMode);
      setDark(stored === THEME_OPTIONS.DARK);
    }
  };

  const loadServerSettings = async () => {
    setLoadingConfig(true);
    setConfigError("");
    try {
      const payload = await apiFetch<SettingsPayload>("/dashboard-api/config");
      if (payload?.settings) {
        setTwoLineTerminalPrompt(payload.settings[TERMINAL_TWO_LINE_PROMPT_KEY]?.value === true);
        const tzInfo = payload.settings["display.timezone"];
        if (tzInfo) {
          setTimezone(String(tzInfo.value || "UTC"));
          if (Array.isArray(tzInfo.options) && tzInfo.options.length > 0) {
            setTimezoneOptions(tzInfo.options.map(String));
          }
        }
      }
    } catch (err) {
      setConfigError(err instanceof Error ? err.message : "Could not load display settings.");
    } finally {
      setLoadingConfig(false);
    }
  };

  onMount(() => {
    syncFromStorage();
    loadServerSettings();

    const mql = window.matchMedia("(prefers-color-scheme: dark)");
    const handler = () => {
      setSystemDark(mql.matches);
      if (mode() === "system") {
        setDark(mql.matches);
        document.documentElement.classList.toggle("dark", mql.matches);
      }
    };
    mql.addEventListener("change", handler);
    const onStorage = (e: StorageEvent) => {
      if (e.key === STORAGE_KEYS.THEME) syncFromStorage();
    };
    window.addEventListener("storage", onStorage);
    return () => {
      mql.removeEventListener("change", handler);
      window.removeEventListener("storage", onStorage);
    };
  });

  const setTheme = (next: ThemeMode) => {
    if (next === THEME_OPTIONS.SYSTEM) {
      window.localStorage.removeItem(STORAGE_KEYS.THEME);
      const sys = window.matchMedia("(prefers-color-scheme: dark)").matches;
      setMode("system");
      setDark(sys);
      document.documentElement.classList.toggle("dark", sys);
    } else {
      const isDark = next === THEME_OPTIONS.DARK;
      setMode(next);
      setDark(isDark);
      document.documentElement.classList.toggle("dark", isDark);
      window.localStorage.setItem(STORAGE_KEYS.THEME, next);
    }
  };

  const handleTimezoneChange = async (newTz: string) => {
    const previousTz = timezone();
    setTimezone(newTz);
    setSavingTimezone(true);
    try {
      await putJson("/settings", {
        values: { "display.timezone": newTz },
      });
      showToast("Display timezone updated.", "success");
    } catch (err) {
      setTimezone(previousTz);
      showToast(err instanceof Error ? err.message : "Failed to update timezone", "error");
    } finally {
      setSavingTimezone(false);
    }
  };

  const toggleTerminalPrompt = async () => {
    const next = !twoLineTerminalPrompt();
    setSavingTerminalPrompt(true);
    try {
      await putJson(`/settings/${TERMINAL_TWO_LINE_PROMPT_KEY}`, { value: next });
      setTwoLineTerminalPrompt(next);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Failed to update terminal prompt.", "error");
    } finally {
      setSavingTerminalPrompt(false);
    }
  };

  const resolvedLabel = () => {
    if (mode() === "system") return systemDark() ? "Dark (system)" : "Light (system)";
    return mode() === "dark" ? "Dark" : "Light";
  };

  return (
    <SettingsLayout
      title="Appearance"
      description="Theme, display timezone, and interface preferences."
      breadcrumbLabel="Appearance"
      contentWidth="narrow"
    >
      <div class="stack appearance-stack">
        {/* Theme section */}
        <section class="panel appearance-panel">
          <div class="panel-header">
            <div class="panel-title row">
              {dark() ? <Moon size={14} /> : <Sun size={14} />}
              Theme
              <InfoTooltip
                text="Choose System to follow your OS theme automatically. Saved locally in this browser."
                label="About Theme"
              />
              <span class="badge">{resolvedLabel()}</span>
            </div>
          </div>
          <div class="panel-body">
            <div class="stack appearance-panel-stack">
              <div class="theme-selector">
                <button
                  class={`theme-option ${mode() === "light" ? "active" : ""}`}
                  type="button"
                  aria-pressed={mode() === "light"}
                  onClick={() => setTheme("light")}
                >
                  <span class="theme-option-icon">
                    <Sun size={20} />
                  </span>
                  <span class="theme-option-label">Light</span>
                  <Show when={mode() === "light"}>
                    <span class="theme-option-check"><Check size={12} /></span>
                  </Show>
                </button>
                <button
                  class={`theme-option ${mode() === "dark" ? "active" : ""}`}
                  type="button"
                  aria-pressed={mode() === "dark"}
                  onClick={() => setTheme("dark")}
                >
                  <span class="theme-option-icon">
                    <Moon size={20} />
                  </span>
                  <span class="theme-option-label">Dark</span>
                  <Show when={mode() === "dark"}>
                    <span class="theme-option-check"><Check size={12} /></span>
                  </Show>
                </button>
                <button
                  class={`theme-option ${mode() === "system" ? "active" : ""}`}
                  type="button"
                  aria-pressed={mode() === "system"}
                  onClick={() => setTheme("system")}
                >
                  <span class="theme-option-icon">
                    <Monitor size={20} />
                  </span>
                  <span class="theme-option-label">System</span>
                  <Show when={mode() === "system"}>
                    <span class="theme-option-check"><Check size={12} /></span>
                  </Show>
                </button>
              </div>

              <div class="appearance-preview">
                <div class="appearance-preview-header">
                  <Eye size={13} />
                  <span>Preview</span>
                </div>
                <div class="appearance-preview-body">
                  <div class="appearance-preview-mock">
                    <div class="appearance-mock-topbar">
                      <span class="appearance-mock-dot" aria-hidden="true" />
                      <span class="appearance-mock-dot" aria-hidden="true" />
                      <span class="appearance-mock-dot" aria-hidden="true" />
                      <span class="appearance-mock-title">Dashboard preview</span>
                    </div>
                    <div class="appearance-mock-content">
                      <div class="appearance-mock-card">
                        <div class="appearance-mock-line" style={{ width: "62%" }} />
                        <div class="appearance-mock-line short" />
                        <div class="appearance-mock-actions">
                          <span class="appearance-mock-btn primary">Primary</span>
                          <span class="appearance-mock-btn">Default</span>
                        </div>
                      </div>
                      <div class="appearance-mock-card muted">
                        <div class="appearance-mock-line" style={{ width: "46%" }} />
                        <div class="appearance-mock-line short" style={{ width: "78%" }} />
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Display & Localization */}
        <section class="panel">
          <div class="panel-header">
            <div class="panel-title row">
              <Clock size={14} />
              Display & Localization
            </div>
          </div>
          <div class="panel-body">
            <div class="stack">
              <div class="form-field">
                <label class="form-label settings-label-row" for="setting-timezone">
                  Display Timezone
                  <InfoTooltip
                    text="Used to format timestamps across session history, logs, and tables."
                    label="About Display Timezone"
                  />
                </label>
                <FormSelect
                  id="setting-timezone"
                  ariaLabel="Display Timezone"
                  disabled={loadingConfig() || savingTimezone()}
                  value={timezone()}
                  options={timezoneOptions().map((value) => ({ value, label: value }))}
                  onChange={handleTimezoneChange}
                />
              </div>
              <div class="row appearance-row-between">
                <div>
                  <div id="appearance-terminal-prompt-label" class="appearance-option-title">Two-line terminal prompt</div>
                  <div id="appearance-terminal-prompt-hint" class="hint">When off, new workspace terminals use the host shell's prompt. Applies to all users.</div>
                </div>
                <button
                  class="toggle-control"
                  data-state={twoLineTerminalPrompt() ? "checked" : "unchecked"}
                  type="button"
                  role="switch"
                  aria-checked={twoLineTerminalPrompt()}
                  aria-labelledby="appearance-terminal-prompt-label"
                  aria-describedby="appearance-terminal-prompt-hint"
                  disabled={loadingConfig() || Boolean(configError()) || savingTerminalPrompt()}
                  onClick={() => void toggleTerminalPrompt()}
                >
                  <span class="toggle-track">
                    <span class="toggle-thumb" />
                  </span>
                  <span class="toggle-text">{twoLineTerminalPrompt() ? "On" : "Off"}</span>
                </button>
              </div>
              <Show when={configError()}>
                <div class="row-wrap" role="alert">
                  <span class="hint text-danger">{configError()}</span>
                  <button class="btn" data-variant="secondary" data-size="sm" type="button" onClick={() => void loadServerSettings()}>
                    Retry
                  </button>
                </div>
              </Show>
            </div>
          </div>
        </section>

        {/* Chat Preferences */}
        <section class="panel">
          <div class="panel-header">
            <div class="panel-title row">
              <MessageSquare size={14} />
              Chat Preferences
            </div>
          </div>
          <div class="panel-body">
            <div class="stack">
              <div class="form-field">
                <label class="form-label" for="setting-chat-display">Chat display</label>
                <FormSelect
                  id="setting-chat-display"
                  ariaLabel="Chat display"
                  value={chatTranscriptDisplayMode()}
                  options={CHAT_TRANSCRIPT_DISPLAY_OPTIONS}
                  onChange={setChatTranscriptDisplayMode}
                />
              </div>
              <div class="row appearance-row-between">
                <div id="appearance-workspace-results-label" class="appearance-option-title">Show workspace results</div>
                <button
                  class="toggle-control"
                  data-state={showWorkspaceResults() ? "checked" : "unchecked"}
                  type="button"
                  role="switch"
                  aria-checked={showWorkspaceResults()}
                  aria-labelledby="appearance-workspace-results-label"
                  onClick={() => setShowWorkspaceResults(!showWorkspaceResults())}
                >
                  <span class="toggle-track">
                    <span class="toggle-thumb" />
                  </span>
                  <span class="toggle-text">{showWorkspaceResults() ? "Shown" : "Hidden"}</span>
                </button>
              </div>
              <div class="row appearance-row-between">
                <div class="settings-label-row">
                  <div id="appearance-show-thinking-label" class="appearance-option-title">Show model thinking</div>
                  <InfoTooltip
                    text="Show the reasoning of models that think before they answer. Saved in this browser."
                    label="About Show model thinking"
                  />
                </div>
                <button
                  class="toggle-control"
                  data-state={showThinking() ? "checked" : "unchecked"}
                  type="button"
                  role="switch"
                  aria-checked={showThinking()}
                  aria-labelledby="appearance-show-thinking-label"
                  onClick={toggleShowThinking}
                >
                  <span class="toggle-track">
                    <span class="toggle-thumb" />
                  </span>
                  <span class="toggle-text">{showThinking() ? "Shown" : "Hidden"}</span>
                </button>
              </div>
            </div>
          </div>
        </section>

      </div>
    </SettingsLayout>
  );
}
