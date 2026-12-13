import { createMemo, createSignal, onCleanup, onMount } from "solid-js";

import { apiFetch } from "@/lib/api";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import { useRefreshable } from "@/lib/useRefreshable";

const BASE = "/dashboard-api/workspace/terminals";

export type TerminalSession = {
  id: string;
  source: "user" | "agent";
  mode: "pty" | "pipe";
  title: string;
  status: "running" | "completed" | "cancelled" | "timeout" | "error";
  exit_code: number | null;
  writable: boolean;
  cwd: string;
};

type TerminalList = { supported: boolean; sessions: TerminalSession[] };

const path = (query: string, suffix = "") => `${BASE}${suffix}?${query}`;
const sessionPath = (id: string, action: string) => `/${encodeURIComponent(id)}/${action}`;

export const terminalApi = {
  list: (query: string, signal: AbortSignal) => apiFetch<TerminalList>(path(query), { signal }),
  start: (query: string, signal: AbortSignal) =>
    apiFetch<TerminalSession>(path(query), { method: "POST", json: {}, signal }),
  stop: (query: string, id: string, signal: AbortSignal) =>
    apiFetch<TerminalSession>(path(query, sessionPath(id, "stop")), { method: "POST", json: {}, signal }),
  ticket: (query: string, id: string, signal: AbortSignal) =>
    apiFetch<{ ticket: string }>(path(query, sessionPath(id, "ticket")), { method: "POST", json: {}, signal }),
};

export function terminalViewerUrl(): string {
  const scheme = window.location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${window.location.host}${BASE}/viewer`;
}

export function useWorkspaceTerminals(query: () => string, visible: () => boolean) {
  const [listed, setListed] = createSignal<{ query: string; result: TerminalList }>();
  const [dismissed, setDismissed] = createSignal<ReadonlySet<string>>(new Set());
  const [error, setError] = createSignal("");
  const scopedResult = () => {
    const entry = listed();
    return entry?.query === query() ? entry.result : undefined;
  };
  const data = createMemo(() => {
    const result = scopedResult();
    const hidden = dismissed();
    return result && hidden.size ? { ...result, sessions: result.sessions.filter((session) => !hidden.has(session.id)) } : result;
  });
  const { refresh, invalidate, bumpRevision } = useRefreshable({
    scope: () => visible() ? query() || undefined : undefined,
    fetcher: terminalApi.list,
    onResult: (result, scope) => { setListed({ query: scope, result }); setError(""); },
    onError: (error) => setError(error instanceof Error ? error.message : "Could not load terminals."),
    onScopeChange: () => setError(""),
  });

  onMount(() => {
    window.addEventListener(CUSTOM_DOM_EVENTS.TERMINAL_SESSIONS_CHANGED, invalidate);
    window.addEventListener(CUSTOM_DOM_EVENTS.SESSIONS_RECONNECTED, invalidate);
    onCleanup(() => {
      window.removeEventListener(CUSTOM_DOM_EVENTS.TERMINAL_SESSIONS_CHANGED, invalidate);
      window.removeEventListener(CUSTOM_DOM_EVENTS.SESSIONS_RECONNECTED, invalidate);
    });
  });

  const update = (scope: string, session: TerminalSession) => {
    if (scope !== query()) return;
    bumpRevision();
    const entries = scopedResult()?.sessions ?? [];
    setListed({
      query: scope,
      result: {
        supported: true,
        sessions: entries.some((entry) => entry.id === session.id)
          ? entries.map((entry) => entry.id === session.id ? session : entry)
          : [session, ...entries],
      },
    });
  };

  const dismiss = (id: string) => setDismissed((ids) => new Set(ids).add(id));

  return { data, error, refresh: () => refresh(true), update, dismiss };
}
