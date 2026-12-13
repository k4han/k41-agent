export type Tone = "default" | "info" | "success" | "warning" | "danger" | "muted";

export function resolveTone<T extends Tone>(tone: T | "error"): T | "danger" {
  return tone === "error" ? "danger" : tone;
}
