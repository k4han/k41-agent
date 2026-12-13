import { FormField, FormFieldGroup } from "@/components/FormField";

/** Group related fields under a shared title and description. */
export default function FormFieldGroupExample() {
  return (
    <FormFieldGroup title="Contact details" description="Used for workspace notifications.">
      <FormField id="contact-email" label="Email">
        <input class="input" id="contact-email" type="email" placeholder="team@example.com" />
      </FormField>
    </FormFieldGroup>
  );
}
