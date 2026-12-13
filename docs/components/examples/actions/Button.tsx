import { Plus, Trash2 } from "lucide-solid";
import { createSignal, Show } from "solid-js";
import { Button } from "@/components/Button";

/** Trigger actions with a consistent hierarchy, optional icons, and loading feedback. */
export default function ButtonExample() {
  const [message, setMessage] = createSignal("");

  return (
    <div class="stack">
      <div class="row-wrap">
        <Button variant="primary" icon={<Plus size={16} />} onClick={() => setMessage("Sample project created.")}>
          Create project
        </Button>
        <Button variant="secondary" onClick={() => setMessage("Project: Research")}>View details</Button>
        <Button variant="ghost" onClick={() => setMessage("")}>Cancel</Button>
        <Button variant="danger" icon={<Trash2 size={16} />} onClick={() => setMessage("Sample project deleted.")}>
          Delete
        </Button>
        <Button variant="primary" loading loadingText="Saving">Save</Button>
      </div>
      <Show when={message()}><p role="status">{message()}</p></Show>
    </div>
  );
}
