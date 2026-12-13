import { createSignal } from "solid-js";
import { FormButton } from "@/components/FormLoading";

/** Submit a form with an inline pending state and temporary interaction lock. */
export default function FormButtonExample() {
  const [saving, setSaving] = createSignal(false);

  return (
    <FormButton loading={saving()} loadingText="Saving settings" onClick={() => {
      setSaving(true);
      window.setTimeout(() => setSaving(false), 1200);
    }}>
      Save settings
    </FormButton>
  );
}
