import { createSignal, Show } from "solid-js";
import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";

/** Ask the user to confirm an action and optionally show a pending state. */
export default function ConfirmDialogExample() {
  const [open, setOpen] = createSignal(false);
  const [archived, setArchived] = createSignal(false);

  return (
    <div class="row-wrap">
      <Button variant="warning" onClick={() => { setArchived(false); setOpen(true); }}>Archive project</Button>
      <Show when={archived()}><span role="status">Sample project archived.</span></Show>
      <ConfirmDialog open={open()} title="Archive project?" variant="warning" confirmLabel="Archive"
        message="The sample project will move to the archive." onClose={() => setOpen(false)}
        onConfirm={() => { setArchived(true); setOpen(false); }} />
    </div>
  );
}
