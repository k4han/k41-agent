import { createSignal, Show } from "solid-js";
import { FolderOpen } from "lucide-solid";
import { EmptyState } from "@/components/EmptyState";
import "@/styles/routes/home.css";

/** Explain why a view is empty and give the user a clear next action. */
export default function EmptyStateExample() {
  const [created, setCreated] = createSignal(false);

  return (
    <Show when={!created()} fallback={<p role="status">Sample project created.</p>}>
      <EmptyState icon={<FolderOpen size={20} />} message="No projects yet"
        hint="Create a project to keep related work together."
        action="Create project" onAction={() => setCreated(true)} />
    </Show>
  );
}
