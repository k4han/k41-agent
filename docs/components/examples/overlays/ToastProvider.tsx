import { Button } from "@/components/Button";
import { ToastProvider, useToast } from "@/components/Toast";

/** Make transient success, warning, and error messages available to descendants. */
export default function ToastProviderExample() {
  return <ToastProvider><ToastActions /></ToastProvider>;
}

function ToastActions() {
  const { showToast } = useToast();

  return (
    <div class="row-wrap">
      <Button onClick={() => showToast("Project saved.")}>Success</Button>
      <Button onClick={() => showToast("The project name is in use.", "warning")}>Warning</Button>
      <Button onClick={() => showToast("Could not save the project.", "error")}>Error</Button>
    </div>
  );
}
