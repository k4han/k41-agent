import { createEffect, createSignal, onCleanup, Show } from "solid-js";

import { apiFetch, postJson, putJson } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { InfoTooltip } from "@/components/InfoTooltip";
import type { CopilotSession } from "@/types";

type CopilotSignInState = CopilotSession & {
  status: string;
  message: string;
  verification_url?: string;
  user_code?: string;
};

const emptySession: CopilotSession = { connected: false, enterprise_url: "", api_endpoint: "", login: "" };

export function CopilotConnectionPanel(props: {
  name: string;
  session?: CopilotSession;
  defaultModel: string;
  onReload: () => Promise<unknown>;
}) {
  const { showToast } = useToast();
  const [session, setSession] = createSignal<CopilotSession>(emptySession);
  const [busy, setBusy] = createSignal(false);
  const [message, setMessage] = createSignal("");
  const [enterpriseUrl, setEnterpriseUrl] = createSignal("");
  const [attemptId, setAttemptId] = createSignal("");
  const [verificationUrl, setVerificationUrl] = createSignal("");
  const [userCode, setUserCode] = createSignal("");
  let timer: ReturnType<typeof setTimeout> | undefined;
  let disposed = false;
  const endpoint = () => `/dashboard-api/providers/${encodeURIComponent(props.name)}/github-copilot`;

  createEffect(() => { if (props.session) setSession(props.session); });
  onCleanup(() => { disposed = true; clearTimeout(timer); });

  const discoverModels = async () => {
    const result = await postJson<{ ok: boolean; message: string; models: string[] }>(
      "/dashboard-api/providers/verify", { name: props.name, type: "openai_compatible" },
    );
    if (!result.ok) throw new Error(result.message);
    const prefix = `llm.providers.${props.name}`;
    const values: Record<string, unknown> = { [`${prefix}.models`]: result.models };
    if (!result.models.includes(props.defaultModel)) values[`${prefix}.default_model`] = result.models[0] || "";
    await putJson("/settings", { values });
    await props.onReload();
  };

  const clearSignIn = () => {
    clearTimeout(timer);
    setAttemptId("");
    setVerificationUrl("");
    setUserCode("");
  };

  const finishSignIn = async (id: string, state: CopilotSignInState) => {
    if (disposed || id !== attemptId()) return;
    clearSignIn();
    setMessage(state.message);
    setSession(state);
    try {
      if (state.status === "completed") {
        await props.onReload();
        await discoverModels();
      } else {
        showToast(state.message, "error");
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Could not discover Muse models.", "error");
    } finally { if (!disposed) setBusy(false); }
  };

  const pollSignIn = async (id: string) => {
    if (disposed || id !== attemptId()) return;
    try {
      const state = await apiFetch<CopilotSignInState>(`${endpoint()}/sign-in/${encodeURIComponent(id)}`);
      if (disposed || id !== attemptId()) return;
      setMessage(state.message);
      if (state.status === "pending") {
        timer = setTimeout(() => void pollSignIn(id), 2000);
        return;
      }
      await finishSignIn(id, state);
    } catch (err) {
      if (disposed) return;
      clearSignIn();
      setBusy(false);
      showToast(err instanceof Error ? err.message : "Muse connection failed.", "error");
    }
  };

  const signIn = async () => {
    if (busy()) return;
    setBusy(true);
    setMessage("Waiting for Muse authorization...");
    try {
      const result = await postJson<{ attempt_id: string; verification_url: string; user_code: string }>(
        `${endpoint()}/sign-in`, { enterprise_url: enterpriseUrl().trim() },
      );
      const url = new URL(result.verification_url);
      const hostOk = url.protocol === "https:" && (url.hostname === "github.com" || url.hostname.endsWith(".ghe.com"));
      if (!hostOk) throw new Error("Invalid Muse authorization URL.");
      setAttemptId(result.attempt_id);
      setVerificationUrl(url.href);
      setUserCode(result.user_code);
      window.open(url.href, "_blank", "noopener,noreferrer");
      timer = setTimeout(() => void pollSignIn(result.attempt_id), 1500);
    } catch (err) {
      setBusy(false);
      clearSignIn();
      setMessage(err instanceof Error ? err.message : "Muse sign-in failed.");
      showToast(message(), "error");
    }
  };

  const cancelSignIn = async () => {
    const id = attemptId();
    if (!id) return;
    clearTimeout(timer);
    try {
      const state = await postJson<CopilotSignInState>(`${endpoint()}/sign-in/${encodeURIComponent(id)}/cancel`, {});
      clearSignIn();
      setMessage(state.message);
    } catch (err) {
      clearSignIn();
      if (!disposed) showToast(err instanceof Error ? err.message : "Could not cancel Muse sign-in.", "error");
    } finally { if (!disposed) setBusy(false); }
  };

  const signOut = async () => {
    setBusy(true);
    try {
      const result = await postJson<{ message: string }>(`${endpoint()}/sign-out`, {});
      setSession(emptySession);
      setMessage(result.message);
      showToast(result.message, "success");
      await props.onReload();
    } catch (err) { showToast(err instanceof Error ? err.message : "Muse sign-out failed.", "error"); }
    finally { if (!disposed) setBusy(false); }
  };

  const refreshModels = async () => {
    setBusy(true);
    try { await discoverModels(); showToast("Muse models refreshed."); }
    catch (err) { showToast(err instanceof Error ? err.message : "Could not load Muse models.", "error"); }
    finally { if (!disposed) setBusy(false); }
  };

  return (
    <section class="panel provider-detail-panel stack" aria-label="Muse connection">
      <div class="settings-label-row">
        <h3>Muse account</h3>
        <InfoTooltip
          text="Sign in with GitHub to use your Muse subscription, leave the enterprise URL empty for github.com, or paste a COPILOT_GITHUB_TOKEN as the API key instead. The Auto model routes each conversation through Copilot's model router; its tiers (efficiency, balance, intelligence) are selected with the model reasoning effort."
          label="About Muse account"
        />
      </div>
      <Show when={session().login}><span>{session().login}</span></Show>
      <p role="status">{session().connected ? `Connected${session().api_endpoint ? ` via ${session().api_endpoint}` : ""}.` : "Muse is not connected."}</p>
      <label class="stack">GitHub Enterprise URL (optional)
        <input class="input" value={enterpriseUrl()} disabled={busy()} placeholder="company.ghe.com"
          onInput={(event) => setEnterpriseUrl(event.currentTarget.value)} />
      </label>
      <div class="row-wrap">
        <button class="btn" data-variant="primary" type="button" disabled={busy()} onClick={signIn}>{busy() ? "Please wait..." : "Continue with Muse"}</button>
        <Show when={session().connected}><button class="btn" type="button" disabled={busy()} onClick={signOut}>Sign out</button></Show>
        <Show when={session().connected}><button class="btn" type="button" disabled={busy()} onClick={refreshModels}>Refresh Muse models</button></Show>
      </div>
      <Show when={attemptId()}>
        <section class="stack" aria-label="Complete Muse sign-in">
          <p class="hint">Open the link below and enter this code to authorize k41:</p>
          <p><code>{userCode()}</code></p>
          <div class="row-wrap">
            <a class="btn" data-variant="primary" href={verificationUrl()} target="_blank" rel="noopener noreferrer">Open GitHub device authorization</a>
            <button class="btn" type="button" disabled={busy()} onClick={cancelSignIn}>Cancel sign-in</button>
          </div>
        </section>
      </Show>
      <Show when={message()}><p class="hint" role="status">{message()}</p></Show>
    </section>
  );
}
