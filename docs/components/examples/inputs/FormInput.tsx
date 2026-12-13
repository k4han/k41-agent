import { createSignal } from "solid-js";
import { FormInput } from "@/components/FormInput";

/** Edit a controlled single-line value with optional validation and password visibility. */
export default function FormInputExample() {
  const [value, setValue] = createSignal("demo-secret");

  return (
    <FormInput ariaLabel="Demo password" type="password" value={value()} onChange={setValue}
      minLength={8} showTogglePassword showValidationStatus validateOnChange />
  );
}
