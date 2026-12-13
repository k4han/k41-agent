import { FormFieldInline } from "@/components/FormField";

/** Place a field label alongside its input and show help or validation underneath. */
export default function FormFieldInlineExample() {
  return (
    <FormFieldInline id="timeout" label="Timeout" helper="In seconds">
      <input class="input" id="timeout" type="number" value="30" min="1" />
    </FormFieldInline>
  );
}
