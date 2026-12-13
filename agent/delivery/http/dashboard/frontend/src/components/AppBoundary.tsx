import { ErrorBoundary, Suspense, type ParentProps } from "solid-js";

import { Button } from "@/components/Button";
import { ErrorPanel, LoadingPanel } from "@/components/State";
import { KeyboardShortcutsProvider } from "@/components/KeyboardShortcutsProvider";

export function AppBoundary(props: ParentProps) {
  return (
    <ErrorBoundary fallback={(error, reset) => (
      <div class="content" role="alert">
        <ErrorPanel
          message={error instanceof Error ? error.message : "The page could not be loaded."}
          onRetry={reset}
        />
        <Button type="button" onClick={() => window.location.reload()}>
          Reload page
        </Button>
      </div>
    )}>
      <KeyboardShortcutsProvider>
        <Suspense fallback={<div class="content" role="status" aria-live="polite"><LoadingPanel /></div>}>
          {props.children}
        </Suspense>
      </KeyboardShortcutsProvider>
    </ErrorBoundary>
  );
}
