import { useSettingsList } from "@/lib/useSettingsList";
import { A } from "@solidjs/router";
import { createMemo, For, onMount, Show } from "solid-js";
import {
  ArrowRight,
  Layers,
  RotateCcw,
  Route,
  ShieldCheck,
  Workflow,
  Wrench,
} from "lucide-solid";

import { Button } from "@/components/Button";
import { SettingsResourceToolbar } from "@/components/SettingsResourceToolbar";
import { DataGate } from "@/components/State";
import { FormSelect } from "@/components/forms";
import type { DecisionsPayload, SettingInfo } from "@/types";

import { DecisionConnectionSelect } from "./DecisionConnectionSelect";
import { SettingsLayout } from "./SettingsLayout";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import {
  type PendingChange,
  SettingRow,
  SettingsConfirmDialog,
  SettingsEmptyState,
  SettingsPendingBar,
  SettingsSection,
} from "./shared";

const DOMAIN_EVALUATORS = [
  {
    name: "Agent Routing",
    status: "Active (Production)",
    icon: Route,
  },
  {
    name: "Channel Inbound Triage",
    status: "Ready",
    icon: Workflow,
  },
  {
    name: "Tool Pre-Filtering",
    status: "Ready",
    icon: Wrench,
  },
  {
    name: "Research Loop Termination",
    status: "Ready",
    icon: Layers,
  },
  {
    name: "Safety & Guardrails",
    status: "Ready",
    icon: ShieldCheck,
  },
];

