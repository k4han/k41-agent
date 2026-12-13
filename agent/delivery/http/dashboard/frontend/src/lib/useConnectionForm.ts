import { createSignal, onCleanup } from "solid-js";
import { useToast } from "@/components/Toast";

type VerificationResult = {
  ok: boolean;
  latency_ms: number;
  message: string;
  error_code?: string;
};

export function useConnectionForm<T>(initialValue: T) {
  const [form, setForm] = createSignal(initialValue);
  const [initial, setInitial] = createSignal(initialValue);
  const [busy, setBusy] = createSignal(false);
  const [verifyingForm, setVerifyingForm] = createSignal(false);
  const [formTestResult, setFormTestResult] = createSignal<VerificationResult | null>(null);
  const { showToast } = useToast();
  const isDirty = () => JSON.stringify(form()) !== JSON.stringify(initial());
  let verification = 0;

  const resetVerification = () => {
    verification++;
    setVerifyingForm(false);
    setFormTestResult(null);
  };
  onCleanup(() => { verification++; });

  const verify = async (request: () => Promise<VerificationResult>) => {
    if (verifyingForm() || busy()) return;
    const attempt = ++verification;
    setVerifyingForm(true);
    setFormTestResult(null);
    try {
      const result = await request();
      if (attempt !== verification) return;
      setFormTestResult(result);
      if (result.ok) showToast(result.message || `Connected (⚡ ${result.latency_ms}ms)`);
      else showToast(result.message || "Connection verification failed.", "error");
    } catch (error) {
      if (attempt !== verification) return;
      const message = error instanceof Error ? error.message : "Verification request failed.";
      setFormTestResult({ ok: false, latency_ms: 0, message, error_code: "REQUEST_FAILED" });
      showToast(message, "error");
    } finally {
      if (attempt === verification) setVerifyingForm(false);
    }
  };

  return { form, setForm, initial, setInitial, isDirty, busy, setBusy, verifyingForm, formTestResult, resetVerification, verify };
}
