import { createSignal } from "solid-js";
import { useSettingsData } from "@/lib/settingsData";
import type { SettingsPayload } from "@/types";

export function useSettingsList<T extends SettingsPayload = SettingsPayload>(
  ...options: Parameters<typeof useSettingsData<T>>
) {
  const settings = useSettingsData<T>(...options);
  const [search, setSearch] = createSignal("");
  const [confirmOpen, setConfirmOpen] = createSignal(false);
  const [saving, setSaving] = createSignal(false);

  const matchesSearch = (...fields: (string | undefined)[]) => {
    const term = search().trim().toLowerCase();
    return !term || fields.join(" ").toLowerCase().includes(term);
  };
  const handleSave = async () => {
    if (saving() || !settings.pendingChanges().length) return;
    setSaving(true);
    try {
      await settings.saveChanges(() => setConfirmOpen(false));
    } finally {
      setSaving(false);
    }
  };

  return { ...settings, search, setSearch, matchesSearch, confirmOpen, setConfirmOpen, saving, handleSave };
}
