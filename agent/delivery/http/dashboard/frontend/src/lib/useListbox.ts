import { createEffect, createSignal, type Accessor } from "solid-js";

import { useDismiss } from "@/lib/useDismiss";
import { useFloatingMenu } from "@/lib/useFloatingMenu";

export function useListboxNav(root: Accessor<HTMLElement | undefined>, selector: string) {
  const items = () => Array.from(root()?.querySelectorAll<HTMLElement>(selector) ?? []);
  const focusEdge = (last = false) => (last ? items().at(-1) : items()[0])?.focus();
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      focusEdge(event.key === "End");
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const options = items();
      if (!options.length) return;
      const index = options.indexOf(document.activeElement as HTMLElement);
      const delta = event.key === "ArrowDown" ? 1 : -1;
      const next = index === -1
        ? (delta > 0 ? 0 : options.length - 1)
        : (index + delta + options.length) % options.length;
      options[next].focus();
    }
  };
  return { focusEdge, onKeyDown };
}

export function useListbox(options: Omit<Parameters<typeof useFloatingMenu>[0], "open"> & {
  root: Accessor<HTMLElement | undefined>;
  menu: Accessor<HTMLElement | undefined>;
  trigger: Accessor<HTMLButtonElement | undefined>;
  disabled: Accessor<boolean | undefined>;
  onOpen?: () => void;
}) {
  const [open, setOpen] = createSignal(false);
  const { style } = useFloatingMenu({ ...options, open });
  const navigation = useListboxNav(options.menu, '[role="option"]:not(:disabled)');
  const close = (restoreFocus = false) => {
    setOpen(false);
    if (restoreFocus) options.trigger()?.focus({ preventScroll: true });
  };
  const show = (focus?: "first" | "last") => {
    if (options.disabled()) return;
    if (!open()) {
      setOpen(true);
      options.onOpen?.();
    }
    if (focus) queueMicrotask(() => {
      if (open()) navigation.focusEdge(focus === "last");
    });
  };
  const toggle = () => {
    if (open()) close();
    else show();
  };

  createEffect(() => {
    if (options.disabled()) close();
  });
  useDismiss({
    open,
    refs: [options.root, options.menu],
    onDismiss: (reason) => close(reason === "escape"),
  });

  const onTriggerKeyDown = (event: KeyboardEvent) => {
    if (options.disabled()) return;
    if (["ArrowDown", "ArrowUp", "Enter", " "].includes(event.key)) {
      event.preventDefault();
      if ((event.key === "Enter" || event.key === " ") && open()) close();
      else show(event.key === "ArrowUp" ? "last" : "first");
    } else if (event.key === "Tab") {
      close();
    }
  };
  const onMenuKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Tab") {
      close(true);
    } else {
      navigation.onKeyDown(event);
    }
  };

  return { open, style, close, toggle, onTriggerKeyDown, onMenuKeyDown };
}

export function filterListboxOptions<T>(items: T[], query: string, searchText: (item: T) => string[]) {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return items;
  return items.filter((item) => searchText(item).some((text) => text.toLowerCase().includes(normalized)));
}
