import { createSignal } from "solid-js";
import { Button } from "@/components/Button";
import { Dialog } from "@/components/Dialog";

/** Present a modal with a title, body, and optional footer actions. */
export default function DialogExample() {
  const [open, setOpen] = createSignal(false);

  return (
    <>
      <Button onClick={() => setOpen(true)}>Open dialog</Button>
      <Dialog open={open()} title="Workspace details" subtitle="Research workspace" onClose={() => setOpen(false)}
        footer={<Button onClick={() => setOpen(false)}>Done</Button>}>
        <p>This workspace uses the local execution environment.</p>
      </Dialog>
    </>
  );
}
