import { createEffect, createMemo, createSignal, onCleanup } from "solid-js";

import { apiFetch } from "@/lib/api";
import {
  filterSkillOptions, getSkillQuery, insertSkillSuggestion, insertWorkspaceCommandSuggestion,
  type SkillOption, type SlashSuggestion, type WorkspaceCommandOption,
} from "@/lib/skillSuggestions";
import type { WorkspaceBinding, WorkspaceRef } from "@/types";

export function useSkillSuggestions(props: {
  prompt: string;
  workspace?: WorkspaceRef | null;
  workspaceBinding?: WorkspaceBinding | null;
  enableWorkspaceCommands?: boolean;
  inputDisabled: boolean;
  currentThreadId: string;
  onPromptChange: (value: string) => void;
}, input: () => HTMLTextAreaElement | undefined) {
  const [focused, setFocused] = createSignal(false);
  const [selection, setSelection] = createSignal({ start: 0, end: 0 });
  const [dismissed, setDismissed] = createSignal(false);
  const [options, setOptions] = createSignal<SkillOption[]>([]);
  const [skillsLoading, setSkillsLoading] = createSignal(false);
  const [skillsError, setSkillsError] = createSignal("");
  const [commands, setCommands] = createSignal<WorkspaceCommandOption[]>([]);
  const [commandsLoading, setCommandsLoading] = createSignal(false);
  const [commandsError, setCommandsError] = createSignal("");
  const [activeIndex, setActiveIndex] = createSignal(0);
  const workspaceKey = createMemo(() => {
    const binding = props.workspaceBinding;
    return JSON.stringify(binding?.project_id ? binding : props.workspace ?? null);
  });
  const query = createMemo(() => getSkillQuery(props.prompt, selection().start, selection().end));
  const open = createMemo(() => focused() && !props.inputDisabled && !dismissed() && query() !== null);
  const showWorkspaceCommands = createMemo(() => props.enableWorkspaceCommands !== false &&
    Boolean(query()?.workspaceCommands) && (workspaceKey() !== "null" || Boolean(props.currentThreadId)));
  const loading = () => skillsLoading() || (showWorkspaceCommands() && commandsLoading());
  const error = () => skillsError() || (showWorkspaceCommands() ? commandsError() : "");
  const matches = createMemo<SlashSuggestion[]>(() => {
    const currentQuery = query();
    if (!currentQuery) return [];
    const skills = filterSkillOptions(options(), currentQuery).map((item) => ({ ...item, kind: "skill" as const }));
    if (!showWorkspaceCommands()) return skills;
    const search = currentQuery.search;
    const workspaceCommands = commands().filter((item) => `${item.name} ${item.description}`.toLowerCase().includes(search))
      .map((item) => ({ ...item, kind: "command" as const }));
    if (!search) return [...skills, ...workspaceCommands];
    return [...workspaceCommands, ...skills].sort((a, b) =>
      Number(b.name.toLowerCase() === search) - Number(a.name.toLowerCase() === search) ||
      Number(b.name.toLowerCase().startsWith(search)) - Number(a.name.toLowerCase().startsWith(search)) ||
      a.name.localeCompare(b.name));
  });

  function workspaceParams() {
    const params = new URLSearchParams();
    const workspace = workspaceKey();
    if (workspace !== "null") params.set("workspace", workspace);
    if (props.currentThreadId) params.set("thread_id", props.currentThreadId);
    return params;
  }

  createEffect(() => {
    props.currentThreadId;
    workspaceKey();
    setDismissed(true);
  });

  createEffect(() => {
    if (!open()) return;
    const controller = new AbortController();
    setOptions([]);
    setSkillsError("");
    setSkillsLoading(true);
    const params = workspaceParams();
    params.set("effective", "true");
    void apiFetch<{ packages: SkillOption[] }>(`/dashboard-api/skill-packages?${params}`, { signal: controller.signal, cache: "no-store" })
      .then((response) => {
        if (!controller.signal.aborted) setOptions(response.packages);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setSkillsError(err instanceof Error ? err.message : "Failed to load skills");
      })
      .finally(() => {
        if (!controller.signal.aborted) setSkillsLoading(false);
      });
    onCleanup(() => controller.abort());
  });

  createEffect(() => {
    if (!open() || !showWorkspaceCommands()) return;
    const controller = new AbortController();
    setCommands([]);
    setCommandsError("");
    setCommandsLoading(true);
    void apiFetch<{ commands: WorkspaceCommandOption[] }>(`/dashboard-api/workspace/commands?${workspaceParams()}`, { signal: controller.signal, cache: "no-store" })
      .then((response) => {
        if (!controller.signal.aborted) setCommands(response.commands ?? []);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setCommandsError(err instanceof Error ? err.message : "Failed to load workspace commands");
      })
      .finally(() => {
        if (!controller.signal.aborted) setCommandsLoading(false);
      });
    onCleanup(() => controller.abort());
  });

  createEffect(() => {
    query();
    options();
    commands();
    setActiveIndex(0);
  });

  createEffect(() => {
    if (!open()) return;
    const index = activeIndex();
    document.getElementById(`chat-skill-option-${index}`)?.scrollIntoView({ block: "nearest" });
  });

  const syncSelection = (resetDismissal = false) => {
    const textarea = input();
    if (!textarea) return;
    setFocused(document.activeElement === textarea);
    setSelection((current) => current.start === textarea.selectionStart && current.end === textarea.selectionEnd
      ? current
      : { start: textarea.selectionStart, end: textarea.selectionEnd });
    if (resetDismissal) setDismissed(false);
  };

  const select = (item: SlashSuggestion) => {
    const currentQuery = query();
    if (!currentQuery || !open()) return;
    const insert = item.kind === "command" ? insertWorkspaceCommandSuggestion : insertSkillSuggestion;
    const result = insert(props.prompt, currentQuery, item.name);
    setDismissed(true);
    props.onPromptChange(result.prompt);
    input()?.focus();
    input()?.setSelectionRange(result.caret, result.caret);
    syncSelection();
  };

  const handleKeyDown = (event: KeyboardEvent) => {
    if (!open() || event.isComposing || event.keyCode === 229) return false;
    if (event.key === "Escape") {
      event.preventDefault();
      setDismissed(true);
      return true;
    }
    if ((event.key === "ArrowDown" || event.key === "ArrowUp") && matches().length) {
      event.preventDefault();
      setActiveIndex((index) => (index + (event.key === "ArrowDown" ? 1 : -1) + matches().length) % matches().length);
      return true;
    }
    if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey) {
      const item = matches()[activeIndex()];
      if (item) {
        event.preventDefault();
        select(item);
        return true;
      }
      if (event.key === "Enter" && loading()) {
        event.preventDefault();
        return true;
      }
    }
    return false;
  };

  return { open, matches, loading, error, showWorkspaceCommands, activeIndex, setActiveIndex, select, syncSelection, handleKeyDown, setFocused };
}
