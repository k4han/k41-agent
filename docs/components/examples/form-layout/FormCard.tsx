import { FormCard } from "@/components/FormLayout";
import { FormField } from "@/components/FormField";

/** Place related settings in a titled card with a choice of surface and size. */
export default function FormCardExample() {
  return (
    <FormCard title="Workspace" description="Manage the workspace display name." variant="elevated">
      <FormField id="workspace-name" label="Display name">
        <input class="input" id="workspace-name" value="Research" />
      </FormField>
    </FormCard>
  );
}
