import { createSignal } from "solid-js";
import { FormSuccess } from "@/components/FormValidation";

/** Show a success message that the user can dismiss. */
export default function FormSuccessExample() {
  const [visible, setVisible] = createSignal(true);
  return <FormSuccess message="Settings saved." show={visible()} onDismiss={() => setVisible(false)} />;
}
