import { InfoTooltip } from "@/components/InfoTooltip";

/** Reveal contextual information on hover, focus, or click. */
export default function InfoTooltipExample() {
  return (
    <div class="row-wrap">
      <span>Execution environment</span>
      <InfoTooltip label="About execution environments" text="Choose where the workspace runs its tasks." />
    </div>
  );
}
