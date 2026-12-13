import { createSignal } from "solid-js";
import { Button } from "@/components/Button";
import { SettingsResourceToolbar } from "@/components/SettingsResourceToolbar";
import "@/styles/routes/settings.css";

/** Combine search, filters, and actions for a settings resource list. */
export default function SettingsResourceToolbarExample() {
  const [query, setQuery] = createSignal("");

  return (
    <div class="stack">
      <SettingsResourceToolbar searchPlaceholder="Search projects" searchValue={query()} onSearchInput={setQuery}
        actions={<Button variant="primary" onClick={() => setQuery("")}>Clear search</Button>} />
      <p role="status">{query() ? `Searching for “${query()}”` : "Showing all projects"}</p>
    </div>
  );
}
