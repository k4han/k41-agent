import { Show } from "solid-js";
import { Sparkles } from "lucide-solid";
import { Button } from "@/components/Button";
import { openUpdateDialog, versionInfo } from "@/lib/versionStore";

export function availableUpdateTitle() {
  const info = versionInfo();
  return info?.has_update ? `Update available: v${info.latest_version}` : undefined;
}

export function VersionButton() {
  const info = versionInfo;
  return (
    <Button
      class="brand-subtitle brand-version-btn"
      variant="ghost"
      size="sm"
      classList={{ "has-update": info()?.has_update }}
      onClick={openUpdateDialog}
      title={availableUpdateTitle() ?? `Version v${info()?.current_version || ""}`}
    >
      <span>v{info()?.current_version || "..."}</span>
      <Show when={info()?.has_update}>
        <span class="brand-update-badge">
          <Sparkles size={11} aria-hidden="true" />
          <span>Update: v{info()?.latest_version}</span>
        </span>
      </Show>
    </Button>
  );
}
