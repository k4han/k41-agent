import { Show } from "solid-js";

import { StatusBadge } from "@/components/StatusBadge";
import type { ActiveSession, BackgroundTask } from "@/types";

export interface ChatThreadBadgesProps {
  isBackgroundThread: boolean;
  backgroundTask: BackgroundTask | null;
  backgroundLive: boolean;
  backgroundSession: ActiveSession | null;
  activeSession: ActiveSession | null;
}

export function ChatThreadBadges(props: ChatThreadBadgesProps) {
  const visible = () =>
    Boolean(
      props.isBackgroundThread
      || props.backgroundTask
      || props.backgroundLive
      || props.backgroundSession
      || props.activeSession,
    );

  return (
    <Show when={visible()}>
      <span class="chat-thread-badges row-wrap">
        <Show when={props.isBackgroundThread}>
          <StatusBadge class="chat-thread-badge" status="background" variant="info" />
        </Show>
        <Show when={props.backgroundTask}>
          {(task) => <StatusBadge class="chat-thread-badge" status={task().status} />}
        </Show>
        <Show when={props.backgroundLive}>
          <StatusBadge class="chat-thread-badge" status="live" variant="info" />
        </Show>
        <Show when={props.backgroundSession}>
          {(session) => <StatusBadge class="chat-thread-badge" status="elapsed">{session().elapsed_display}</StatusBadge>}
        </Show>
        <Show when={props.activeSession}>
          {(session) => (
            <>
              <StatusBadge class="chat-thread-badge" status="running" />
              <StatusBadge class="chat-thread-badge" status="elapsed" title="Elapsed time">
                {session().elapsed_display}
              </StatusBadge>
            </>
          )}
        </Show>
      </span>
    </Show>
  );
}
