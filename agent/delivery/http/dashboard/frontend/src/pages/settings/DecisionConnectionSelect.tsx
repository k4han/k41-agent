import { createMemo } from "solid-js";
import { SelectControl, type SelectControlOption } from "@/components/SelectControl";
import type { DecisionProvidersPayload } from "@/types";

export function DecisionConnectionSelect(props: {
  providers: DecisionProvidersPayload["providers"];
  value: string;
  label: string;
  disabled?: boolean;
  placeholder: string;
  allowFallback?: boolean;
  configuredOnly?: boolean;
  onChange: (name: string) => void;
}) {
  const selected = createMemo(() => props.providers.find((provider) => provider.name.toLowerCase() === props.value.toLowerCase()));
  const options = createMemo<SelectControlOption[]>(() => {
    const items: SelectControlOption[] = [{ value: "", label: props.placeholder, disabled: !props.allowFallback }];
    if (props.value && !selected()) {
      items.push({ value: props.value, label: `${props.value} (unavailable)`, disabled: true });
    }
    for (const provider of props.providers) {
      const model = provider.fields.model ? ` / ${provider.fields.model}` : "";
      const status = provider.configured ? "" : " (incomplete)";
      items.push({
        value: provider.name,
        label: `${provider.name}${model}${status}`,
        disabled: props.configuredOnly && !provider.configured,
      });
    }
    return items;
  });
  return (
    <SelectControl value={selected()?.name || props.value} options={options()} ariaLabel={props.label}
      disabled={props.disabled} onChange={props.onChange} />
  );
}
