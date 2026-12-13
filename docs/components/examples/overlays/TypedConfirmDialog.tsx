import { createSignal, Show } from "solid-js";
import { Button } from "@/components/Button";
import { TypedConfirmDialog } from "@/components/TypedConfirmDialog";

/** Require an exact value before enabling a confirmation action. */
export default function TypedConfirmDialogExample() {
  const [open, setOpen] = createSignal(false);
  const [removed, setRemoved] = createSignal(false);

  return (
    <div class="row-wrap">
      <Button variant="danger" onClick={() => { setRemoved(false); setOpen(true); }}>Remove sample</Button>
      <Show when={removed()}><span role="status">Sample removed.</span></Show>
      <TypedConfirmDialog open={open()} title="Remove sample?" expected="research" confirmLabel="Remove"
        onClose={() => setOpen(false)} onConfirm={() => { setRemoved(true); setOpen(false); }}>
        <p>Confirm removal of the example workspace.</p>
      </TypedConfirmDialog>
    </div>
  );
}
