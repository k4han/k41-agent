import { StatusBadge } from "@/components/StatusBadge";

/** Label an item with a semantic status and optional custom content. */
export default function StatusBadgeExample() {
  return (
    <div class="row-wrap">
      <StatusBadge status="running">Running</StatusBadge>
      <StatusBadge status="completed">Completed</StatusBadge>
      <StatusBadge status="pending">Pending</StatusBadge>
      <StatusBadge status="failed">Failed</StatusBadge>
    </div>
  );
}
