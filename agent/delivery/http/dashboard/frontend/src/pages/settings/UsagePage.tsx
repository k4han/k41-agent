import "@/styles/routes/usage.css";

import { createMemo, createSignal, For, onMount, Show } from "solid-js";
import type { JSX } from "solid-js";
import {
  BarChart3,
  Briefcase,
  MessageCircle,
  RefreshCw,
  Search,
} from "lucide-solid";

import { DashboardTable } from "@/components/DashboardTable";
import { EmptyState } from "@/components/EmptyState";
import { MetricGrid } from "@/components/Metrics";
import { SelectControl } from "@/components/SelectControl";
import { DataGate } from "@/components/State";
import { apiFetch } from "@/lib/api";
import type {
  ThreadUsageDetail,
  UsagePayload,
  UsageRow,
  WorkspaceUsageDetail,
} from "@/types";

import { SettingsLayout } from "./SettingsLayout";

const PAGE_SIZE = 50;
type UsageTab = "users" | "workspaces" | "threads";

const CHART_COLORS = [
  "var(--chart-1, #2563eb)",
  "var(--chart-2, #10b981)",
  "var(--chart-3, #8b5cf6)",
  "var(--chart-4, #f59e0b)",
  "var(--chart-5, #ec4899)",
];

type UsageTabItem = {
  value: UsageTab;
  label: string;
  icon: (props: { size?: number }) => JSX.Element;
};

const TAB_ITEMS: UsageTabItem[] = [
  { value: "users", label: "User & Channel", icon: BarChart3 },
  { value: "workspaces", label: "Workspaces", icon: Briefcase },
  { value: "threads", label: "Conversations", icon: MessageCircle },
];

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function dateInputValue(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function defaultStartDate(): string {
  const date = new Date();
  date.setDate(date.getDate() - 6);
  return dateInputValue(date);
}

function defaultEndDate(): string {
  return dateInputValue(new Date());
}

function formatNumber(value: number): string {
  return new Intl.NumberFormat().format(value || 0);
}

function formatDateTime(value: string | null, timeZone?: string): string {
  if (!value) {
    return "-";
  }
  const options: Intl.DateTimeFormatOptions = {
    dateStyle: "medium",
    timeStyle: "short",
  };
  if (timeZone) {
    options.timeZone = timeZone;
  }
  try {
    return new Intl.DateTimeFormat(undefined, options).format(new Date(value));
  } catch {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(value));
  }
}

function optionKey(parts: Array<string | undefined>): string {
  return parts.map((part) => part || "").join("\t");
}

function parseOptionKey(value: string): string[] {
  return value.split("\t");
}

function resetOffsetOnChange(setter: (value: string) => void, setOffset: (value: number) => void) {
  return (value: string) => {
    setter(value);
    setOffset(0);
  };
}

function paginationStart(payload: UsagePayload): number {
  return payload.pagination.total > 0 ? payload.pagination.offset + 1 : 0;
}

function paginationEnd(payload: UsagePayload): number {
  return Math.min(payload.pagination.offset + payload.rows.length, payload.pagination.total);
}

function threadSearchText(row: ThreadUsageDetail): string {
  return [
    row.thread_id,
    row.title,
    row.agent_name,
    ...row.models.flatMap((item) => [item.provider, item.model]),
  ]
    .join(" ")
    .toLowerCase();
}

function filterThreads(rows: ThreadUsageDetail[], query: string): ThreadUsageDetail[] {
  const normalizedQuery = query.trim().toLowerCase();
  if (!normalizedQuery) {
    return rows;
  }
  return rows.filter((row) => threadSearchText(row).includes(normalizedQuery));
}

function tabCount(payload: UsagePayload, tab: UsageTab): number {
  if (tab === "users") {
    return payload.pagination.total;
  }
  if (tab === "workspaces") {
    return payload.workspaces?.length || 0;
  }
  return payload.threads?.length || 0;
}

function UsageEmpty(props: { message: string; hint?: string; icon?: JSX.Element }) {
  return (
    <EmptyState
      icon={props.icon || <BarChart3 size={24} />}
      message={props.message}
      hint={props.hint}
    />
  );
}

