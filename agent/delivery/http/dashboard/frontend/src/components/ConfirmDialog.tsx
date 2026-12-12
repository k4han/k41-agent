import { JSX, Show } from "solid-js";
import { Info, TriangleAlert } from "lucide-solid";
import { Button } from "@/components/Button";
import { Dialog, type DialogSize, type DialogVariant } from "@/components/Dialog";

export interface ConfirmDialogProps {
  open: boolean;
  title: string;
  message: string | JSX.Element;
  description?: string | JSX.Element;
  confirmLabel?: string;
  cancelLabel?: string;
  variant?: Extract<DialogVariant, "danger" | "warning" | "primary">;
  size?: DialogSize;
  iconSize?: number;
  icon?: JSX.Element;
  loading?: boolean;
  onClose: () => void;
  onConfirm: () => void;
}

export function ConfirmDialog(props: ConfirmDialogProps) {
  const variant = () => props.variant ?? "danger";
  const label = () => props.confirmLabel || "Confirm";
  const cancel = () => props.cancelLabel || "Cancel";

  return (
    <Dialog
      open={props.open}
      title={props.title}
      subtitle={props.description}
      size={props.size || "sm"}
      icon={props.icon ?? (variant() === "primary" ? <Info size={17} /> : <TriangleAlert size={17} />)}
      iconSize={props.iconSize}
      variant={variant()}
      onClose={props.onClose}
      footer={
        <div class="row-wrap" style={{ "justify-content": "flex-end", gap: "10px", width: "100%" }}>
          <Button disabled={props.loading} onClick={props.onClose}>
            {cancel()}
          </Button>
          <Button
            variant={variant()}
            iconSize={props.iconSize ?? 14}
            icon={variant() === "danger" ? <TriangleAlert size={14} /> : undefined}
            loading={props.loading}
            loadingText="Processing..."
            onClick={props.onConfirm}
          >
            {label()}
          </Button>
        </div>
      }
    >
      <div class="confirm-dialog-content">
        <Show when={typeof props.message === "string"} fallback={props.message}>
          <p class="confirm-dialog-message">{props.message as string}</p>
        </Show>
      </div>
    </Dialog>
  );
}

