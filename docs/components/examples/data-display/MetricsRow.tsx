import { MetricCard, MetricsRow } from "@/components/Metrics";

/** Lay out custom metric content in the dashboard's three-column grid. */
export default function MetricsRowExample() {
  return (
    <MetricsRow>
      <MetricCard value={7} label="Completed" />
      <MetricCard value={2} label="Running" />
      <MetricCard value={1} label="Queued" />
    </MetricsRow>
  );
}
