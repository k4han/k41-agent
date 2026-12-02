export type ModelProfileDraft = {
  context_window?: number | string;
  reasoning_effort_levels?: string[];
  reasoning_effort_default?: string | null;
};

export function isModelProfilesKey(key: string): boolean {
  return key.startsWith("llm.providers.") && key.endsWith(".model_profiles");
}

export function readModelProfiles(value: unknown): Record<string, ModelProfileDraft> {
  try {
    const profiles = typeof value === "string" ? JSON.parse(value) : value;
    if (profiles && typeof profiles === "object" && !Array.isArray(profiles)) return profiles;
  } catch {
    return {};
  }
  return {};
}

export function isContextWindow(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

export function hasInvalidContextWindow(value: unknown): boolean {
  return Object.values(readModelProfiles(value)).some(
    (profile) => profile?.context_window !== undefined && !isContextWindow(profile.context_window),
  );
}