export function UsagePage() {
  const [data, setData] = createSignal<UsagePayload>();
  const [error, setError] = createSignal("");
  const [busy, setBusy] = createSignal(false);
  const [startDate, setStartDate] = createSignal(defaultStartDate());
  const [endDate, setEndDate] = createSignal(defaultEndDate());
  const [platform, setPlatform] = createSignal("");
  const [userId, setUserId] = createSignal("");
  const [channelId, setChannelId] = createSignal("");
  const [agent, setAgent] = createSignal("");
  const [provider, setProvider] = createSignal("");
  const [model, setModel] = createSignal("");
  const [callKind, setCallKind] = createSignal("");
  const [internalFilter, setInternalFilter] = createSignal("");
  const [threadSearch, setThreadSearch] = createSignal("");
  const [offset, setOffset] = createSignal(0);
  const [activeTab, setActiveTab] = createSignal<UsageTab>("users");
  const filterSignature = () =>
    JSON.stringify([startDate(), endDate(), platform(), userId(), channelId(), agent(), provider(), model(), callKind(), internalFilter()]);
  const [appliedFilterSignature, setAppliedFilterSignature] = createSignal(filterSignature());
  const filtersDirty = createMemo(() => filterSignature() !== appliedFilterSignature());

  const load = async (nextOffset = offset(), nextView: UsageTab = activeTab()) => {
    const requestedSignature = filterSignature();
    setError("");
    setBusy(true);
    try {
      const params = new URLSearchParams({
        start: startDate(),
        end: endDate(),
        limit: String(PAGE_SIZE),
        offset: String(nextOffset),
        view: nextView,
      });
      if (platform()) params.set("platform", platform());
      if (userId()) params.set("user_id", userId());
      if (channelId()) params.set("channel_id", channelId());
      if (agent()) params.set("agent", agent());
      if (provider()) params.set("provider", provider());
      if (model()) params.set("model", model());
      if (callKind()) params.set("call_kind", callKind());
      if (internalFilter()) params.set("internal", internalFilter());
      setData(await apiFetch<UsagePayload>(`/dashboard-api/usage?${params.toString()}`));
      setAppliedFilterSignature(requestedSignature);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load usage");
    } finally {
      setBusy(false);
    }
  };

  const selectedUser = createMemo(() =>
    userId() ? optionKey([platform(), userId()]) : optionKey(["", ""]),
  );
  const selectedChannel = createMemo(() =>
    channelId() ? optionKey([platform(), userId(), channelId()]) : optionKey(["", "", ""]),
  );

  const setSelectedUser = (value: string) => {
    const [nextPlatform, nextUserId] = parseOptionKey(value);
    setPlatform(nextPlatform || "");
    setUserId(nextUserId || "");
    setChannelId("");
    setOffset(0);
  };

  const setSelectedChannel = (value: string) => {
    const [nextPlatform, nextUserId, nextChannelId] = parseOptionKey(value);
    setPlatform(nextPlatform || "");
    setUserId(nextUserId || "");
    setChannelId(nextChannelId || "");
    setOffset(0);
  };

  const clearFilters = () => {
    setStartDate(defaultStartDate());
    setEndDate(defaultEndDate());
    setPlatform("");
    setUserId("");
    setChannelId("");
    setAgent("");
    setProvider("");
    setModel("");
    setCallKind("");
    setInternalFilter("");
    setThreadSearch("");
    setOffset(0);
    void load(0);
  };

  const nextPage = async () => {
    const next = data()?.pagination.next_offset;
    if (next === null || next === undefined) {
      return;
    }
    setOffset(next);
    await load(next);
  };

  const previousPage = async () => {
    const previous = Math.max(0, offset() - PAGE_SIZE);
    setOffset(previous);
    await load(previous);
  };

  const switchTab = (tab: UsageTab) => {
    const scrollY = window.scrollY;
    setActiveTab(tab);
    window.requestAnimationFrame(() => window.scrollTo({ top: scrollY }));
    void load(tab === "users" ? offset() : 0, tab).finally(() => {
      window.requestAnimationFrame(() => window.scrollTo({ top: scrollY }));
    });
  };

  onMount(load);

  return (
    <SettingsLayout
      title="Usage"
      breadcrumbLabel="Usage"
      contentWidth="wide"
    >
      <DataGate data={data()} error={error()} onRetry={() => load()}>
        {(payload) => (
          <div class="usage-page">
            <div class="usage-toolbar">
              <div class="usage-filter-group" role="tablist" aria-label="Usage view">
                <For each={TAB_ITEMS}>
                  {(item) => (
                    <button
                      class={`usage-filter-chip ${activeTab() === item.value ? "active" : ""}`}
                      type="button"
                      role="tab"
                      aria-selected={activeTab() === item.value}
                      onClick={() => switchTab(item.value)}
                    >
                      <span class="usage-filter-icon" aria-hidden="true">
                        {item.icon({ size: 13 })}
                      </span>
                      <span>{item.label}</span>
                      <span class="usage-filter-count">{tabCount(payload(), item.value)}</span>
                    </button>
                  )}
                </For>
              </div>
              <div class="usage-toolbar-right">
                <Show when={activeTab() === "threads"}>
                  <div class="usage-search">
                    <Search size={13} aria-hidden="true" />
                    <input
                      type="search"
                      aria-label="Search conversations by title, thread id, agent, or model"
                      placeholder="Search title, thread id, agent, or model…"
                      value={threadSearch()}
                      onInput={(event) => setThreadSearch(event.currentTarget.value)}
                    />
                  </div>
                </Show>
                <button
                  class="btn"
                  data-size="sm"
                  type="button"
                  onClick={() => load()}
                  disabled={busy()}
                >
                  <RefreshCw size={13} class={busy() ? "spinner-animate" : ""} />
                  Refresh
                </button>
              </div>
            </div>

            <MetricGrid
              items={[
                { label: "Total tokens", value: formatNumber(payload().summary.total_tokens) },
                { label: "Input tokens", value: formatNumber(payload().summary.input_tokens) },
                { label: "Output tokens", value: formatNumber(payload().summary.output_tokens) },
              ]}
            />
            <MetricGrid
              items={[
                { label: "LLM calls", value: formatNumber(payload().summary.event_count) },
                { label: "Missing usage", value: formatNumber(payload().summary.missing_usage_count) },
                { label: "Internal calls", value: formatNumber(payload().summary.internal_event_count) },
              ]}
            />

            <section class="panel">
              <div class="panel-header">
                <div class="row-wrap">
                  <div class="panel-title">Filters</div>
                  <Show when={filtersDirty()}>
                    <span class="badge" data-variant="warning">Unapplied changes</span>
                  </Show>
                </div>
                <div class="row-wrap">
                  <button class="btn" data-size="sm" type="button" disabled={busy()} onClick={clearFilters}>
                    Clear
                  </button>
                  <button
                    class="btn"
                    data-variant={filtersDirty() ? "primary" : "default"}
                    data-size="sm"
                    type="button"
                    disabled={busy() || !filtersDirty()}
                    onClick={() => load()}
                  >
                    Apply Filters
                  </button>
                </div>
              </div>
              <div class="panel-body usage-filter-grid">
                <label class="field">
                  <span>Start</span>
                  <input
                    class="input"
                    type="date"
                    value={startDate()}
                    onInput={(event) => {
                      setStartDate(event.currentTarget.value);
                      setOffset(0);
                    }}
                  />
                </label>
                <label class="field">
                  <span>End</span>
                  <input
                    class="input"
                    type="date"
                    value={endDate()}
                    onInput={(event) => {
                      setEndDate(event.currentTarget.value);
                      setOffset(0);
                    }}
                  />
                </label>
                <label class="field">
                  <span>Platform</span>
                  <SelectControl
                    value={platform()}
                    options={[
                      { value: "", label: "All platforms" },
                      ...payload().filters.platforms.map((item) => ({ value: item, label: item })),
                    ]}
                    onChange={(value) => {
                      setPlatform(value);
                      setUserId("");
                      setChannelId("");
                      setOffset(0);
                    }}
                    ariaLabel="Platform"
                  />
                </label>
                <label class="field">
                  <span>User</span>
                  <SelectControl
                    value={selectedUser()}
                    options={[
                      { value: optionKey(["", ""]), label: "All users" },
                      ...payload().filters.users.map((item) => ({
                        value: optionKey([item.platform, item.user_id]),
                        label: item.label,
                      })),
                    ]}
                    onChange={setSelectedUser}
                    ariaLabel="User"
                  />
                </label>
                <label class="field">
                  <span>Channel</span>
                  <SelectControl
                    value={selectedChannel()}
                    options={[
                      { value: optionKey(["", "", ""]), label: "All channels" },
                      ...payload().filters.channels.map((item) => ({
                        value: optionKey([item.platform, item.user_id, item.channel_id]),
                        label: item.label,
                      })),
                    ]}
                    onChange={setSelectedChannel}
                    ariaLabel="Channel"
                  />
                </label>
                <label class="field">
                  <span>Agent</span>
                  <SelectControl
                    value={agent()}
                    options={[
                      { value: "", label: "All agents" },
                      ...payload().filters.agents.map((item) => ({ value: item, label: item })),
                    ]}
                    onChange={resetOffsetOnChange(setAgent, setOffset)}
                    ariaLabel="Agent"
                  />
                </label>
                <label class="field">
                  <span>Provider</span>
                  <SelectControl
                    value={provider()}
                    options={[
                      { value: "", label: "All providers" },
                      ...payload().filters.providers.map((item) => ({ value: item, label: item })),
                    ]}
                    onChange={resetOffsetOnChange(setProvider, setOffset)}
                    ariaLabel="Provider"
                  />
                </label>
                <label class="field">
                  <span>Model</span>
                  <SelectControl
                    value={model()}
                    options={[
                      { value: "", label: "All models" },
                      ...payload().filters.models.map((item) => ({ value: item, label: item })),
                    ]}
                    onChange={resetOffsetOnChange(setModel, setOffset)}
                    ariaLabel="Model"
                  />
                </label>
                <label class="field">
                  <span>Call kind</span>
                  <SelectControl
                    value={callKind()}
                    options={[
                      { value: "", label: "All call kinds" },
                      ...(payload().filters.call_kinds || []).map((item) => ({ value: item, label: item })),
                    ]}
                    onChange={resetOffsetOnChange(setCallKind, setOffset)}
                    ariaLabel="Call kind"
                  />
                </label>
                <label class="field">
                  <span>Scope</span>
                  <SelectControl
                    value={internalFilter()}
                    options={[
                      { value: "", label: "All calls" },
                      { value: "false", label: "User-visible only" },
                      { value: "true", label: "Internal only" },
                    ]}
                    onChange={resetOffsetOnChange(setInternalFilter, setOffset)}
                    ariaLabel="Scope"
                  />
                </label>
              </div>
            </section>

            <Show when={activeTab() === "users"}>
              <UsageTable rows={payload().rows} displayTimezone={payload().display_timezone} />
            </Show>
            <Show when={activeTab() === "workspaces"}>
              <WorkspaceUsageTable
                list={payload().workspaces || []}
                displayTimezone={payload().display_timezone}
              />
            </Show>
            <Show when={activeTab() === "threads"}>
              <ThreadUsageTable
                list={filterThreads(payload().threads || [], threadSearch())}
                displayTimezone={payload().display_timezone}
              />
            </Show>

            <Show when={activeTab() === "users"}>
              <div class="usage-pagination">
                <span class="hint">
                  Showing {paginationStart(payload())}-{paginationEnd(payload())} of {payload().pagination.total}
                </span>
                <div class="row-wrap">
                  <button class="btn" data-size="sm" type="button" disabled={payload().pagination.offset === 0} onClick={previousPage}>
                    Previous
                  </button>
                  <button class="btn" data-size="sm" type="button" disabled={!payload().pagination.has_more} onClick={nextPage}>
                    Next
                  </button>
                </div>
              </div>
            </Show>
          </div>
        )}
      </DataGate>
    </SettingsLayout>
  );
}

