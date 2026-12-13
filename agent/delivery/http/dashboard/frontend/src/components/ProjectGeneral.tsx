import { createSignal, Show } from "solid-js";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";
import { Button } from "@/components/Button";

export function ProjectGeneral(props: {
  label: string;
  busy: boolean;
  onRename: (label: string) => Promise<void>;
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const [draft, setDraft] = createSignal<string>();
  const [error, setError] = createSignal("");
  const name = () => draft() ?? props.label;
  const dirty = () => name() !== props.label;
  const canSave = () => !props.busy && !!name().trim() && name().trim() !== props.label;
  useUnsavedChanges(dirty, () => setDraft(undefined), { onDirtyChange: props.onDirtyChange });

  const submit = async (event: SubmitEvent) => {
    event.preventDefault();
    if (!canSave()) return;
    setError("");
    try {
      await props.onRename(name().trim());
      setDraft(undefined);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Failed to rename project.");
    }
  };

  return <section class="panel project-resource-panel" aria-label="General project settings">
    <form class="project-form" onSubmit={(event) => void submit(event)} aria-busy={props.busy}>
      <label class="field">Project name
        <input class="input" value={name()} onInput={(event) => setDraft(event.currentTarget.value)}
          maxlength={255} required disabled={props.busy} />
      </label>
      <Show when={error()}><div class="project-error" role="alert">{error()}</div></Show>
      <Button variant="primary" type="submit" disabled={!canSave()}>Save name</Button>
    </form>
  </section>;
}
