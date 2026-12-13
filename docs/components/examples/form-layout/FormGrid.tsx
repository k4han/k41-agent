import { FormGrid } from "@/components/FormLayout";
import { FormField } from "@/components/FormField";

/** Arrange form fields in fixed or responsive columns. */
export default function FormGridExample() {
  return (
    <FormGrid columns="auto" gap={12}>
      <FormField id="first-name" label="First name"><input class="input" id="first-name" /></FormField>
      <FormField id="last-name" label="Last name"><input class="input" id="last-name" /></FormField>
    </FormGrid>
  );
}