function UsageTable(props: { rows: UsageRow[]; displayTimezone?: string }) {
  return (
    <section class="panel">
      <div class="panel-header">
        <div class="panel-title">Usage by User and Channel</div>
      </div>
      <DashboardTable
        columns={[
          { header: "User / Channel" },
          { header: "Calls" },
          { header: "Total" },
          { header: "Input" },
          { header: "Output" },
          { header: "Missing" },
          { header: "Last used" },
        ]}
        rows={props.rows}
        tableClass="usage-table"
        emptyMessage="No usage recorded."
        emptyFallback={<UsageEmpty icon={<BarChart3 size={24} />} message="No usage recorded." hint="Try widening the date range or clearing filters." />}
      >
        {(row) => (
          <tr>
            <td>
              <div>{row.identity_label}</div>
              <div class="mono hint">
                {row.platform}:{row.user_id}
                <Show when={row.channel_id}>:{row.channel_id}</Show>
              </div>
            </td>
            <td>{formatNumber(row.event_count)}</td>
            <td>{formatNumber(row.total_tokens)}</td>
            <td>{formatNumber(row.input_tokens)}</td>
            <td>{formatNumber(row.output_tokens)}</td>
            <td>{formatNumber(row.missing_usage_count)}</td>
            <td>{formatDateTime(row.last_used_at, props.displayTimezone)}</td>
          </tr>
        )}
      </DashboardTable>
    </section>
  );
}

