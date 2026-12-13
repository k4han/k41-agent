import { createSignal } from "solid-js";
import { Button } from "@/components/Button";
import { DataGate } from "@/components/State";

/** Show loading or error states until data is available to the render callback. */
export default function DataGateExample() {
  const [workspace, setWorkspace] = createSignal<string>();

  return (
    <div class="stack">
      <div><Button onClick={() => setWorkspace(workspace() ? undefined : "Research")}>Toggle sample data</Button></div>
      <DataGate data={workspace()} error="">{(name) => <p>Workspace: {name()}</p>}</DataGate>
    </div>
  );
}
