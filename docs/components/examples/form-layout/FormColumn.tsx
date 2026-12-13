import { FormColumn, FormRow } from "@/components/FormLayout";
import { FormField } from "@/components/FormField";

/** Control the width or flex behavior of a column inside a form row. */
export default function FormColumnExample() {
  return (
    <FormRow>
      <FormColumn width={100}>
        <FormField id="port" label="Port"><input class="input" id="port" value="8080" /></FormField>
      </FormColumn>
      <FormColumn flex>
        <FormField id="host" label="Host"><input class="input" id="host" value="localhost" /></FormField>
      </FormColumn>
    </FormRow>
  );
}
