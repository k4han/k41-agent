import "@/styles/routes/shell.css";
import "@/styles/routes/settings.css";

import { A, useLocation } from "@solidjs/router";
import {
  ArrowLeft,
  BarChart3,
  Bell,
  BookOpen,
  Bot,
  Braces,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
  CloudCog,
  Cog,
  FileText,
  KeyRound,
  Link2,
  Globe,
  Keyboard,
  Menu,
  Network,
  Palette,
  Route,
  Search,
  ServerCog,
  Users,
  Wrench,
  Workflow,
  X,
} from "lucide-solid";
import { createMemo, createSignal, For, JSX, onCleanup, onMount, Show } from "solid-js";

import { Button } from "@/components/Button";
import { CommandPaletteButton, useShortcutAction } from "@/components/KeyboardShortcutsProvider";
import { InfoTooltip } from "@/components/InfoTooltip";
import { hasOpenDialog, ignoreGlobalShortcut, SHORTCUT_SETTINGS_PATH } from "@/lib/keyboardShortcuts";
import { STORAGE_KEYS } from "@/lib/uiConstants";
import { useMobileDrawer } from "@/lib/useMobileDrawer";

type SettingsNavItem = {
  href: string;
  label: string;
  icon: () => JSX.Element;
  description?: string;
  keywords?: string;
};

type SettingsNavGroup = {
  id: string;
  label: string;
  items: SettingsNavItem[];
};

const settingsNavGroups: SettingsNavGroup[] = [
  {
    id: "general",
    label: "Preferences",
    items: [
      { href: "/settings/appearance", label: "Appearance", icon: () => <Palette size={15} />, description: "Theme & display", keywords: "theme dark light system appearance timezone display preferences terminal prompt" },
      { href: SHORTCUT_SETTINGS_PATH, label: "Keyboard Shortcuts", icon: () => <Keyboard size={15} />, description: "Customize key combinations", keywords: "keyboard keys hotkeys keybindings command palette" },
      { href: "/settings/security", label: "Security", icon: () => <KeyRound size={15} />, description: "Password & access", keywords: "security password auth credentials" },
    ],
  },
  {
    id: "workspace",
    label: "Workspace",
    items: [
      { href: "/settings/connections", label: "Connections", icon: () => <Link2 size={15} />, description: "Repos, MCP & Calendar", keywords: "repositories mcp connections github google calendar" },
      { href: "/settings/providers?tab=workspace", label: "Execution Environments", icon: () => <ServerCog size={15} />, description: "Local, Daytona, Modal, Instabox", keywords: "backends execution environments daytona modal instabox container docker runtime" },
      { href: "/settings/sandboxes", label: "Active Sandboxes", icon: () => <CloudCog size={15} />, description: "Live instances", keywords: "sandbox container live instances" },
    ],
  },
  {
    id: "intelligence",
    label: "Intelligence",
    items: [
      { href: "/settings/providers", label: "Providers", icon: () => <Workflow size={15} />, description: "Models, web & decisions", keywords: "llm provider model openai anthropic web search firecrawl tavily brave bing google decision cloudflare" },
      { href: "/settings/decisions", label: "Decisions & Routing", icon: () => <Route size={15} />, description: "Clef-flash & routing", keywords: "decision routing clef cloudflare model strategy cascade" },
      { href: "/settings/tools", label: "Tools", icon: () => <Wrench size={15} />, description: "Global tool config", keywords: "tool api key search image web config" },
      { href: "/settings/agents", label: "Agents", icon: () => <Users size={15} />, description: "Agent profiles", keywords: "agent persona" },
      { href: "/settings/acp", label: "ACP Agents", icon: () => <Bot size={15} />, description: "External coding agents", keywords: "acp agent client protocol antigravity gemini google external install sign in" },
      { href: "/settings/skills", label: "Skills", icon: () => <BookOpen size={15} />, description: "Reusable skills", keywords: "skill repository" },
      { href: "/settings/prompt-variables", label: "Prompt Variables", icon: () => <Braces size={15} />, description: "Template variables", keywords: "prompt variable template" },
    ],
  },
  {
    id: "integration",
    label: "Integrations",
    items: [
      { href: "/settings/channels", label: "Channels", icon: () => <Network size={15} />, description: "Telegram / Discord / Zalo", keywords: "channel telegram discord zalo messaging" },
      { href: "/settings/notifications", label: "Notifications", icon: () => <Bell size={15} />, description: "Alerts and response timeouts", keywords: "notifications timeout telegram discord zalo" },
    ],
  },
  {
    id: "system",
    label: "System",
    items: [
      { href: "/settings/logs", label: "Logs", icon: () => <FileText size={15} />, description: "Server, tray & updater output", keywords: "logs logging output debug errors server tray updater" },
      { href: "/settings/browser", label: "Browser", icon: () => <Globe size={15} />, description: "Login profiles, defaults & browser setup", keywords: "browser chrome chromium install automation executable login profiles default" },
      { href: "/settings/config", label: "Server Runtime", icon: () => <Cog size={15} />, description: "Host, port, DB & bootstrap", keywords: "bootstrap config env runtime server database host port" },
    ],
  },
  {
    id: "insights",
    label: "Insights",
    items: [
      { href: "/settings/usage", label: "Usage", icon: () => <BarChart3 size={15} />, description: "Token & cost", keywords: "usage analytics token cost" },
    ],
  },
];

