import { createSignal } from "solid-js";
import { FormState } from "@/components/FormLoading";

/** Show loading, success, or error feedback for a form operation. */
export default function FormStateExample() {
  const [retried, setRetried] = createSignal(false);

  return (
    <FormState state={retried() ? "success" : "error"} errorText="Could not save settings."
      successText="Settings saved." onRetry={() => setRetried(true)} />
  );
}
