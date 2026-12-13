import { StatusIndicator } from "@/components/StatusIndicator";
import "@/styles/routes/chat.css";

/** Announce an in-progress status with animated dots. */
export default function StatusIndicatorExample() {
  return <StatusIndicator text="Preparing workspace" />;
}
