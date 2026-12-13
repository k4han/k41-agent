import { createSignal } from "solid-js";
import { Button } from "@/components/Button";
import { FormFieldLoading } from "@/components/FormLoading";

/** Place a loading overlay over existing field content. */
export default function FormFieldLoadingExample() {
  const [loading, setLoading] = createSignal(true);

  return (
    <div class="stack">
      <FormFieldLoading loading={loading()}>
        <input class="input" aria-label="Workspace name" value="Research" disabled={loading()} />
      </FormFieldLoading>
      <div><Button onClick={() => setLoading(!loading())}>Toggle loading</Button></div>
    </div>
  );
}
