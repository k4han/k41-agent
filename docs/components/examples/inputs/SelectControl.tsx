import { createSignal } from "solid-js";
import { SelectControl } from "@/components/SelectControl";

/** Select one option from a compact menu for toolbars and other inline controls. */
export default function SelectControlExample() {
  const [value, setValue] = createSignal("recent");

  return (
    <SelectControl ariaLabel="Sort projects" value={value()} onChange={setValue}
      options={[{ value: "recent", label: "Recently updated" }, { value: "name", label: "Name" }]} />
  );
}
