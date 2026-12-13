import { createSignal } from "solid-js";
import { render } from "solid-js/web";
import { Route, Router } from "@solidjs/router";
import { Check } from "lucide-solid";

import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { CopyButton } from "@/components/CopyButton";
import { Dialog } from "@/components/Dialog";
import { FormInput } from "@/components/FormInput";
import { FormMultiSelect } from "@/components/FormSelect";
import { SelectControl } from "@/components/SelectControl";
import { StatusBadge } from "@/components/StatusBadge";
import { ToastProvider } from "@/components/Toast";
import { McpInstallDialog } from "@/pages/settings/connections/McpInstallDialog";
import "@/styles.css";
import type { McpInstallTarget, McpSearchResult } from "@/types";

function installTarget(id: string, command: string, key: string): McpInstallTarget {
  return {
    id, label: id, transport: "stdio", registry_type: "npm", runtime_hint: "node",
    command, args: [], url: "", env_template: {}, headers_template: {},
    required_inputs: [{ key, label: key, description: "", required: true, secret: true, default: "", placeholder: key, source: "env" }],
  };
}

const server: McpSearchResult = {
  registry_name: "example/first", title: "First server", description: "First description", version: "1",
  is_latest: true, verified: true, repository_url: "", website_url: "", required_inputs: [], auth_summary: "Token",
  install_targets: [installTarget("first", "first-command", "TOKEN_A"), installTarget("second", "second-command", "TOKEN_B")],
};
const options = [{ value: "a", label: "Alpha" }, { value: "b", label: "Beta" }, { value: "c", label: "Disabled", disabled: true }];

function Controls() {
  const [values, setValues] = createSignal<string[]>([]);
  const [limit, setLimit] = createSignal(1);
  const [open, setOpen] = createSignal(false);
  const [confirmOpen, setConfirmOpen] = createSignal(false);
  const [parentOpen, setParentOpen] = createSignal(false);
  const [typedOpen, setTypedOpen] = createSignal(false);
  const [confirmed, setConfirmed] = createSignal(0);
  const [loading, setLoading] = createSignal(false);
  const [linkDisabled, setLinkDisabled] = createSignal(false);
  const [linkClicks, setLinkClicks] = createSignal(0);
  const [input, setInput] = createSignal("");
  const [selectedServer, setSelectedServer] = createSignal(server);
  const submissions: unknown[] = [];
  Object.assign(window, {
    solidControls: {
      values, setValues, setLimit, submissions,
      setLoading, setLinkDisabled, linkClicks, setConfirmOpen, confirmed,
      openMcp: () => setOpen(true),
      replaceServer: () => setSelectedServer({
        ...server, registry_name: "example/replacement", title: "Replacement server", description: "Replacement description",
        install_targets: [installTarget("replacement", "replacement-command", "TOKEN_C")],
      }),
    },
  });
  return (
    <ToastProvider>
      <Button aria-label="Apply" variant={loading() ? "secondary" : "warning"} size={loading() ? "lg" : "sm"}
        iconSize={loading() ? 24 : 18} icon={<Check size={12} />} loading={loading()} loadingText="Applying" style="margin-left: 3px">
        Apply
      </Button>
      <Button variant="secondary" size="sm" iconSize={18} loading={loading()} fullWidthOnMobile>Save</Button>
      <Button id="styled-link" href="/__solid-controls?from=button" variant="primary" size="sm"
        loading={loading()} loadingText="Opening" disabled={linkDisabled()}
        onClick={() => setLinkClicks((count) => count + 1)}>
        Open
      </Button>
      <Button id="download-link" href="/example.txt" download="example.txt" target="_blank" rel="noopener noreferrer">
        Download
      </Button>
      <StatusBadge class="test-status" status={loading() ? "running" : "completed"}
        leading={<span class="live-dot" aria-hidden="true" />} />
      <FormInput id="test-validation" value={input()} onChange={setInput} size="sm" iconSize={16}
        required showValidationStatus validateOnChange />
      <CopyButton value="Example" ariaLabel="Copy example" variant="ghost" size="sm" iconSize={18} resetDelayMs={1000} />
      <SelectControl value="a" onChange={() => {}} options={options} size="lg" iconSize={18} ariaLabel="Test choice" />
      <FormMultiSelect values={values()} onChange={setValues} options={options} maxSelections={limit()} size="sm" iconSize={16} ariaLabel="Test choices" />
      <ConfirmDialog open={confirmOpen()} title="Remove item" message="Remove the selected item?" variant="danger"
        size="sm" iconSize={21} loading={loading()} onClose={() => setConfirmOpen(false)} onConfirm={() => setLoading(true)} />
      <Button id="open-parent" onClick={() => setParentOpen(true)}>Open parent</Button>
      <Dialog open={parentOpen()} title="Parent" ariaLabel="Parent" onClose={() => setParentOpen(false)}>
        <Button id="open-typed" onClick={() => setTypedOpen(true)}>Open typed confirmation</Button>
        <ConfirmDialog open={typedOpen()} title="Typed confirmation" requireTypedText="research"
          onClose={() => setTypedOpen(false)} onConfirm={() => { setConfirmed(confirmed() + 1); setTypedOpen(false); }} />
      </Dialog>
      <McpInstallDialog
        open={open()} server={selectedServer()} agentNames={["default"]} onClose={() => setOpen(false)}
        onSubmit={(payload) => { submissions.push(payload); }}
      />
    </ToastProvider>
  );
}

render(() => (
  <Router><Route path="/*path" component={Controls} /></Router>
), document.getElementById("root")!);
