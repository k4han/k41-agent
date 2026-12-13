import { Markdown } from "@/components/Markdown";

/** Render Markdown content using the dashboard renderer and formatting. */
export default function MarkdownExample() {
  return <Markdown text={"### Workspace notes\n\n- Review the **execution settings**.\n- Save changes before starting the next run."} />;
}
