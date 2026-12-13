import { createSignal } from "solid-js";
import { useToast } from "@/components/Toast";

export function useAsyncAction() {
  const [busy, setBusy] = createSignal(false);
  const { showToast } = useToast();
  const run = async (action: () => Promise<unknown>, options: {
    success: string;
    error: string;
    onSuccess?: () => void | Promise<void>;
  }) => {
    if (busy()) return;
    setBusy(true);
    try {
      await action();
      showToast(options.success);
      await options.onSuccess?.();
    } catch (cause) {
      showToast(cause instanceof Error ? cause.message : options.error, "error");
    } finally {
      setBusy(false);
    }
  };
  return { busy, run };
}
