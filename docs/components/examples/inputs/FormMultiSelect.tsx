import { createSignal } from "solid-js";
import { FormMultiSelect } from "@/components/FormSelect";

/** Select multiple values with a configurable maximum number of selections. */
export default function FormMultiSelectExample() {
  const [values, setValues] = createSignal(["read"]);

  return (
    <FormMultiSelect label="Permissions" values={values()} onChange={setValues} maxSelections={2}
      options={[{ value: "read", label: "Read" }, { value: "write", label: "Write" }, { value: "run", label: "Run" }]} />
  );
}
