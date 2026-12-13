import { FormField } from "@/components/FormField";

/** Associate a label with an input and display a required marker, hint, or error. */
export default function FormFieldExample() {
  return (
    <FormField id="project-name" label="Project name" helper="Choose a short, recognizable name." required>
      <input class="input" id="project-name" placeholder="Example project" required />
    </FormField>
  );
}
