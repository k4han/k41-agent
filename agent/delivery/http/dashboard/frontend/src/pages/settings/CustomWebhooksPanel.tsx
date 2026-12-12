import { createMemo, createSignal, createUniqueId, For, onMount, Show } from "solid-js";
import { KeyRound, Plus, RefreshCw, Trash2, Webhook } from "lucide-solid";

import { ConfirmDialog } from "@/components/ConfirmDialog";
import { CopyButton } from "@/components/CopyButton";
import { DashboardTable } from "@/components/DashboardTable";
import { Dialog } from "@/components/Dialog";
import { DataGate } from "@/components/State";
import { useToast } from "@/components/Toast";
import { apiFetch, deleteJson, postJson, putJson } from "@/lib/api";

const API_PATH = "/dashboard-api/channels/webhooks";
const PLATFORMS = { telegram: "Telegram", discord: "Discord", zalo: "Zalo" };

type WebhookSettings = {
  name: string;
  platform: keyof typeof PLATFORMS;
  channel_id: string;
  enabled: boolean;
};

type CustomWebhook = WebhookSettings & { id: string; path: string };
type WebhookDestination = Pick<WebhookSettings, "platform" | "channel_id"> & { name: string };
type WebhookCredentials = CustomWebhook & { secret: string };
type WebhookConfirmation = { action: "rotate" | "delete"; webhook: CustomWebhook };

function settingsFor(webhook: CustomWebhook): WebhookSettings {
  return {
    name: webhook.name,
    platform: webhook.platform,
    channel_id: webhook.channel_id,
    enabled: webhook.enabled,
  };
}

function webhookUrl(webhook: CustomWebhook): string {
  return new URL(webhook.path, window.location.origin).href;
}

function destinationKey(destination: WebhookDestination | WebhookSettings): string {
  return destination.channel_id ? destination.platform + ":" + destination.channel_id : "";
}

function destinationLabel(destination: WebhookDestination): string {
  return PLATFORMS[destination.platform] + " · " + (destination.name || destination.channel_id);
}

function curlExample(webhook: CustomWebhook): string {
  return [
    "curl -X POST " + webhookUrl(webhook),
    '  -H "X-Webhook-Secret: YOUR_WEBHOOK_SECRET"',
    '  -H "Content-Type: text/plain; charset=utf-8"',
    '  --data-binary "Build **42** completed."',
  ].join(" ");
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Webhook request failed.";
}

