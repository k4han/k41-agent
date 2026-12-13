import { CopyButton } from "@/components/CopyButton";
import { ToastProvider } from "@/components/Toast";

/** Copy a value to the clipboard and give feedback when the operation completes. */
export default function CopyButtonExample() {
  return (
    <ToastProvider>
      <CopyButton value="workspace-demo" showIcon successMessage="Workspace ID copied">
        Copy workspace ID
      </CopyButton>
    </ToastProvider>
  );
}