export function DecisionsPage() {
  const {
    data,
    error,
    drafts,
    load,
    pendingChanges,
    setDraft,
    restoreDraft,
    discardAll,
    search, setSearch, matchesSearch, confirmOpen, setConfirmOpen, saving, handleSave,
  } = useSettingsList<DecisionsPayload>("/dashboard-api/decisions", { saveEndpoint: "/dashboard-api/decisions" });


  onMount(() => {
    load();
  });

  useUnsavedChanges(() => pendingChanges().length > 0, discardAll);

  const mode = () => String(drafts()["decision.router.mode"] || "cascade");
  const decisionProviders = () => data()?.decision_providers.providers || [];
  const llmOptions = createMemo(() => {
    const options = data()?.llm_model_options || [];
    const value = String(drafts()["decision.router.llm_model"] || "");
    return [
      { value: "", label: "Use current agent model selection" },
      ...(value && !options.some((option) => option.value === value)
        ? [{ value, label: `${value} (unavailable)`, disabled: true }] : []),
      ...options,
    ];
  });

  const routingSettings = createMemo(() => {
    const payload = data();
    if (!payload?.settings) return [];
    const keys = ["decision.router.mode", "decision.default_provider", "decision.router.llm_model",
      "decision.router.threshold", "decision.router.log_telemetry"];
    return keys.filter((key) => payload.settings[key]).map((key): [string, SettingInfo] => [key, payload.settings[key]]).filter(([key, info]) => {
      if (key === "decision.default_provider" && mode() === "llm_only") return false;
      if (key === "decision.router.llm_model" && mode() === "clef_only") return false;
      return matchesSearch(key, info.label, info.description);
    });
  });

  return (
    <SettingsLayout
      title="Decisions & Routing"
      description="Fast-path routing and confidence thresholds for domain decision models."
      breadcrumbLabel="Decisions"
    >
      <DataGate data={data()} error={error()} onRetry={load}>
        {(payload) => (
          <div class="stack settings-page-stack">
            <div class="settings-config-header">
              <div class="settings-toolbar-container">
                <div class="settings-toolbar-search-wrap">
                  <SettingsResourceToolbar
                    searchValue={search()}
                    searchPlaceholder="Search decision settings…"
                    onSearchInput={setSearch}
                    actions={
                      <A class="btn" data-size="sm" href="/settings/providers?tab=decision">
                        Decision Providers <ArrowRight size={13} />
                      </A>
                    }
                  />
                </div>
              </div>
            </div>

            <div class="settings-sections-wrapper">
              {/* Section 1: Router Strategy */}
              <Show
                when={routingSettings().length > 0}
                fallback={
                  <SettingsEmptyState
                    title="No decision settings match your search"
                    hint="Try a different term or clear the search."
                    action={
                      <Button size="sm" type="button" onClick={() => setSearch("")}>
                        <RotateCcw size={13} /> Clear search
                      </Button>
                    }
                  />
                }
              >
                <SettingsSection
                  title="Agent Routing Strategy"
                  count={routingSettings().length}
                  tooltip={
                    <div class="stack" style={{ gap: "6px" }}>
                      <p>
                        Evaluates system state against typed schemas (choice, noul, score) with calibrated probabilities.
                        In Cascade mode, high-confidence queries route immediately and low-confidence queries fall back to the LLM.
                      </p>
                      <A href="/settings/providers?tab=decision">Configure Google or Cloudflare in Decision Model Providers</A>
                    </div>
                  }
                >
                  <div class="settings-list settings-table">
                    <For each={routingSettings() as [string, SettingInfo][]}>
                      {([key, info]) => (
                        <SettingRow
                          settingKey={key}
                          info={info}
                          draft={drafts()[key]}
                          dirty={pendingChanges().some((change: PendingChange) => change.key === key)}
                          tooltip={
                            key === "decision.default_provider"
                              ? "Updates the shared Decision default in Providers."
                              : key === "decision.router.llm_model"
                                ? "Used for LLM-only routing, shadow, and cascade fallback."
                                : undefined
                          }
                          onChange={(value) => setDraft(key, value)}
                          onRestore={() => restoreDraft(key)}
                          control={key === "decision.default_provider" ? (
                            <div class="stack" data-decision-model-control>
                              <DecisionConnectionSelect
                                providers={decisionProviders()} value={String(drafts()[key] || "")}
                                label="Decision Model" placeholder="Legacy / environment fallback"
                                configuredOnly allowFallback disabled={saving()}
                                onChange={(value) => setDraft(key, value)}
                              />
                              <Show when={!decisionProviders().some((provider) => provider.configured)}>
                                <p class="hint">No configured Decision connections. <A href="/settings/providers?tab=catalog&kind=decision">Configure a Decision provider</A>.</p>
                              </Show>
                            </div>
                          ) : key === "decision.router.llm_model" ? (
                            <div class="stack" data-router-llm-control>
                              <FormSelect
                                value={String(drafts()[key] || "")} options={llmOptions()}
                                ariaLabel="Router LLM Model" disabled={saving()}
                                onChange={(value) => setDraft(key, value)}
                              />
                              <Show when={!data()?.llm_model_options.length}>
                                <p class="hint">No configured LLM models available. <A href="/settings/providers?kind=llm">Configure Models</A>.</p>
                              </Show>
                            </div>
                          ) : undefined}
                        />
                      )}
                    </For>
                  </div>
                </SettingsSection>
              </Show>

              {/* Section 2: Extensible Domain Evaluators */}
              <SettingsSection
                title="Multi-Domain Decision Evaluators"
              >
                <div class="decision-evaluators-grid">
                  <For each={DOMAIN_EVALUATORS}>
                    {(evaluator) => {
                      const IconComponent = evaluator.icon;
                      return (
                        <div class="panel decision-evaluator-card">
                          <div class="decision-evaluator-icon">
                            <IconComponent size={16} />
                          </div>
                          <div class="decision-evaluator-body">
                            <div class="decision-evaluator-head">
                              <span class="decision-evaluator-name">
                                {evaluator.name}
                              </span>
                              <span class="decision-evaluator-status">
                                {evaluator.status}
                              </span>
                            </div>
                          </div>
                        </div>
                      );
                    }}
                  </For>
                </div>
              </SettingsSection>
            </div>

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
