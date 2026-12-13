import { FormSection } from "@/components/FormLayout";
import { FormField } from "@/components/FormField";

/** Group fields in a titled section with an optional collapsible body. */
export default function FormSectionExample() {
  return (
    <FormSection title="Advanced settings" description="Optional execution settings." collapsible>
      <FormField id="retry-count" label="Retries"><input class="input" id="retry-count" type="number" value="3" /></FormField>
    </FormSection>
  );
}
