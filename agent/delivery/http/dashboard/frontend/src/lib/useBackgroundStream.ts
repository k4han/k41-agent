import { clearProtocolRetries, handleProtocolEvent } from "@/lib/protocolStreamHandler";
import { batch, createSignal, onCleanup } from "solid-js";

import { API_PATHS } from "@/lib/endpoints";
import type { ThreadMessagesPayload } from "@/lib/chatThreads";
import type { AssistantIdRef, StreamCallbacks } from "@/lib/chatStreamHandler";
import type { BackgroundTaskSnapshot } from "@/lib/chatTypes";
import { CUSTOM_DOM_EVENTS } from "@/lib/eventConstants";
import type { ActiveSession, BackgroundTask } from "@/types";

export interface UseBackgroundStreamParams {
  applyThreadPayload: (payload: ThreadMessagesPayload) => void;
  streamCallbacks: StreamCallbacks;
  flushPendingMessageChunks?: (threadId: string) => void;
}

export function useBackgroundStream(params: UseBackgroundStreamParams) {
  const { applyThreadPayload, streamCallbacks, flushPendingMessageChunks } = params;

  const [backgroundTask, setBackgroundTask] = createSignal<BackgroundTask | null>(null);
  const [backgroundLive, setBackgroundLive] = createSignal(false);
  const [backgroundStreamError, setBackgroundStreamError] = createSignal("");
  const [backgroundSession, setBackgroundSession] = createSignal<ActiveSession | null>(null);

  let backgroundEventSource: EventSource | null = null;
  let backgroundEventThreadId = "";
  let backgroundProjection: AssistantIdRef | undefined;

  const finishBackgroundUpdates = () => batch(() => {
    if (backgroundProjection) clearProtocolRetries(backgroundProjection, backgroundEventThreadId);
    backgroundProjection = undefined;
    if (backgroundEventThreadId) flushPendingMessageChunks?.(backgroundEventThreadId);
    setBackgroundLive(false);
  });

  const closeBackgroundStream = () => {
    if (backgroundEventSource) {
      backgroundEventSource.close();
    }
    backgroundEventSource = null;
    finishBackgroundUpdates();
    backgroundEventThreadId = "";
    setBackgroundStreamError("");
    setBackgroundSession(null);
  };

  const applyBackgroundSnapshot = (snapshot: BackgroundTaskSnapshot) => {
    applyThreadPayload({
      ...snapshot,
      messages: snapshot.messages || [],
    });
    setBackgroundTask(snapshot.task || null);
    setBackgroundSession(snapshot.active_session || null);
  };

  const openBackgroundStream = (threadId: string) => {
    closeBackgroundStream();
    const assistantIdRef: AssistantIdRef = { id: null };
    backgroundProjection = assistantIdRef;
    const streamedRef = { received: false };
    const source = new EventSource(API_PATHS.backgroundTaskStream(threadId));
    backgroundEventSource = source;
    backgroundEventThreadId = threadId;
    setBackgroundLive(true);

    source.addEventListener("snapshot", (event) => {
      if (backgroundEventSource !== source || backgroundEventThreadId !== threadId) {
        return;
      }
      clearProtocolRetries(assistantIdRef, threadId);
      assistantIdRef.id = null;
      assistantIdRef.protocol = undefined;
      assistantIdRef.thinkingId = null;
      streamedRef.received = false;
      setBackgroundStreamError("");
      applyBackgroundSnapshot(JSON.parse(event.data) as BackgroundTaskSnapshot);
    });
    source.addEventListener("agent", (event) => {
      if (backgroundEventSource !== source || backgroundEventThreadId !== threadId) {
        return;
      }
      handleProtocolEvent(
        JSON.parse(event.data) as Record<string, unknown>,
        assistantIdRef,
        streamedRef,
        { id: threadId, message: "" },
        streamCallbacks,
      );
    });
    source.addEventListener("task", (event) => {
      if (backgroundEventSource !== source || backgroundEventThreadId !== threadId) {
        return;
      }
      const payload = JSON.parse(event.data) as { task?: BackgroundTask | null };
      setBackgroundTask(payload.task || null);
      setBackgroundStreamError("");
    });
    source.addEventListener("done", (event) => {
      if (backgroundEventSource !== source || backgroundEventThreadId !== threadId) {
        return;
      }
      const payload = JSON.parse(event.data) as { task?: BackgroundTask | null };
      setBackgroundTask(payload.task || null);
      finishBackgroundUpdates();
      source.close();
      if (backgroundEventSource === source) {
        backgroundEventSource = null;
        backgroundEventThreadId = "";
      }
      window.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.TASKS_CHANGED));
      window.dispatchEvent(new CustomEvent(CUSTOM_DOM_EVENTS.WORKSPACE_CHANGED, {
        detail: { threadId },
      }));
    });
    source.addEventListener("heartbeat", () => {
      if (backgroundEventSource === source && backgroundEventThreadId === threadId) {
        setBackgroundStreamError("");
      }
    });
    source.onerror = () => {
      if (backgroundEventSource !== source || backgroundEventThreadId !== threadId) {
        return;
      }
      setBackgroundStreamError("Live updates disconnected.");
      if (source.readyState === EventSource.CLOSED) {
        finishBackgroundUpdates();
      }
    };
  };

  onCleanup(() => {
    closeBackgroundStream();
  });

  return {
    backgroundTask,
    setBackgroundTask,
    backgroundLive,
    backgroundStreamError,
    backgroundSession,
    openBackgroundStream,
    closeBackgroundStream,
  };
}