function WorkspaceUsageTable(props: { list: WorkspaceUsageDetail[]; displayTimezone?: string }) {
  return (
    <section class="panel">
      <div class="panel-header">
        <div class="panel-title">Usage by Workspace / Project</div>
      </div>
      <DashboardTable
        columns={[
          { header: "Workspace" },
          { header: "Threads" },
          { header: "Calls" },
          { header: "Total Tokens" },
          { header: "Model Breakdown" },
          { header: "Last used" },
        ]}
        rows={props.list}
        tableClass="usage-table"
        emptyMessage="No workspace usage recorded."
        emptyFallback={<UsageEmpty icon={<Briefcase size={24} />} message="No workspace usage recorded." hint="Workspaces appear here once an LLM call is made from one." />}
      >
        {(row) => (
          <tr>
            <td>
              <div class="usage-entity-title">{row.label}</div>
              <div class="mono hint usage-entity-sub" title={row.key}>
                {row.key}
              </div>
            </td>
            <td>{formatNumber(row.thread_count)}</td>
            <td>{formatNumber(row.event_count)}</td>
            <td>
              <div class="usage-tokens-total">{formatNumber(row.total_tokens)}</div>
              <div class="hint usage-tokens-split">In: {formatNumber(row.input_tokens)} / Out: {formatNumber(row.output_tokens)}</div>
            </td>
            <td>
              <div class="usage-breakdown">
                <div class="usage-breakdown-bar">
                  <For each={row.models}>
                    {(item, index) => {
                      const color = CHART_COLORS[index() % CHART_COLORS.length];
                      return (
                        <div
                          class="usage-breakdown-segment"
                          style={`width: ${item.percentage}%; background-color: ${color};`}
                          title={`${item.model}: ${item.percentage}%`}
                        />
                      );
                    }}
                  </For>
                </div>
                <div class="usage-breakdown-list">
                  <For each={row.models.slice(0, 3)}>
                    {(item) => (
                      <div class="usage-breakdown-item">
                        <span class="usage-breakdown-model" title={item.model}>{item.model}</span>
                        <span class="usage-breakdown-pct">{item.percentage}%</span>
                      </div>
                    )}
                  </For>
                  <Show when={row.models.length > 3}>
                    <div class="usage-breakdown-more">+ {row.models.length - 3} more models</div>
                  </Show>
                </div>
              </div>
            </td>
            <td>{formatDateTime(row.last_used_at, props.displayTimezone)}</td>
          </tr>
        )}
      </DashboardTable>
    </section>
  );
}

