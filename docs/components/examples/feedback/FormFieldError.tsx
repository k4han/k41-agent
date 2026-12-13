import { FormFieldError } from "@/components/FormValidation";

/** Show a compact error or warning message beside its field. */
export default function FormFieldErrorExample() {
  return (
    <div class="stack">
      <FormFieldError error="Enter a valid email address." />
      <FormFieldError warning="This value is lower than recommended." />
    </div>
  );
}
