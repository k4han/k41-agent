import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { Bot, Plus, Terminal as TerminalIcon, X } from "lucide-solid";
import { createEffect, createMemo, createSignal, For, on, onCleanup, Show } from "solid-js";

import { terminalApi, terminalViewerUrl, type TerminalSession, type useWorkspaceTerminals } from "@/lib/terminals";
import "@xterm/xterm/css/xterm.css";
import "@/styles/routes/workspace-terminal.css";
import { Button } from "@/components/Button";

const FRAME_LIMIT = 16 * 1024;
const BUFFER_LIMIT = 1024 * 1024;
const CONNECT_TIMEOUT_MS = 12_000;
const RECONNECT_DELAYS = [500, 1_000, 2_000];
const encoder = new TextEncoder();

type ViewerMessage = {
  type: "ready" | "replay_done" | "status" | "error";
  session?: TerminalSession;
  command?: string | null;
  history_truncated?: boolean;
  message?: string;
};

function statusText(session: TerminalSession): string {
  if (session.status === "running") return session.writable ? "Running" : "Running · Read-only";
  if (session.status === "cancelled") return "Stopped";
  if (session.status === "timeout") return "Timed out";
  if (session.exit_code !== null) return `Exited with code ${session.exit_code}`;
  return session.status === "error" ? "Failed" : "Exited";
}

