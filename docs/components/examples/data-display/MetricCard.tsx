import { MetricCard } from "@/components/Metrics";

/** Display one metric as a prominent value with a short label. */
export default function MetricCardExample() {
  return <MetricCard value={12} label="Active projects" />;
}
