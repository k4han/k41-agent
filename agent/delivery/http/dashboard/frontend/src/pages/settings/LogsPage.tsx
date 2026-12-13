import { SelectControl } from "@/components/SelectControl";
import { ArrowDownToLine, FileText, RefreshCw } from "lucide-solid";
import { For, Show } from "solid-js";

import { Button } from "@/components/Button";
import { InfoTooltip } from "@/components/InfoTooltip";
import { useLogViewer } from "@/lib/useLogViewer";
import { SettingsLayout } from "./SettingsLayout";

export function LogsPage() {
  let viewport: HTMLDivElement | undefined;
  const logs = useLogViewer(() => viewport);

  return (
    <SettingsLayout
      title="Logs"
      description="View recent output or scroll up to load older logs, including rotated files."
      contentWidth="wide"
    >
      <div class="stack settings-page-stack logs-page">
        <section class="panel settings-section-card">
          <div class="panel-header split logs-toolbar">
            <div class="row-wrap" style={{ "align-items": "center", gap: "8px" }}>
              <label class="row-wrap" for="log-source">
                <FileText size={16} /> Log source
                <SelectControl id="log-source" class="log-source-control" ariaLabel="Log source" value={logs.source()}
                  onChange={logs.selectSource} options={logs.sources().map((source) => ({ value: source.id, label: source.label }))} />
              </label>
              <InfoTooltip
                text="Updates every 2 seconds. Files rotate at 10 MiB, with up to 5 backups per source."
                label="About log retention"
              />
            </div>
            <Button variant="secondary" size="sm" type="button" onClick={logs.latest}>
              <ArrowDownToLine size={14} /> Latest logs
            </Button>
          </div>
          <Show when={logs.error()}>
            <div class="panel-body logs-error" role="alert">
              <span>{logs.error()}</span>
              <Button variant="secondary" size="sm" type="button" disabled={logs.loading()} onClick={logs.retry}>
                <RefreshCw size={14} /> Retry
              </Button>
            </div>
          </Show>
          <div class="logs-status hint" role="status" aria-live="polite">
            {logs.loading() ? "Loading logs…" : !logs.loaded() ? "" : logs.hasOlder() ? "Scroll up for older logs" : "Start of retained logs"}
            <Show when={logs.hasOlder()}>
              <Button variant="secondary" size="sm" type="button" disabled={logs.loading() || !!logs.error()} onClick={logs.older}>Load older logs</Button>
            </Show>
            <Show when={logs.newLogs()}>
              <Button variant="secondary" size="sm" type="button" onClick={logs.latest}>New logs available · Jump to latest</Button>
            </Show>
          </div>
          <div class="logs-viewport" ref={viewport} onScroll={logs.onScroll} tabIndex={0} aria-label="Log output">
            <Show when={logs.chunks().length} fallback={
              <div class="logs-empty hint">{logs.error() ? "Log output is unavailable." : logs.loaded() ? "No log output yet. Waiting for new logs…" : "Loading logs…"}</div>
            }>
              <pre class="logs-output"><For each={logs.chunks()}>{chunk => <span data-log-chunk={chunk.id}>{chunk.page.text}</span>}</For></pre>
            </Show>
          </div>
        </section>
      </div>
    </SettingsLayout>
  );
}
