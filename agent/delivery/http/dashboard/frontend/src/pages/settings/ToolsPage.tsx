import { batch, createMemo, createSignal, For, onMount, Show } from "solid-js";
import { unwrap } from "solid-js/store";
import { RotateCcw } from "lucide-solid";

import { SettingsResourceToolbar } from "@/components/SettingsResourceToolbar";
import { DataGate } from "@/components/State";
import type { SettingInfo } from "@/types";

import { SettingsLayout } from "./SettingsLayout";
import { useNavigate } from "@solidjs/router";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import { keepSettingsDraft, takeSettingsDraft } from "@/lib/settingsDrafts";
import {
  type PendingChange,
  SettingRow,
  SettingsConfirmDialog,
  SettingsEmptyState,
  SettingsPendingBar,
  SettingsSection,
  useSettingsData,
} from "./shared";

function toolNameFromKey(key: string): string {
  const parts = key.split(".");
  return parts.length >= 3 ? parts[1] : "general";
}

export function ToolsPage() {
  const navigate = useNavigate();
  let preservingDraft = false;
  const {
    data,
    error,
    drafts,
    load,
    pendingChanges,
    setDraft,
    restoreDraft,
    discardAll,
    saveChanges,
  } = useSettingsData("/dashboard-api/tools");

  const [search, setSearch] = createSignal("");
  const [confirmOpen, setConfirmOpen] = createSignal(false);
  const [saving, setSaving] = createSignal(false);

  const loadWithDraft = async () => {
    await load();
    if (!data()) return;
    const saved = takeSettingsDraft<Record<string, unknown>>("tools");
    if (saved) batch(() => {
      for (const [key, value] of Object.entries(saved)) setDraft(key, value);
    });
  };
  onMount(() => { void loadWithDraft(); });
  useUnsavedChanges(() => !preservingDraft && pendingChanges().length > 0, discardAll);
  const connectionKindForTool = (
    tool: string,
    payload: NonNullable<ReturnType<typeof data>>,
    currentDrafts: Record<string, unknown>,
  ) => {
    const depKey = `tools.${tool}.provider`;
    const schema = payload.tool_config_schemas?.[tool];
    const draftVal = currentDrafts[depKey];
    const provider =
      draftVal !== undefined && draftVal !== null && draftVal !== ""
        ? String(draftVal)
        : payload.settings[depKey]?.value ??
          schema?.fields.find((f) => f.name === "provider")?.default ??
          "auto";
    const normalized = String(provider).toLowerCase();
    if (tool === "web_search" && ["google", "tavily", "brave", "bing", "firecrawl"].includes(normalized)) return normalized;
    if (tool === "web_fetch" && ["firecrawl", "tavily"].includes(normalized)) return normalized;
    return tool === "web_fetch" ? "firecrawl" : "tavily";
  };
  const createConnection = (tool: string) => {
    keepSettingsDraft("tools", unwrap(drafts()));
    preservingDraft = true;
    const payload = data();
    const kind = payload ? connectionKindForTool(tool, payload, drafts()) : "tavily";
    navigate(`/settings/providers?tab=web&new=${kind}&returnTo=%2Fsettings%2Ftools`);
  };

  const isSettingVisible = (
    key: string,
    payload: NonNullable<ReturnType<typeof data>>,
    currentDrafts: Record<string, unknown>,
  ) => {
    const parts = key.split(".");
    if (parts.length < 3 || parts[0] !== "tools") return true;
    const tool = parts[1];
    const fieldName = parts.slice(2).join(".");
    const schema = payload.tool_config_schemas?.[tool];
    if (!schema) return true;
    const field = schema.fields.find((f) => f.name === fieldName);
    if (!field || !field.show_when || Object.keys(field.show_when).length === 0) {
      return true;
    }
    for (const [depField, allowedValues] of Object.entries(field.show_when)) {
      const depKey = `tools.${tool}.${depField}`;
      const depVal =
        currentDrafts[depKey] !== undefined && currentDrafts[depKey] !== null && currentDrafts[depKey] !== ""
          ? currentDrafts[depKey]
          : payload.settings[depKey]?.value ??
            schema.fields.find((f) => f.name === depField)?.default ??
            "";
      if (!allowedValues.includes(String(depVal))) {
        return false;
      }
    }
    return true;
  };

  const toolGroups = createMemo(() => {
    const payload = data();
    if (!payload) return [];
    const needle = search().trim().toLowerCase();
    const currentDrafts = drafts();
    const grouped: Record<string, [string, SettingInfo][]> = {};
    for (const [key, info] of Object.entries(payload.settings)) {
      const tool = toolNameFromKey(key);
      if (!isSettingVisible(key, payload, currentDrafts)) continue;
      const haystack = [key, info.label, info.description, tool].join(" ").toLowerCase();
      if (needle && !haystack.includes(needle)) continue;
      (grouped[tool] ||= []).push([key, info]);
    }
    return Object.entries(grouped)
      .map(([tool, entries]) => {
        const schema = payload.tool_config_schemas?.[tool];
        const fieldIndex = (k: string) => {
          const fn = k.split(".").slice(2).join(".");
          const idx = schema?.fields.findIndex((f) => f.name === fn) ?? -1;
          return idx === -1 ? 999 : idx;
        };
        return {
          tool,
          entries: entries.sort(([a], [b]) => {
            const idxA = fieldIndex(a);
            const idxB = fieldIndex(b);
            if (idxA !== idxB) return idxA - idxB;
            return a.localeCompare(b);
          }),
        };
      })
      .sort((a, b) => a.tool.localeCompare(b.tool));
  });

  const totalVisible = createMemo(() =>
    toolGroups().reduce((acc, group) => acc + group.entries.length, 0),
  );

  const handleSave = async () => {
    setSaving(true);
    try {
      await saveChanges(() => setConfirmOpen(false));
    } finally {
      setSaving(false);
    }
  };

  return (
    <SettingsLayout
      title="Tool Configuration"
      description="Global configuration and provider defaults for built-in tools."
      breadcrumbLabel="Tools"
    >
      <DataGate data={data()} error={error()} onRetry={loadWithDraft}>
        {(payload) => (
          <div class="stack settings-page-stack">
            <div class="settings-config-header">
              <div class="settings-toolbar-container">
                <div class="settings-toolbar-search-wrap">
                  <SettingsResourceToolbar
                    searchValue={search()}
                    searchPlaceholder="Search tools or settings by name, key, or description…"
                    onSearchInput={setSearch}
                  />
                </div>
              </div>
              <Show when={search().trim()}>
                <div class="hint settings-search-meta">
                  Found <strong>{totalVisible()}</strong> setting{totalVisible() === 1 ? "" : "s"}
                  {" in "}
                  <strong>{toolGroups().length}</strong> tool{toolGroups().length === 1 ? "" : "s"}
                  {" for “"}
                  {search().trim()}
                  {"”"}
                </div>
              </Show>
            </div>

            <Show
              when={toolGroups().length > 0}
              fallback={
                <SettingsEmptyState
                  title="No tool settings match your search"
                  hint="Try a different term or clear the search."
                  action={
                    <button class="btn" data-size="sm" type="button" onClick={() => setSearch("")}>
                      <RotateCcw size={13} /> Clear filters
                    </button>
                  }
                />
              }
            >
              <div class="settings-sections-wrapper">
                <For each={toolGroups()}>
                  {(group) => {
                    const sectionTooltip = () => {
                      if (group.tool === "web_search") {
                        return (drafts()["tools.web_search.provider"] ?? payload().settings["tools.web_search.provider"]?.value) === "duckduckgo"
                          ? "DuckDuckGo operates without API credentials. For other providers, manage credentials in Providers → Search & Web."
                          : "Credentials are managed in Providers → Search & Web. Use a shared default or select a named connection.";
                      }
                      if (group.tool === "web_fetch") {
                        return (drafts()["tools.web_fetch.provider"] ?? payload().settings["tools.web_fetch.provider"]?.value) === "local"
                          ? "Local fetch operates directly via HTTP without API credentials. For other providers, manage credentials in Providers → Search & Web."
                          : "Credentials are managed in Providers → Search & Web. Use a shared default or select a named connection.";
                      }
                      return undefined;
                    };
                    return (
                      <SettingsSection
                        title={group.tool}
                        count={group.entries.length}
                        tooltip={sectionTooltip()}
                        actions={
                          <Show when={group.tool === "web_search" || group.tool === "web_fetch"}>
                            <button class="btn" data-size="sm" type="button" onClick={() => createConnection(group.tool)}>
                              New connection
                            </button>
                          </Show>
                        }
                      >
                        <div class="settings-list settings-table">
                          <For each={group.entries as [string, SettingInfo][]}>
                            {([key, info]: [string, SettingInfo]) => (
                              <SettingRow
                                settingKey={key}
                                info={info}
                                draft={drafts()[key]}
                                dirty={pendingChanges().some((change: PendingChange) => change.key === key)}
                                trimToolPrefix
                                onChange={(value) => setDraft(key, value)}
                                onRestore={() => restoreDraft(key)}
                              />
                            )}
                          </For>
                        </div>
                      </SettingsSection>
                    );
                  }}
                </For>
              </div>
            </Show>

            <SettingsPendingBar
              count={pendingChanges().length}
              saving={saving()}
              onDiscard={discardAll}
              onSave={() => setConfirmOpen(true)}
            />

            <SettingsConfirmDialog
              open={confirmOpen()}
              saving={saving()}
              changes={pendingChanges()}
              settings={payload().settings}
              onClose={() => setConfirmOpen(false)}
              onConfirm={handleSave}
            />
          </div>
        )}
      </DataGate>
    </SettingsLayout>
  );
}
