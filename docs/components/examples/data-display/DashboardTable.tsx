import { createSignal } from "solid-js";
import { Button } from "@/components/Button";
import { DashboardTable } from "@/components/DashboardTable";
import { StatusBadge } from "@/components/StatusBadge";

/** Render dashboard rows with a consistent table layout and built-in empty state. */
export default function DashboardTableExample() {
  const rows = [
    { name: "Research", status: "active" },
    { name: "Operations", status: "paused" },
  ];
  const [showRows, setShowRows] = createSignal(true);

  return (
    <div class="stack">
      <div><Button size="sm" onClick={() => setShowRows(!showRows())}>Toggle sample rows</Button></div>
      <DashboardTable columns={[{ header: "Project" }, { header: "Status" }]}
        rows={showRows() ? rows : []} emptyMessage="No projects found.">
        {(row) => <tr><td>{row.name}</td><td><StatusBadge status={row.status} /></td></tr>}
      </DashboardTable>
    </div>
  );
}