function TerminalViewer(props: {
  scope: string;
  session: TerminalSession;
  onSessionChange: (session: TerminalSession) => void;
}) {
  const [attempt, setAttempt] = createSignal(0);
  const [connection, setConnection] = createSignal<"connecting" | "connected" | "closed">("connecting");
  const [error, setError] = createSignal("");
  const [historyTruncated, setHistoryTruncated] = createSignal(false);
  const [command, setCommand] = createSignal<string | null>();
  const [input, setInput] = createSignal("");
  let screen!: HTMLDivElement;
  let socket: WebSocket | undefined;
  let retries = 0;

  const writable = () => connection() === "connected" && props.session.status === "running" && props.session.writable;
  const sendInput = (data: Uint8Array<ArrayBuffer>) => {
    if (!writable() || socket?.readyState !== WebSocket.OPEN) return false;
    if (data.length + socket.bufferedAmount > BUFFER_LIMIT) {
      setError("Terminal input exceeds the connection buffer.");
      return false;
    }
    // Keep UTF-8 characters whole at frame boundaries.
    for (let start = 0; start < data.length;) {
      let end = Math.min(data.length, start + FRAME_LIMIT);
      while (end < data.length && end > start + FRAME_LIMIT - 4 && (data[end] & 0xc0) === 0x80) end -= 1;
      socket.send(data.subarray(start, end));
      start = end;
    }
    setError("");
    return true;
  };

  createEffect(on(attempt, () => {
    const controller = new AbortController();
    const mode = props.session.mode;
    const terminal = new Terminal({
      convertEol: mode === "pipe",
      cursorBlink: mode === "pty",
      disableStdin: true,
      // xterm measures glyphs in OffscreenCanvas, which cannot resolve CSS variables.
      fontFamily: "monospace",
      scrollback: 2_000,
      theme: { background: "#13151a", foreground: "#e6e8ed", cursor: "#e6e8ed", selectionBackground: "#425781" },
    });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.open(screen);
    setConnection("connecting");
    setError("");
    setHistoryTruncated(false);

    let timeout: number | undefined;
    let reconnect: number | undefined;
    let resizeFrame: number | undefined;
    let sentSize = "";
    let pendingOutput = 0;
    let mayReconnect = true;
    const measure = () => {
      if (!screen.clientWidth || !screen.clientHeight) return;
      const size = fit.proposeDimensions();
      if (!size || !Number.isFinite(size.cols) || !Number.isFinite(size.rows)) return;
      const cols = Math.min(500, Math.max(2, size.cols));
      const rows = Math.min(500, Math.max(2, size.rows));
      if (cols !== terminal.cols || rows !== terminal.rows) terminal.resize(cols, rows);
      const key = `${cols}:${rows}`;
      if (mode === "pty" && writable() && socket?.readyState === WebSocket.OPEN && sentSize !== key) {
        socket.send(JSON.stringify({ type: "resize", cols, rows }));
        sentSize = key;
      }
    };
    const resize = new ResizeObserver(() => {
      if (resizeFrame !== undefined) return;
      resizeFrame = window.requestAnimationFrame(() => {
        resizeFrame = undefined;
        measure();
      });
    });
    resize.observe(screen);
    measure();
    terminal.onData((data) => { if (mode === "pty") sendInput(encoder.encode(data)); });
    terminal.onBinary((data) => {
      if (mode === "pty") sendInput(Uint8Array.from(data, (character) => character.charCodeAt(0)));
    });

    const connect = async () => {
      try {
        const { ticket } = await terminalApi.ticket(props.scope, props.session.id, controller.signal);
        if (controller.signal.aborted) return;
        const connectionSocket = new WebSocket(terminalViewerUrl());
        socket = connectionSocket;
        connectionSocket.binaryType = "arraybuffer";
        timeout = window.setTimeout(() => {
          setError("The terminal connection timed out.");
          connectionSocket.close();
        }, CONNECT_TIMEOUT_MS);
        connectionSocket.onopen = () => connectionSocket.send(JSON.stringify({ ticket }));
        connectionSocket.onmessage = ({ data }) => {
          if (data instanceof ArrayBuffer) {
            pendingOutput += data.byteLength;
            if (pendingOutput > BUFFER_LIMIT) {
              setError("Terminal output exceeded the connection buffer. Reconnect to see recent output.");
              mayReconnect = false;
              connectionSocket.close();
              return;
            }
            terminal.write(new Uint8Array(data), () => { pendingOutput -= data.byteLength; });
            return;
          }
          let message: ViewerMessage;
          try {
            message = JSON.parse(data) as ViewerMessage;
          } catch {
            return;
          }
          if (message.session?.id === props.session.id) props.onSessionChange(message.session);
          if (message.type === "ready") {
            setCommand(message.command);
            setHistoryTruncated(Boolean(message.history_truncated));
          }
          if (message.type === "error") setError(message.message || "The terminal could not complete the request.");
          if (message.type !== "replay_done") return;
          window.clearTimeout(timeout);
          // xterm parses writes asynchronously. Replies to replayed VT queries must never reach the process.
          terminal.write("", () => {
            if (controller.signal.aborted || connectionSocket.readyState !== WebSocket.OPEN) return;
            setConnection("connected");
            terminal.options.disableStdin = mode !== "pty" || !writable();
            measure();
          });
        };
        connectionSocket.onclose = ({ code }) => {
          window.clearTimeout(timeout);
          terminal.options.disableStdin = true;
          setConnection("closed");
          if (props.session.status !== "running") return;
          if (mayReconnect && code !== 1008 && retries < RECONNECT_DELAYS.length) {
            reconnect = window.setTimeout(() => setAttempt((value) => value + 1), RECONNECT_DELAYS[retries++]);
          } else {
            setError((message) => message || "The terminal connection closed.");
          }
        };
      } catch (cause) {
        if (!controller.signal.aborted) {
          setConnection("closed");
          setError(cause instanceof Error ? cause.message : "Could not connect to the terminal.");
        }
      }
    };

    void connect();
    onCleanup(() => {
      controller.abort();
      window.clearTimeout(timeout);
      window.clearTimeout(reconnect);
      if (resizeFrame !== undefined) window.cancelAnimationFrame(resizeFrame);
      resize.disconnect();
      if (socket) {
        socket.onopen = socket.onmessage = socket.onclose = null;
        socket.close();
        socket = undefined;
      }
      terminal.dispose();
    });
  }));

  return (
    <div class="workspace-terminal-view" data-remote-keyboard="terminal">
      <Show when={command()}>
        {(text) => (
          <figure class="workspace-terminal-command">
            <figcaption>Command</figcaption>
            <pre aria-label="Command" tabIndex={0}><code>{text()}</code></pre>
          </figure>
        )}
      </Show>
      <Show when={error()}><p class="workspace-terminal-error" role="alert">{error()}</p></Show>
      <Show when={historyTruncated()}><p class="workspace-terminal-notice">Showing recent output. Earlier output was truncated.</p></Show>
      <Show when={connection() === "connecting"}>
        <p class="workspace-terminal-notice" role="status">Connecting to terminal…</p>
      </Show>
      <Show when={connection() === "closed" && (props.session.status === "running" || error())}>
        <div class="workspace-terminal-reconnect">
          <Button type="button"  size="sm" onClick={() => { retries = 0; setAttempt((value) => value + 1); }}>Reconnect</Button>
        </div>
      </Show>
      <div class="workspace-terminal-screen" aria-label="Terminal output" ref={screen} />
      <Show when={props.session.mode === "pipe" && writable()}>
        <form class="workspace-terminal-input" onSubmit={(event) => {
          event.preventDefault();
          const data = encoder.encode(`${input()}\n`);
          if (data.length > FRAME_LIMIT) setError("Standard input is limited to 16 KiB per line.");
          else if (sendInput(data)) setInput("");
        }}>
          <input type="text" aria-label="Standard input" placeholder="Send standard input" autocomplete="off"
            spellcheck={false} value={input()} onInput={(event) => setInput(event.currentTarget.value)} />
          <Button size="sm" type="submit">Send</Button>
        </form>
      </Show>
    </div>
  );
}