function ThreadUsageTable(props: { list: ThreadUsageDetail[]; displayTimezone?: string }) {
  return (
    <section class="panel">
      <div class="panel-header">
        <div class="panel-title">Usage by Conversation / Thread</div>
      </div>
      <DashboardTable
        columns={[
          { header: "Conversation Thread" },
          { header: "Agent" },
          { header: "Calls" },
          { header: "Total Tokens" },
          { header: "Model Breakdown" },
          { header: "Last used" },
        ]}
        rows={props.list}
        tableClass="usage-table"
        emptyMessage="No conversation usage recorded."
        emptyFallback={<UsageEmpty icon={<MessageCircle size={24} />} message="No conversation usage recorded." hint="Conversations show up here once a thread has any LLM usage." />}
      >
        {(row) => (
          <tr>
            <td>
              <div class="usage-thread-title" title={row.title}>
                {row.title}
              </div>
              <div class="mono hint usage-thread-id">{row.thread_id}</div>
            </td>
            <td><span class="badge usage-agent-badge">{row.agent_name}</span></td>
            <td>{formatNumber(row.event_count)}</td>
            <td>
              <div class="usage-tokens-total">{formatNumber(row.total_tokens)}</div>
              <div class="hint usage-tokens-split">In: {formatNumber(row.input_tokens)} / Out: {formatNumber(row.output_tokens)}</div>
            </td>
            <td>
              <div class="usage-breakdown">
                <div class="usage-breakdown-bar">
                  <For each={row.models}>
                    {(item, index) => {
                      const color = CHART_COLORS[index() % CHART_COLORS.length];
                      return (
                        <div
                          class="usage-breakdown-segment"
                          style={`width: ${item.percentage}%; background-color: ${color};`}
                          title={`${item.model}: ${item.percentage}%`}
                        />
                      );
                    }}
                  </For>
                </div>
                <div class="usage-breakdown-list">
                  <For each={row.models.slice(0, 3)}>
                    {(item) => (
                      <div class="usage-breakdown-item">
                        <span class="usage-breakdown-model" title={item.model}>{item.model}</span>
                        <span class="usage-breakdown-pct">{item.percentage}%</span>
                      </div>
                    )}
                  </For>
                  <Show when={row.models.length > 3}>
                    <div class="usage-breakdown-more">+ {row.models.length - 3} more models</div>
                  </Show>
                </div>
              </div>
            </td>
            <td>{formatDateTime(row.last_used_at, props.displayTimezone)}</td>
          </tr>
        )}
      </DashboardTable>
    </section>
  );
}
