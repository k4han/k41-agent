import { SelectControl } from "@/components/SelectControl";
import { Download } from "lucide-solid";
import { createSignal, createUniqueId, onCleanup, Show } from "solid-js";

import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";
import { useToast } from "@/components/Toast";
import { createChatExport, downloadChatExport, type ChatExportFormat, type ChatExportTarget } from "@/lib/chatExport";
import { fetchCompleteThread } from "@/lib/threadHistory";

export function ExportChatDialog(props: { open: boolean; target: ChatExportTarget | null; onClose: () => void }) {
  const [format, setFormat] = createSignal<ChatExportFormat>("markdown");
  const [includeTools, setIncludeTools] = createSignal(false);
  const [exporting, setExporting] = createSignal(false);
  const [error, setError] = createSignal("");
  const formatId = createUniqueId();
  const { showToast } = useToast();
  let controller: AbortController | undefined;
  onCleanup(() => controller?.abort());

  const close = () => {
    controller?.abort();
    controller = undefined;
    setExporting(false);
    setError("");
    props.onClose();
  };

  const download = async () => {
    const target = props.target;
    if (!target || exporting()) return;
    const request = new AbortController();
    controller = request;
    setExporting(true);
    setError("");
    try {
      const payload = await fetchCompleteThread(target.thread_id, target.checkpoint_id, request.signal);
      if (request.signal.aborted) return;
      downloadChatExport(createChatExport({ ...payload, title: target.title || payload.title }, format(), includeTools()));
      showToast("Conversation exported.", "success");
      close();
    } catch (err) {
      if (!request.signal.aborted) setError(err instanceof Error ? err.message : "Export failed. Please try again.");
    } finally {
      if (controller === request) {
        controller = undefined;
        setExporting(false);
      }
    }
  };

  return (
    <Dialog
      open={props.open}
      title="Export conversation"
      subtitle="Download saved messages from the selected conversation branch."
      icon={<Download size={17} />}
      size="sm"
      onClose={close}
      footer={
        <div class="row-wrap" style={{ "justify-content": "flex-end", gap: "10px", width: "100%" }}>
          <Button type="button" onClick={close}>Cancel</Button>
          <Button variant="primary" onClick={() => void download()} loading={exporting()}
            loadingText="Exporting..." icon={<Download size={14} />}>
            Download
          </Button>
        </div>
      }
    >
      <div class="form-field-group-body">
        <p class="muted" style={{ margin: "0", "overflow-wrap": "anywhere" }}>{props.target?.title || props.target?.thread_id}</p>
        <div class="form-field">
          <label class="form-field-label" for={formatId}>File format</label>
          <SelectControl id={formatId} ariaLabel="File format" value={format()} disabled={exporting()}
            onChange={(value) => setFormat(value as ChatExportFormat)}
            options={[
              { value: "markdown", label: "Markdown (.md)" },
              { value: "text", label: "Plain text (.txt)" },
              { value: "json", label: "JSON (.json)" },
            ]} />
        </div>
        <Show when={format() !== "json"}>
          <label class="row-wrap">
            <input type="checkbox" checked={includeTools()} disabled={exporting()}
              onChange={(event) => setIncludeTools(event.currentTarget.checked)} />
            Include tool activity
          </label>
        </Show>
        <p class="hint" style={{ margin: "0" }}>
          {format() === "json"
            ? "JSON includes all saved messages, tool activity, and available attachment data."
            : "Includes attachment names and available text content. Use JSON for embedded attachment data."}
          {" "}Responses in progress are included once saved.
        </p>
        <Show when={error()}><div class="thread-banner thread-banner-error" role="alert">{error()}</div></Show>
      </div>
    </Dialog>
  );
}
