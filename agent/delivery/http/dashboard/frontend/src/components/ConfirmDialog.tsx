import { createEffect, createSignal, JSX, Show } from "solid-js";
import { Info, TriangleAlert } from "lucide-solid";
import { Button } from "@/components/Button";
import { Dialog, type DialogSize, type DialogVariant } from "@/components/Dialog";

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  message?: JSX.Element;
  description?: string | JSX.Element;
  confirmLabel?: string;
  cancelLabel?: string;
  variant?: Extract<DialogVariant, "danger" | "warning" | "primary">;
  size?: DialogSize;
  iconSize?: number;
  icon?: JSX.Element;
  loading?: boolean;
  loadingText?: string;
  requireTypedText?: string;
  children?: JSX.Element;
  onClose: () => void;
  onConfirm: () => void;
}

export function ConfirmDialog(props: ConfirmDialogProps) {
  const variant = () => props.variant ?? "danger";
  const label = () => props.confirmLabel || "Confirm";
  const cancel = () => props.cancelLabel || "Cancel";
  const [typed, setTyped] = createSignal("");
  createEffect(() => {
    void props.requireTypedText;
    if (props.open) setTyped("");
  });
  const matches = () => props.requireTypedText === undefined || typed().trim() === props.requireTypedText;
  const close = () => {
    if (props.requireTypedText === undefined || !props.loading) props.onClose();
  };
  const confirm = () => {
    if (matches() && !props.loading) props.onConfirm();
  };

  return (
    <Dialog
      open={props.open}
      title={props.title}
      subtitle={props.description}
      size={props.size || "sm"}
      icon={props.icon ?? (variant() === "primary" ? <Info size={17} /> : <TriangleAlert size={17} />)}
      iconSize={props.iconSize}
      variant={variant()}
      onClose={close}
      footer={
        <>
          <Button disabled={props.loading} onClick={close}>
            {cancel()}
          </Button>
          <Button
            variant={variant()}
            iconSize={props.iconSize ?? 14}
            icon={variant() === "danger" && props.requireTypedText === undefined ? <TriangleAlert size={14} /> : undefined}
            disabled={!matches()}
            loading={props.loading}
            loadingText={props.loadingText ?? (props.requireTypedText === undefined ? "Processing..." : "Working…")}
            onClick={confirm}
          >
            {label()}
          </Button>
        </>
      }
    >
      <div class="confirm-dialog-content">
        <Show when={typeof props.message === "string"} fallback={props.message}>
          <p class="confirm-dialog-message">{props.message as string}</p>
        </Show>
        {props.children}
        <Show when={props.requireTypedText !== undefined}>
          <label class="confirm-dialog-typed">
            <span>Type <code>{props.requireTypedText}</code> to confirm.</span>
            <input
              class="input"
              type="text"
              value={typed()}
              autocomplete="off"
              spellcheck={false}
              aria-label="Confirmation"
              onInput={(event) => setTyped(event.currentTarget.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.isComposing) confirm();
              }}
            />
          </label>
        </Show>
      </div>
    </Dialog>
  );
}

