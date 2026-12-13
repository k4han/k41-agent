import { type Accessor, JSX, Show } from "solid-js";
import { Button } from "@/components/Button";
import { StatusBadge } from "@/components/StatusBadge";

export function LoadingPanel(props: { text?: string }) {
  return (
    <div class="panel" data-state="loading">
      <div class="empty">{props.text ?? "Loading..."}</div>
    </div>
  );
}

export function ErrorPanel(props: { message: string; onRetry?: () => void }) {
  return (
    <div class="panel" data-state="error">
      <div class="panel-body stack">
        <StatusBadge status="error">Error</StatusBadge>
        <div>{props.message}</div>
        <Show when={props.onRetry}>
          <Button type="button" onClick={props.onRetry}>
            Retry
          </Button>
        </Show>
      </div>
    </div>
  );
}

export function DataGate<T>(props: {
  data: T | undefined;
  error: string;
  onRetry?: () => void;
  loadingText?: string;
  children: (data: Accessor<NonNullable<T>>) => JSX.Element;
}) {
  return (
    <>
      <Show when={props.data && props.error}>
        <ErrorPanel message={props.error} onRetry={props.onRetry} />
      </Show>
      <Show
        when={props.data}
        fallback={
          props.error ? (
            <ErrorPanel message={props.error} onRetry={props.onRetry} />
          ) : (
            <LoadingPanel text={props.loadingText} />
          )
        }
      >
        {(data) => props.children(data)}
      </Show>
    </>
  );
}
