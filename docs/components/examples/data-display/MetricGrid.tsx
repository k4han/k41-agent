import { MetricGrid } from "@/components/Metrics";

/** Display a collection of labeled values as dashboard metric cards. */
export default function MetricGridExample() {
  return <MetricGrid items={[
    { value: 12, label: "Projects" }, { value: 4, label: "Agents" }, { value: 8, label: "Runs" },
  ]} />;
}
