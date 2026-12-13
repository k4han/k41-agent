import { EmptyTableRow } from "@/components/EmptyTableRow";

/** Fill a table body with an empty message spanning all columns. */
export default function EmptyTableRowExample() {
  return (
    <div class="table-wrap">
      <table class="table">
        <thead><tr><th>Project</th><th>Status</th></tr></thead>
        <tbody><EmptyTableRow colSpan={2} message="No projects found." /></tbody>
      </table>
    </div>
  );
}
