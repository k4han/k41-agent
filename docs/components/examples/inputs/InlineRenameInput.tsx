import { createSignal, Show } from "solid-js";
import { Button } from "@/components/Button";
import { InlineRenameInput } from "@/components/InlineRenameInput";
import "@/styles/routes/history.css";

/** Edit a title inline. Enter commits the value, and Escape cancels the edit. */
export default function InlineRenameInputExample() {
  const [title, setTitle] = createSignal("Research workspace");
  const [draft, setDraft] = createSignal(title());
  const [editing, setEditing] = createSignal(false);

  return (
    <Show when={editing()} fallback={
      <Button onClick={() => { setDraft(title()); setEditing(true); }}>Rename {title()}</Button>
    }>
      <InlineRenameInput value={draft()} onInput={setDraft} onCancel={() => setEditing(false)}
        onBlur={() => { setTitle(draft().trim() || title()); setEditing(false); }} />
    </Show>
  );
}
