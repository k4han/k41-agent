import { FormActions } from "@/components/FormLayout";
import { Button } from "@/components/Button";

/** Align primary and secondary form actions at the end of a form. */
export default function FormActionsExample() {
  return (
    <FormActions align="right">
      <Button>Cancel</Button>
      <Button variant="primary">Save changes</Button>
    </FormActions>
  );
}
