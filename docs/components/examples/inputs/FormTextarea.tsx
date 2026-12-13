import { createSignal } from "solid-js";
import { FormTextarea } from "@/components/FormInput";

/** Edit multiline text with configurable size, resizing, and validation. */
export default function FormTextareaExample() {
  const [value, setValue] = createSignal("Summarize this workspace.");

  return (
    <FormTextarea ariaLabel="Instructions" value={value()} onChange={setValue} rows={3} resize="vertical" />
  );
}