type BreadcrumbSegment = {
  label: string;
  href?: string;
};

const SETTINGS_AUTO_COLLAPSE_BREAKPOINT = 1024;
const SETTINGS_AUTO_COLLAPSE_QUERY = `(max-width: ${SETTINGS_AUTO_COLLAPSE_BREAKPOINT}px)`;
let settingsNavScrollTop = 0;

export function SettingsLayout(props: {
  title: string;
  description?: string;
  actions?: JSX.Element;
  breadcrumbLabel?: string;
  breadcrumbSegments?: BreadcrumbSegment[];
  contentWidth?: "narrow" | "medium" | "wide" | "form";
  hideHeading?: boolean;
  fillContent?: boolean;
  children: JSX.Element;
}) {
  const location = useLocation();
  const [collapsed, setCollapsed] = createSignal(false);
  const [userLocked, setUserLocked] = createSignal(false);
  const [navQuery, setNavQuery] = createSignal("");
  const {
    isMobileViewport,
    mobileDrawerOpen,
    setMobileDrawerOpen,
    closeMobileDrawer,
    handleAppLayoutClick,
    handleNavClick,
    handleKeydown,
  } = useMobileDrawer({ sidebarId: "settings-layout-sidebar" });

  let searchInputRef: HTMLInputElement | undefined;
  let settingsNavElement: HTMLDivElement | undefined;

  const isActive = (href: string) => {
    const [path, query] = href.split("?");
    if (query) {
      const searchParams = new URLSearchParams(query);
      const currentParams = new URLSearchParams(location.search);
      for (const [k, v] of searchParams.entries()) {
        if (currentParams.get(k) !== v) return false;
      }
      return location.pathname === path || location.pathname.startsWith(path + "/");
    }

    if (href === "/settings/providers") {
      const currentParams = new URLSearchParams(location.search);
      if (currentParams.get("tab") === "workspace") return false;
      if (location.pathname.startsWith("/settings/providers/workspace")) return false;
    }

    if (href === "/settings/backends" || href === "/settings/providers?tab=workspace") {
      if (location.pathname === "/settings/backends" || location.pathname.startsWith("/settings/backends/")) return true;
      if (location.pathname === "/settings/providers" && new URLSearchParams(location.search).get("tab") === "workspace") return true;
      if (location.pathname.startsWith("/settings/providers/workspace")) return true;
      return false;
    }

    return location.pathname === href || location.pathname.startsWith(href + "/");
  };

  const toggleSidebar = () => {
    if (isMobileViewport()) {
      setMobileDrawerOpen(!mobileDrawerOpen());
      return;
    }
    const next = !collapsed();
    setCollapsed(next);
    setUserLocked(true);
    window.localStorage.setItem(STORAGE_KEYS.SETTINGS_SIDEBAR_COLLAPSED, next ? "collapsed" : "expanded");
  };
  useShortcutAction("toggle-sidebar", { run: toggleSidebar });

  onMount(() => {
    if (settingsNavElement) {
      settingsNavElement.scrollTop = settingsNavScrollTop;
    }

    const saveNavScrollPosition = () => {
      if (settingsNavElement) {
        settingsNavScrollTop = settingsNavElement.scrollTop;
      }
    };
    settingsNavElement?.addEventListener("scroll", saveNavScrollPosition, { passive: true });
    onCleanup(() => {
      saveNavScrollPosition();
      settingsNavElement?.removeEventListener("scroll", saveNavScrollPosition);
    });

    const saved = window.localStorage.getItem(STORAGE_KEYS.SETTINGS_SIDEBAR_COLLAPSED);
    if (saved === "collapsed") {
      setCollapsed(true);
      setUserLocked(true);
    } else if (saved === "expanded") {
      setCollapsed(false);
      setUserLocked(true);
    } else {
      // Auto-collapse on displays <= 1024px when no explicit preference is stored
      if (typeof window !== "undefined" && window.innerWidth <= SETTINGS_AUTO_COLLAPSE_BREAKPOINT) {
        setCollapsed(true);
      }
    }

    // Responsive listener when not manually locked by user
    if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
      const mql = window.matchMedia(SETTINGS_AUTO_COLLAPSE_QUERY);
      const handleMediaChange = (event: MediaQueryListEvent) => {
        if (!userLocked()) {
          setCollapsed(event.matches);
        }
      };
      mql.addEventListener("change", handleMediaChange);
      onCleanup(() => mql.removeEventListener("change", handleMediaChange));
    }

    const onGlobalKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !hasOpenDialog()) handleKeydown(event);
      if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey
        || isMobileViewport() || ignoreGlobalShortcut(event)) return;

      event.preventDefault();
      if (collapsed()) {
        toggleSidebar();
        queueMicrotask(() => searchInputRef?.focus());
      } else {
        searchInputRef?.focus();
      }
    };
    document.addEventListener("keydown", onGlobalKey);
    onCleanup(() => document.removeEventListener("keydown", onGlobalKey));
  });

  const settingsHomeHref = "/settings/config";
  const homeHref = "/";

  const filteredGroups = createMemo<SettingsNavGroup[]>(() => {
    const query = navQuery().trim().toLowerCase();
    if (!query) return settingsNavGroups;
    return settingsNavGroups
      .map((group) => ({
        ...group,
        items: group.items.filter((item) =>
          [item.label, item.description, item.keywords, item.href]
            .join(" ")
            .toLowerCase()
            .includes(query),
        ),
      }))
      .filter((group) => group.items.length > 0);
  });

  const totalFilteredCount = createMemo(() => filteredGroups().reduce((acc, g) => acc + g.items.length, 0));

  const segments = createMemo<BreadcrumbSegment[]>(() => {
    if (props.breadcrumbSegments && props.breadcrumbSegments.length > 0) {
      return [{ label: "Settings", href: settingsHomeHref }, ...props.breadcrumbSegments];
    }
    return [
      { label: "Settings", href: settingsHomeHref },
      { label: props.breadcrumbLabel || props.title },
    ];
  });

  return (
    <div
      class={`app-layout settings-app-layout ${props.fillContent ? "settings-app-layout-fill" : ""} ${collapsed() ? "sidebar-collapsed" : ""} ${isMobileViewport() && mobileDrawerOpen() ? "app-layout--drawer-open" : ""}`}
      onClick={handleAppLayoutClick}
    >
      <aside id="settings-layout-sidebar" class="sidebar settings-sidebar" tabindex={-1}>
        <div class="brand">
          <Show
            when={!collapsed() || isMobileViewport()}
            fallback={
              <Button
                class="brand-mark brand-expand-btn"
                size="lg"
                iconOnly
                onClick={toggleSidebar}
                aria-label="Expand sidebar"
                data-shortcut-action="toggle-sidebar"
              >
                <span class="brand-expand-icon"><ChevronsRight size={14} /></span>
                <span class="brand-expand-default"><Bot size={16} /></span>
              </Button>
            }
          >
            <div class="brand-mark">
              <Bot size={16} />
            </div>
            <div class="brand-text">
              <div class="brand-title">Kai Console</div>
              <div class="brand-subtitle">Settings</div>
            </div>
            <Show
              when={isMobileViewport()}
              fallback={
                <Button
                  class="brand-collapse-btn"
                  size="lg"
                  iconOnly
                  onClick={toggleSidebar}
                  aria-label="Collapse sidebar"
                  data-shortcut-action="toggle-sidebar"
                >
                  <ChevronsLeft size={14} />
                </Button>
              }
            >
              <Button
                class="drawer-close-btn"
                size="lg"
                iconOnly
                onClick={closeMobileDrawer}
                aria-label="Close navigation"
                data-shortcut-action="toggle-sidebar"
              >
                <X size={18} />
              </Button>
            </Show>
          </Show>
        </div>
        <nav class="nav settings-nav" onClick={handleNavClick}>
          <div
            class="settings-nav-header"
            onWheel={(e) => {
              if (settingsNavElement) {
                settingsNavElement.scrollTop += e.deltaY;
              }
            }}
          >
            <A
              href={homeHref}
              class="nav-link settings-back-home"
              title="Back to home"
              aria-label="Back to home"
              data-tooltip="Back to home"
            >
              <ArrowLeft size={15} />
              <Show when={!collapsed() || isMobileViewport()}>
                <span class="nav-label">Back to home</span>
              </Show>
            </A>
            <CommandPaletteButton />

            <Show when={!collapsed() || isMobileViewport()}>
              <div class="settings-nav-search">
                <Search size={13} class="settings-nav-search-icon" />
                <input
                  ref={searchInputRef}
                  type="text"
                  class="settings-nav-search-input"
                  placeholder="Search settings… ( / )"
                  value={navQuery()}
                  aria-label="Search settings"
                  onInput={(event) => setNavQuery(event.currentTarget.value)}
                />
                <Show when={navQuery().length > 0}>
                  <button
                    type="button"
                    class="settings-nav-search-clear"
                    title="Clear search"
                    aria-label="Clear search"
                    onClick={() => setNavQuery("")}
                  >
                    <X size={12} />
                  </button>
                </Show>
              </div>
              <Show when={navQuery().trim().length > 0}>
                <div class="settings-nav-search-meta">
                  <span class="settings-nav-search-count">{totalFilteredCount()} results</span>
                  <Show when={totalFilteredCount() === 0}>
                    <span class="settings-nav-search-hint">Try “provider” or “workspace”</span>
                  </Show>
                </div>
              </Show>
            </Show>
          </div>

          <div ref={settingsNavElement} class="settings-nav-scroll">
            <div class="settings-nav-groups">
              <For each={filteredGroups()}>
                {(group) => (
                  <div class="settings-nav-group">
                    <Show when={!collapsed() || isMobileViewport()}>
                      <div class="settings-nav-group-title">{group.label}</div>
                    </Show>
                    <For each={group.items}>
                      {(item) => (
                        <A
                          href={item.href}
                          class={`nav-link ${isActive(item.href) ? "active" : ""}`}
                          title={item.description ? `${item.label} — ${item.description}` : item.label}
                          data-tooltip={item.description ? `${item.label} — ${item.description}` : item.label}
                        >
                          {item.icon()}
                          <Show when={!collapsed() || isMobileViewport()}>
                            <span class="nav-label">
                              <span class="settings-nav-label-text">{item.label}</span>
                            </span>
                          </Show>
                        </A>
                      )}
                    </For>
                  </div>
                )}
              </For>
            </div>

            <Show when={filteredGroups().length === 0}>
              <div class="settings-nav-empty">
                <Search size={16} />
                <div>No matches for “{navQuery()}”</div>
                <div class="settings-nav-empty-hint">Try a different keyword</div>
              </div>
            </Show>
          </div>
        </nav>
      </aside>
      <main class="main">
        <header class="topbar settings-topbar">
          <Show when={isMobileViewport()}>
            <Button
              class="topbar-menu-toggle"
              size="lg"
              iconOnly
              onClick={(event) => {
                event.stopPropagation();
                setMobileDrawerOpen(true);
              }}
              aria-label="Open navigation"
              data-shortcut-action="toggle-sidebar"
              aria-expanded={mobileDrawerOpen()}
              aria-controls="settings-layout-sidebar"
            >
              <Menu size={18} />
            </Button>
          </Show>
          <nav class="settings-breadcrumb" aria-label="Breadcrumb">
            <For each={segments()}>
              {(segment, index) => (
                <>
                  <Show when={index() > 0}>
                    <span class="settings-breadcrumb-separator" aria-hidden="true">
                      <ChevronRight size={12} />
                    </span>
                  </Show>
                  <Show
                    when={index() !== segments().length - 1 && segment.href}
                    fallback={
                      <span class="settings-breadcrumb-current" aria-current="page" title={segment.label}>
                        {segment.label}
                      </span>
                    }
                  >
                    <A href={segment.href!} class="settings-breadcrumb-link" title={segment.label}>
                      {segment.label}
                    </A>
                  </Show>
                </>
              )}
            </For>
          </nav>
          <div class="row-wrap settings-topbar-actions">{props.actions}</div>
        </header>
        <div class={`content settings-content settings-content-${props.contentWidth || "medium"} ${props.fillContent ? "settings-content-fill" : ""}`}>
          <Show when={!props.hideHeading}>
            <div class="settings-page-heading">
              <div class="settings-page-heading-text">
                <div class="settings-page-title-row">
                  <h1 class="page-title">{props.title}</h1>
                  <Show when={props.description}>
                    <InfoTooltip text={props.description} label={`About ${props.title}`} iconSize={16} />
                  </Show>
                </div>
              </div>
            </div>
          </Show>
          <div class="settings-page-body">{props.children}</div>
        </div>
      </main>
    </div>
  );
}
