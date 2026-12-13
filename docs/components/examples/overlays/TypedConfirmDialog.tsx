import { createSignal, Show } from "solid-js";
import { Button } from "@/components/Button";
import { ConfirmDialog } from "@/components/ConfirmDialog";

/** Require an exact value before enabling a confirmation action. */
export default function TypedConfirmDialogExample() {
  const [open, setOpen] = createSignal(false);
  const [removed, setRemoved] = createSignal(false);

  return (
    <div class="row-wrap">
      <Button variant="danger" onClick={() => { setRemoved(false); setOpen(true); }}>Remove sample</Button>
      <Show when={removed()}><span role="status">Sample removed.</span></Show>
      <ConfirmDialog open={open()} title="Remove sample?" requireTypedText="research" confirmLabel="Remove"
        onClose={() => setOpen(false)} onConfirm={() => { setRemoved(true); setOpen(false); }}>
        <p>Confirm removal of the example workspace.</p>
      </ConfirmDialog>
    </div>
  );
}
