import type { JSX } from "solid-js";
import { ConfirmDialog } from "@/components/ConfirmDialog";

/** @deprecated Use ConfirmDialog with requireTypedText. */
export function TypedConfirmDialog(props: {
  open: boolean;
  title: string;
  expected: string;
  confirmLabel: string;
  busy?: boolean;
  children?: JSX.Element;
  onConfirm: () => void;
  onClose: () => void;
}) {
  return (
    <ConfirmDialog
      open={props.open}
      title={props.title}
      requireTypedText={props.expected}
      confirmLabel={props.confirmLabel}
      loading={props.busy}
      onConfirm={props.onConfirm}
      onClose={props.onClose}
    >
      {props.children}
    </ConfirmDialog>
  );
}
