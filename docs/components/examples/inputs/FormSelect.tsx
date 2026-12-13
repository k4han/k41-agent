import { createSignal } from "solid-js";
import { FormSelect } from "@/components/FormSelect";

/** Select one value with form labeling, validation, and optional help text. */
export default function FormSelectExample() {
  const [value, setValue] = createSignal("local");

  return (
    <FormSelect label="Execution environment" value={value()} onChange={setValue}
      options={[{ value: "local", label: "Local" }, { value: "remote", label: "Remote" }]} />
  );
}
