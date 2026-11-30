import { useBeforeLeave } from "@solidjs/router";
import { createEffect, onCleanup, onMount } from "solid-js";

export interface UnsavedChangesOptions {
  message?: string;
  onDirtyChange?: (dirty: boolean) => void;
}

export function useUnsavedChanges(
  isDirty: () => boolean,
  discard?: () => void,
  options?: UnsavedChangesOptions,
) {
  const message = options?.message ?? "You have unsaved changes. Discard them and leave this page?";
  const onDirtyChange = options?.onDirtyChange;
  if (onDirtyChange) {
    createEffect(() => onDirtyChange(isDirty()));
    onCleanup(() => onDirtyChange(false));
  }

  useBeforeLeave((event) => {
    if (!isDirty() || event.defaultPrevented) return;
    if (window.confirm(message)) {
      discard?.();
    } else {
      event.preventDefault();
    }
  });

  const beforeUnload = (event: BeforeUnloadEvent) => {
    if (isDirty()) {
      event.preventDefault();
      event.returnValue = "";
    }
  };

  onMount(() => window.addEventListener("beforeunload", beforeUnload));
  onCleanup(() => window.removeEventListener("beforeunload", beforeUnload));
}
