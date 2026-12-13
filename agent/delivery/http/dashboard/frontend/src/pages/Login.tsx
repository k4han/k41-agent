import { createSignal } from "solid-js";
import { Bot, LogIn } from "lucide-solid";

import { readError } from "@/lib/api";
import { Button } from "@/components/Button";

export function LoginPage() {
  const query = new URLSearchParams(window.location.search);
  const passwordChanged = query.get("status") === "password-changed";
  const next = query.get("next");
  const chatLocation = next?.startsWith("/chat?") && new URLSearchParams(next.slice(6)).has("thread_id") ? next : "/";
  const [password, setPassword] = createSignal("");
  const [error, setError] = createSignal("");
  const [loading, setLoading] = createSignal(false);

  const submit = async (event: Event) => {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const response = await fetch("/login", {
        method: "POST",
        headers: {
          "content-type": "application/json",
          accept: "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify({ password: password() }),
      });
      if (!response.ok) {
        throw new Error(await readError(response));
      }
      const result = await response.json() as { password_change_required?: boolean };
      window.location.href = result.password_change_required
        ? "/change-password?" + new URLSearchParams({ next: chatLocation })
        : chatLocation;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Login failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <main class="auth-page">
      <section class="panel auth-panel">
        <div class="panel-body stack">
          <div class="row">
            <div class="brand-mark">
              <Bot size={16} />
            </div>
            <div>
              <h1 class="page-title">Kai Console</h1>
              <p class="page-subtitle">Sign in with the admin password.</p>
              {passwordChanged ? <p class="hint" role="status">Password changed. Sign in with your new password.</p> : null}
              <p class="hint">
                First login password: <span class="mono">1234</span>. You will be asked to set a new password.
              </p>
            </div>
          </div>
          <form class="stack" onSubmit={submit}>
            <div class="field">
              <label>Password</label>
              <input
                class="input"
                type="password"
                value={password()}
                onInput={(event) => setPassword(event.currentTarget.value)}
                autofocus
              />
            </div>
            {error() ? <div class="badge" data-variant="danger">{error()}</div> : null}
            <Button variant="primary" type="submit" disabled={loading()}>
              <LogIn size={14} />
              {loading() ? "Signing in..." : "Sign In"}
            </Button>
          </form>
        </div>
      </section>
    </main>
  );
}

