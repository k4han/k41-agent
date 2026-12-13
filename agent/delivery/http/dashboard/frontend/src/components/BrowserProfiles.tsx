import { SelectControl } from "@/components/SelectControl";
import { createSignal, For, onCleanup, onMount, Show } from "solid-js";
import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { apiFetch, deleteJson, patchJson, postJson, putJson } from "@/lib/api";
import { API_PATHS } from "@/lib/endpoints";
import type { BrowserProfile } from "@/types";

export function BrowserProfiles() {
  const [profiles, setProfiles] = createSignal<BrowserProfile[]>([]);
  const [selected, setSelected] = createSignal<string | null>(null);
  const [temporarySelected, setTemporarySelected] = createSignal<string | null>(null);
  const [loading, setLoading] = createSignal(false);
  const [loaded, setLoaded] = createSignal(false);
  const [saving, setSaving] = createSignal(false);
  const [error, setError] = createSignal("");
  const [notice, setNotice] = createSignal("");
  const [newName, setNewName] = createSignal("");
  const [renaming, setRenaming] = createSignal<string | null>(null);
  const [renamed, setRenamed] = createSignal("");
  const [confirmAction, setConfirmAction] = createSignal<{ kind: "reset" | "delete"; profile: BrowserProfile } | null>(null);
  let generation = 0;
  const busy = () => loading() || saving();

  const load = async () => {
    const current = ++generation;
    setLoading(true); setError("");
    try {
      const [list, binding, temporary] = await Promise.all([
        apiFetch<{ profiles: BrowserProfile[] }>(API_PATHS.browserProfiles, { cache: "no-store" }),
        apiFetch<{ profile_id: string | null }>(API_PATHS.browserDefaultProfile, { cache: "no-store" }),
        apiFetch<{ profile_id: string | null }>(API_PATHS.browserTemporaryProfile, { cache: "no-store" }),
      ]);
      if (current === generation) {
        setProfiles(list.profiles); setSelected(binding.profile_id);
        setTemporarySelected(temporary.profile_id); setLoaded(true);
      }
    } catch (cause) {
      if (current === generation) setError(cause instanceof Error ? cause.message : "Failed to load login profiles.");
    } finally {
      if (current === generation) setLoading(false);
    }
  };
  const mutate = async (operation: () => Promise<string>) => {
    if (busy()) return false;
    setSaving(true); setError(""); setNotice("");
    try {
      const message = await operation();
      if (disposed) return false;
      setNotice(message);
      await load();
      return true;
    } catch (cause) {
      if (!disposed) setError(cause instanceof Error ? cause.message : "Failed to update login profiles.");
      return false;
    } finally { if (!disposed) setSaving(false); }
  };
  const create = async (event: SubmitEvent) => {
    event.preventDefault();
    const name = newName().trim();
    if (name && await mutate(async () => {
      await postJson(API_PATHS.browserProfiles, { name });
      return `Created ${name}.`;
    })) setNewName("");
  };
  const rename = async (event: SubmitEvent, profile: BrowserProfile) => {
    event.preventDefault();
    const name = renamed().trim();
    if (name && await mutate(async () => {
      await patchJson(`${API_PATHS.browserProfiles}/${profile.profile_id}`, { name });
      return `Renamed to ${name}.`;
    })) setRenaming(null);
  };
  const resetData = (profile: BrowserProfile) => {
    setConfirmAction({ kind: "reset", profile });
  };
  const remove = (profile: BrowserProfile) => {
    setConfirmAction({ kind: "delete", profile });
  };
  const performConfirm = async () => {
    const current = confirmAction();
    if (!current) return;
    setConfirmAction(null);
    if (current.kind === "reset") {
      await mutate(async () => {
        const result = await postJson<{ saved_data_removed: boolean }>(`${API_PATHS.browserProfiles}/${current.profile.profile_id}/reset-data`);
        return result.saved_data_removed
          ? `Reset browser data for ${current.profile.name}.`
          : `Reset browser data for ${current.profile.name}. K41 will remove any files still in use once they are released.`;
      });
    } else {
      await mutate(async () => {
        const result = await deleteJson<{ saved_data_removed?: boolean }>(`${API_PATHS.browserProfiles}/${current.profile.profile_id}`);
        return result.saved_data_removed === false
          ? `Deleted ${current.profile.name}. Some of its files are still in use, and K41 removes them automatically once they are released.`
          : `Deleted ${current.profile.name}.`;
      });
    }
  };
  const selectProfile = async (value: string, temporary = false) => {
    const profileId = value || null;
    await mutate(async () => {
      const result = await putJson<{ profile_id: string }>(temporary ? API_PATHS.browserTemporaryProfile : API_PATHS.browserDefaultProfile, { profile_id: profileId });
      if (!disposed) (temporary ? setTemporarySelected : setSelected)(result.profile_id);
      return temporary ? "No workspace login profile updated." : "Account default login profile updated.";
    });
  };
  const isProfileInUse = (profile: BrowserProfile) =>
    profile.open_thread_ids ? profile.open_thread_ids.length > 0 : Boolean(profile.open_thread_id);

  let disposed = false;
  onMount(() => void load());
  onCleanup(() => { disposed = true; generation += 1; });

  return <section id="login-profiles" class="panel" aria-label="Browser login profiles" aria-busy={busy()}>
    <div class="panel-header">
      <h2 class="panel-title">Login profiles</h2>
      <Button variant="secondary" size="sm" type="button" disabled={busy()} onClick={() => void load()}>Reload profiles</Button>
    </div>
    <div class="panel-body stack">
      <Show when={error()}><div class="browser-setup-error" role="alert">{error()}</div></Show>
      <Show when={notice()}><p role="status">{notice()}</p></Show>
      <Show when={loading()}><p role="status">Loading profiles...</p></Show>
      <div class="browser-profile-defaults">
        <label class="field">Default login profile
          <SelectControl ariaLabel="Default login profile" disabled={busy() || !loaded()}
            value={selected() ?? profiles()[0]?.profile_id ?? ""} onChange={(value) => void selectProfile(value)}
            options={profiles().map((profile) => ({ value: profile.profile_id, label: profile.name }))} />
        </label>
        <label class="field">No workspace login profile
          <SelectControl ariaLabel="No workspace login profile" disabled={busy() || !loaded()}
            value={temporarySelected() ?? profiles()[0]?.profile_id ?? ""} onChange={(value) => void selectProfile(value, true)}
            options={profiles().map((profile) => ({ value: profile.profile_id, label: profile.name }))} />
        </label>
      </div>
      <form class="browser-profile-create" autocomplete="off" onSubmit={(event) => void create(event)}>
        <label class="field">New profile name
          <input class="input" aria-label="New profile name" maxlength={100} value={newName()} disabled={busy()}
            onInput={(event) => setNewName(event.currentTarget.value)} />
        </label>
        <Button variant="primary" type="submit" disabled={busy() || !newName().trim()}>Create profile</Button>
      </form>
      <Show when={loaded() && !loading() && !profiles().length}><p class="empty compact">You have no login profiles.</p></Show>
      <Show when={profiles().length}>
        <div>
          <For each={profiles()}>{profile => <div class="browser-profile-row">
            <Show when={renaming() === profile.profile_id} fallback={<>
              <strong class="browser-profile-name">{profile.name}{profile.is_builtin ? " (built-in)" : ""}</strong>
              <div class="row-wrap">
                <Show when={!profile.is_builtin}>
                  <Button variant="secondary" size="sm" type="button" disabled={busy()} aria-label={`Rename ${profile.name}`} onClick={() => {
                    setRenamed(profile.name); setRenaming(profile.profile_id); setError("");
                  }}>Rename</Button>
                </Show>
                <Button variant="secondary" size="sm" type="button" disabled={busy() || isProfileInUse(profile)} aria-label={`Reset data for ${profile.name}`}
                  title={isProfileInUse(profile) ? "Close every browser session using this profile before resetting its data." : undefined}
                  onClick={() => resetData(profile)}>Reset data</Button>
                <Show when={!profile.is_builtin}>
                  <Button variant="secondary" size="sm" type="button" disabled={busy() || isProfileInUse(profile)} aria-label={`Delete ${profile.name}`}
                    title={isProfileInUse(profile) ? "Close every conversation using this profile before deleting it." : undefined}
                    onClick={() => remove(profile)}>Delete</Button>
                </Show>
              </div>
            </>}>
              <form class="row-wrap" autocomplete="off" onSubmit={(event) => void rename(event, profile)}>
                <input class="input" aria-label={`New name for ${profile.name}`} maxlength={100} value={renamed()} disabled={saving()}
                  onInput={(event) => setRenamed(event.currentTarget.value)} />
                <Button variant="primary" type="submit" disabled={saving() || !renamed().trim()}>Save name</Button>
                <Button type="button" disabled={saving()} onClick={() => setRenaming(null)}>Cancel</Button>
              </form>
            </Show>
          </div>}</For>
        </div>
      </Show>
    </div>
    <ConfirmDialog
      open={confirmAction() !== null}
      title={confirmAction()?.kind === "reset" ? "Reset browser data?" : "Delete login profile?"}
      message={
        confirmAction()?.kind === "reset"
          ? `Reset browser data for ${confirmAction()?.profile.name}? This clears cookies, saved logins, and site data for every project and conversation using this profile. You will need to sign in again.`
          : `Delete ${confirmAction()?.profile.name}? Its saved logins are removed for every project and conversation that uses it.`
      }
      confirmLabel={confirmAction()?.kind === "reset" ? "Reset data" : "Delete"}
      variant={confirmAction()?.kind === "reset" ? "warning" : "danger"}
      loading={saving()}
      onClose={() => setConfirmAction(null)}
      onConfirm={() => void performConfirm()}
    />
  </section>;
}
