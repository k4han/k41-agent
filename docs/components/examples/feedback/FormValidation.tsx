import { createSignal } from "solid-js";
import { FormValidation, type ValidationMessage } from "@/components/FormValidation";

/** List validation messages with severity, a summary, and optional dismissal. */
export default function FormValidationExample() {
  const [messages, setMessages] = createSignal<ValidationMessage[]>([
    { type: "error", field: "Project name", message: "Enter a project name." },
    { type: "warning", field: "Timeout", message: "This may be too short for larger jobs." },
  ]);

  return <FormValidation messages={messages()} showSummary
    onDismiss={(index) => setMessages((current) => current.filter((_, item) => item !== index))} />;
}
