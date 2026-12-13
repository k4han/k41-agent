import { FormRow } from "@/components/FormLayout";
import { Button } from "@/components/Button";

/** Align form content horizontally with adjustable spacing and justification. */
export default function FormRowExample() {
  return (
    <FormRow align="center" gap={12}>
      <Button>Cancel</Button>
      <Button variant="primary">Save</Button>
    </FormRow>
  );
}
