import { FormSpacer } from "@/components/FormLayout";

/** Reserve vertical space between sections or fields. */
export default function FormSpacerExample() {
  return (
    <div>
      <div>Account details</div>
      <FormSpacer size={24} />
      <div>Workspace preferences</div>
    </div>
  );
}