export function CustomWebhooksPanel() {
  const [webhooks, setWebhooks] = createSignal<CustomWebhook[]>();
  const [loadError, setLoadError] = createSignal("");
  const [form, setForm] = createSignal<WebhookSettings>();
  const [editing, setEditing] = createSignal<CustomWebhook>();
  const [destinations, setDestinations] = createSignal<WebhookDestination[]>([]);
  const [loadingDestinations, setLoadingDestinations] = createSignal(false);
  const [destinationError, setDestinationError] = createSignal("");
  const [formError, setFormError] = createSignal("");
  const [setup, setSetup] = createSignal<{ webhook: CustomWebhook; secret?: string }>();
  const [confirmation, setConfirmation] = createSignal<WebhookConfirmation>();
  const [busy, setBusy] = createSignal(false);
  const formId = createUniqueId();
  const { showToast } = useToast();

  const options = createMemo(() => {
    const saved = editing();
    const available = destinations();
    if (!saved || available.some((destination) => destinationKey(destination) === destinationKey(saved))) {
      return available;
    }
    return [{ platform: saved.platform, channel_id: saved.channel_id, name: saved.channel_id + " (saved)" }, ...available];
  });
  const canSave = () => {
    const draft = form();
    return Boolean(draft && !busy() && !loadingDestinations() &&
      options().some((destination) => destinationKey(destination) === destinationKey(draft)));
  };

  const load = async () => {
    setLoadError("");
    try {
      const result = await apiFetch<{ webhooks: CustomWebhook[] }>(API_PATH);
      setWebhooks(result.webhooks);
    } catch (error) {
      setLoadError(errorMessage(error));
    }
  };
  onMount(() => void load());

  const loadDestinations = async () => {
    if (loadingDestinations()) return;
    setDestinationError("");
    setLoadingDestinations(true);
    try {
      const result = await apiFetch<{ destinations: WebhookDestination[] }>(API_PATH + "/destinations");
      setDestinations(result.destinations);
    } catch (error) {
      setDestinations([]);
      setDestinationError(errorMessage(error));
    } finally {
      const draft = form();
      if (draft?.channel_id && !options().some((destination) => destinationKey(destination) === destinationKey(draft))) {
        patchForm({ channel_id: "" });
      }
      setLoadingDestinations(false);
    }
  };

  const openForm = (webhook?: CustomWebhook) => {
    setEditing(webhook);
    setFormError("");
    setForm(webhook ? settingsFor(webhook) : { name: "", platform: "telegram", channel_id: "", enabled: true });
    void loadDestinations();
  };

  const patchForm = (patch: Partial<WebhookSettings>) => {
    setForm((current) => current && { ...current, ...patch });
  };

  const updateRow = (webhook: CustomWebhook) => {
    setWebhooks((current) => current?.map((row) => row.id === webhook.id ? webhook : row));
  };

  const save = async (event: SubmitEvent) => {
    event.preventDefault();
    const body = form();
    const id = editing()?.id;
    if (!body || !canSave()) return;

    setBusy(true);
    setFormError("");
    try {
      if (id) {
        updateRow(await putJson<CustomWebhook>(API_PATH + "/" + id, body));
        showToast("Webhook updated.");
      } else {
        const { secret, ...webhook } = await postJson<WebhookCredentials>(API_PATH, body);
        setWebhooks((current) => [webhook, ...(current ?? [])]);
        setSetup({ webhook, secret });
      }
      setForm(undefined);
    } catch (error) {
      setFormError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  };

  const toggle = async (webhook: CustomWebhook) => {
    if (busy()) return;
    setBusy(true);
    try {
      const updated = await putJson<CustomWebhook>(API_PATH + "/" + webhook.id, {
        ...settingsFor(webhook),
        enabled: !webhook.enabled,
      });
      updateRow(updated);
      showToast(updated.enabled ? "Webhook enabled." : "Webhook disabled.");
    } catch (error) {
      showToast(errorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  };

  const confirm = async () => {
    const target = confirmation();
    if (!target || busy()) return;
    setBusy(true);
    const path = API_PATH + "/" + target.webhook.id;
    try {
      if (target.action === "rotate") {
        const { secret, ...webhook } = await postJson<WebhookCredentials>(path + "/rotate-secret");
        updateRow(webhook);
        setSetup({ webhook, secret });
      } else {
        await deleteJson(path);
        setWebhooks((current) => current?.filter((webhook) => webhook.id !== target.webhook.id));
        showToast("Webhook deleted.");
      }
      setConfirmation(undefined);
    } catch (error) {
      showToast(errorMessage(error), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <DataGate data={webhooks()} error={loadError()} onRetry={load}>
      {(rows) => (
        <section class="panel">
          <div class="panel-header row-wrap">
            <p class="hint">Send a POST request to deliver a notification to a connected chat or channel.</p>
            <button type="button" class="btn" data-variant="primary" disabled={busy()} onClick={() => openForm()}>
              <Plus size={14} /> New webhook
            </button>
          </div>
          <DashboardTable
            columns={[{ header: "Name" }, { header: "Destination" }, { header: "Status" }, { header: "Actions" }]}
            rows={rows()}
            emptyMessage="No webhooks yet."
          >
            {(webhook) => (
              <tr>
                <td>{webhook.name}</td>
                <td>
                  <div>{PLATFORMS[webhook.platform]}</div>
                  <code>{webhook.channel_id}</code>
                </td>
                <td>
                  <button
                    type="button"
                    class="toggle-control"
                    data-state={webhook.enabled ? "checked" : "unchecked"}
                    role="switch"
                    aria-label={"Enable " + webhook.name}
                    aria-checked={webhook.enabled}
                    disabled={busy()}
                    onClick={() => void toggle(webhook)}
                  >
                    <span class="toggle-track" aria-hidden="true"><span class="toggle-thumb" /></span>
                    <span class="toggle-text">{webhook.enabled ? "Enabled" : "Disabled"}</span>
                  </button>
                </td>
                <td>
                  <div class="row-wrap">
                    <CopyButton size="sm" value={() => webhookUrl(webhook)} ariaLabel="Copy URL" showIcon>
                      Copy URL
                    </CopyButton>
                    <button type="button" class="btn" data-size="sm" onClick={() => setSetup({ webhook })}>Example</button>
                    <button type="button" class="btn" data-size="sm" disabled={busy()} onClick={() => openForm(webhook)}>Edit</button>
                    <button
                      type="button"
                      class="btn"
                      data-size="sm"
                      disabled={busy()}
                      onClick={() => setConfirmation({ action: "rotate", webhook })}
                    >
                      <KeyRound size={13} /> Rotate secret
                    </button>
                    <button
                      type="button"
                      class="btn"
                      data-variant="danger"
                      data-size="sm"
                      disabled={busy()}
                      onClick={() => setConfirmation({ action: "delete", webhook })}
                    >
                      <Trash2 size={13} /> Delete
                    </button>
                  </div>
                </td>
              </tr>
            )}
          </DashboardTable>

          <Dialog
            open={Boolean(form())}
            title={editing() ? "Edit webhook" : "New webhook"}
            icon={<Webhook size={16} />}
            onClose={() => { if (!busy()) setForm(undefined); }}
            footer={
              <button type="submit" form={formId} class="btn" data-variant="primary" disabled={!canSave()}>
                {busy() ? "Saving…" : "Save webhook"}
              </button>
            }
          >
            <Show when={form()}>
              {(draft) => (
                <form id={formId} class="stack" onSubmit={save}>
                  <label class="field">
                    Name
                    <input class="input" required maxLength={100} value={draft().name} onInput={(event) => patchForm({ name: event.currentTarget.value })} />
                  </label>
                  <div class="field">
                    <label for={formId + "-destination"}>Destination</label>
                    <select
                      id={formId + "-destination"}
                      class="input"
                      required
                      disabled={loadingDestinations() || !options().length}
                      onChange={(event) => {
                        const selected = options().find((item) => destinationKey(item) === event.currentTarget.value);
                        if (selected) {
                          patchForm({ platform: selected.platform, channel_id: selected.channel_id });
                        } else {
                          patchForm({ channel_id: "" });
                        }
                      }}
                    >
                      <option value="" selected={!draft().channel_id}>
                        {loadingDestinations() ? "Loading destinations…" : "Select a connected chat or channel"}
                      </option>
                      <For each={options()}>
                        {(destination) => (
                          <option value={destinationKey(destination)} selected={destinationKey(destination) === destinationKey(draft())}>
                            {destinationLabel(destination)}
                          </option>
                        )}
                      </For>
                    </select>
                    <div class="row-wrap">
                      <button type="button" class="btn" data-size="sm" disabled={busy() || loadingDestinations()} onClick={() => void loadDestinations()}>
                        <RefreshCw size={13} /> Refresh destinations
                      </button>
                      <Show when={destinationError()}><span role="alert">{destinationError()}</span></Show>
                      <Show when={!loadingDestinations() && !destinationError() && !destinations().length}>
                        <span class="hint">Start the bot in Channels. On Telegram or Zalo, send the bot a message from a paired account, then refresh.</span>
                      </Show>
                    </div>
                  </div>
                  <Show when={formError()}><p role="alert">{formError()}</p></Show>
                </form>
              )}
            </Show>
          </Dialog>

          <Dialog
            open={Boolean(setup())}
            title={setup()?.secret ? "Webhook credentials" : "Webhook request"}
            icon={<Webhook size={16} />}
            onClose={() => setSetup(undefined)}
          >
            <Show when={setup()}>
              {(item) => (
                <div class="stack">
                  <div class="field">
                    <span>Webhook URL</span>
                    <div class="channel-webhook-helper-value">
                      <code>{webhookUrl(item().webhook)}</code>
                      <CopyButton size="sm" value={() => webhookUrl(item().webhook)} ariaLabel="Copy URL" showIcon>Copy URL</CopyButton>
                    </div>
                  </div>
                  <Show when={item().secret}>
                    {(secret) => (
                      <div class="field">
                        <span>Secret</span>
                        <div class="channel-webhook-helper-value">
                          <code>{secret()}</code>
                          <CopyButton size="sm" value={secret} ariaLabel="Copy secret" showIcon>Copy secret</CopyButton>
                        </div>
                        <span class="hint">Copy the secret now. This is the only time it is shown.</span>
                      </div>
                    )}
                  </Show>
                  <div class="field">
                    <span>Example POST request</span>
                    <pre class="webhook-request-example">{curlExample(item().webhook)}</pre>
                    <div class="row-wrap">
                      <CopyButton size="sm" value={() => curlExample(item().webhook)} ariaLabel="Copy example" showIcon>Copy example</CopyButton>
                      <span class="hint">Replace YOUR_WEBHOOK_SECRET with your secret.</span>
                    </div>
                  </div>
                </div>
              )}
            </Show>
          </Dialog>

          <ConfirmDialog
            open={Boolean(confirmation())}
            title={confirmation()?.action === "rotate" ? "Rotate webhook secret" : "Delete webhook"}
            message={
              confirmation()?.action === "rotate"
                ? "Requests must use the new secret after rotation. The webhook URL stays the same."
                : "Deleting " + (confirmation()?.webhook.name ?? "this webhook") + " disables its URL permanently."
            }
            confirmLabel={confirmation()?.action === "rotate" ? "Rotate secret" : "Delete webhook"}
            variant={confirmation()?.action === "rotate" ? "warning" : "danger"}
            loading={busy()}
            onClose={() => { if (!busy()) setConfirmation(undefined); }}
            onConfirm={() => void confirm()}
          />
        </section>
      )}
    </DataGate>
  );
}
