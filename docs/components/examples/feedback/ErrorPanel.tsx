import { createSignal, Show } from "solid-js";
import { ErrorPanel } from "@/components/State";

/** Show a panel-level error and an optional retry action. */
export default function ErrorPanelExample() {
  const [loaded, setLoaded] = createSignal(false);

  return (
    <Show when={!loaded()} fallback={<p role="status">Workspace loaded.</p>}>
      <ErrorPanel message="Workspace could not be loaded." onRetry={() => setLoaded(true)} />
    </Show>
  );
}