export default function WorkspaceTerminal(props: {
  scope: string;
  active: boolean;
  terminals: ReturnType<typeof useWorkspaceTerminals>;
}) {
  const [selected, setSelected] = createSignal("");
  const [pending, setPending] = createSignal(false);
  const [error, setError] = createSignal("");
  const request = new AbortController();
  onCleanup(() => request.abort());
  const sessions = () => props.terminals.data()?.sessions ?? [];
  const session = (id: string) => sessions().find((entry) => entry.id === id);
  const sessionTitle = (entry: TerminalSession) =>
    sessions().some((other) => other.id !== entry.id && other.title === entry.title)
      ? `${entry.title} · ${entry.id.slice(0, 6)}`
      : entry.title;
  const activeSession = createMemo(() => session(selected()) ?? sessions()[0]);
  const supported = () => props.terminals.data()?.supported;

  const perform = async (action: () => Promise<void>) => {
    if (pending()) return;
    setPending(true);
    setError("");
    try {
      await action();
    } catch (cause) {
      if (!request.signal.aborted) setError(cause instanceof Error ? cause.message : "Terminal operation failed.");
    } finally {
      if (!request.signal.aborted) {
        setPending(false);
        void props.terminals.refresh();
      }
    }
  };

  const start = () => void perform(async () => {
    const opened = await terminalApi.start(props.scope, request.signal);
    if (request.signal.aborted) return;
    props.terminals.update(props.scope, opened);
    setSelected(opened.id);
  });
  const close = (entry: TerminalSession) => void perform(async () => {
    if (entry.status === "running" && entry.writable) await terminalApi.stop(props.scope, entry.id, request.signal);
    if (!request.signal.aborted) props.terminals.dismiss(entry.id);
  });

  return (
    <div class="workspace-terminal">
      <div class="workspace-terminal-toolbar">
        <Show when={activeSession()}>
          <div class="workspace-terminal-sessions" aria-label="Terminal sessions" role="group">
            <For each={sessions().map((entry) => entry.id)}>{(id) => {
              const entry = () => session(id)!;
              const title = () => sessionTitle(entry());
              const isAgent = () => entry().source === "agent";
              const details = () => `${isAgent() ? "Agent" : "You"} · ${statusText(entry())}`;
              const active = () => activeSession()?.id === id;
              return (
                <div class="workspace-terminal-tab" classList={{ active: active() }}>
                  <button type="button" class="workspace-terminal-tab-select"
                    classList={{ "is-running": entry().status === "running" && entry().writable }}
                    aria-pressed={active()} aria-label={`${title()}, ${details()}`} title={`${title()} · ${details()}\n${entry().cwd}`}
                    onClick={() => setSelected(id)}>
                    {isAgent() ? <Bot size={14} aria-hidden="true" /> : <TerminalIcon size={14} aria-hidden="true" />}
                    <span>{title()}</span>
                  </button>
                  <button type="button" class="workspace-icon-btn workspace-terminal-tab-close"
                    title={`Close ${title()}`} aria-label={`Close ${title()}`} disabled={pending()} onClick={() => close(entry())}>
                    <X size={14} aria-hidden="true" />
                  </button>
                </div>
              );
            }}</For>
          </div>
        </Show>
        <button type="button" class="workspace-icon-btn workspace-terminal-add" aria-label="New terminal" title="New terminal"
          disabled={!supported() || pending()} onClick={start}>
          <Plus size={16} aria-hidden="true" />
        </button>
      </div>
      <Show when={error() || props.terminals.error()}><p class="workspace-terminal-error" role="alert">{error() || props.terminals.error()}</p></Show>
      <Show when={props.terminals.error()}>
        <div class="workspace-terminal-reconnect">
          <Button type="button"  size="sm" onClick={() => void props.terminals.refresh()}>Retry</Button>
        </div>
      </Show>
      <Show when={supported() === undefined && !props.terminals.error()}>
        <p class="workspace-terminal-notice" role="status">Loading terminals…</p>
      </Show>
      <Show when={supported() === false}>
        <p class="workspace-terminal-notice">Terminal is unavailable for this workspace backend.</p>
      </Show>
      <Show when={supported() && !activeSession()}>
        <p class="workspace-terminal-notice">No terminals in this workspace.</p>
      </Show>
      <Show when={props.active && activeSession()?.id} keyed>{(id) => (
        <TerminalViewer scope={props.scope} session={session(id)!} onSessionChange={(next) => props.terminals.update(props.scope, next)} />
      )}</Show>
    </div>
  );
}
