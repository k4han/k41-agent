import { FormProgress } from "@/components/FormValidation";

/** Show completed, current, and remaining steps in a multi-step form. */
export default function FormProgressExample() {
  return <FormProgress steps={[
    { label: "Details", completed: true },
    { label: "Access", completed: false, current: true },
    { label: "Review", completed: false },
  ]} />;
}
