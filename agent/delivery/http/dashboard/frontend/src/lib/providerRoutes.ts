export type ProviderTab = "llm" | "pools" | "web" | "workspace" | "decision";
export type ProviderConnectionKind = "llm" | "decision" | "web";
export type ProviderSection = "connections" | "web" | "catalog" | "pools" | "defaults" | "workspace";

export function currentConnectionKind(path: string, search: string): ProviderConnectionKind | undefined {
  for (const kind of ["llm", "decision", "web"] as const) {
    if (path.startsWith(`/settings/providers/${kind}/`)) return kind;
  }
  const query = new URLSearchParams(search);
  if (query.get("tab") === "web") return "web";
  const kind = query.get("kind") || query.get("tab");
  return kind === "llm" || kind === "decision" || kind === "web" ? kind : undefined;
}

export function currentProviderSection(path: string, search: string): ProviderSection {
  if (path.startsWith("/settings/providers/workspace/")) return "workspace";
  if (path.startsWith("/settings/providers/web/")) return "web";
  if (/^\/settings\/providers\/(llm|decision)\//.test(path)) return "connections";
  const query = new URLSearchParams(search);
  const tab = query.get("tab");
  if (tab === "web") return "web";
  if (query.has("new")) return "catalog";
  return tab === "catalog" || tab === "pools" || tab === "defaults" || tab === "workspace" ? tab : "connections";
}

export function currentProviderTab(path: string, search: string): ProviderTab {
  for (const tab of ["llm", "pools", "web", "workspace", "decision"] as const) {
    if (path.startsWith(`/settings/providers/${tab}/`) || path === `/settings/providers/${tab}`) return tab;
  }
  const tab = new URLSearchParams(search).get("tab");
  return tab === "pools" || tab === "web" || tab === "workspace" || tab === "decision" ? tab : "llm";
}

export function connectionReturnTo(path: string): string {
  return /^\/settings\/(tools|agents(?:\/[A-Za-z0-9_-]+)?)$/.test(path)
    ? path : "/settings/providers?tab=web";
}

export function providerCreateReturnTo(search: string): string {
  const query = new URLSearchParams(search);
  const returnTo = query.get("returnTo") || "";
  if (returnTo && connectionReturnTo(returnTo) === returnTo) return returnTo;
  if (query.get("tab") === "web") return "/settings/providers?tab=web";
  const kind = currentConnectionKind("/settings/providers", search) || "llm";
  return `/settings/providers?tab=catalog&kind=${kind}`;
}
