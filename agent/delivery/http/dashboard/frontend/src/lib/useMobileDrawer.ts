import { useLocation } from "@solidjs/router";
import { createEffect, createSignal, onCleanup, onMount } from "solid-js";
import { DRAWER_MEDIA_QUERY } from "@/lib/uiConstants";
import { useBodyScrollLock } from "@/lib/useBodyScrollLock";
import { useFocusTrap } from "@/lib/useFocusTrap";
import { createMediaQuery } from "@/lib/useMediaQuery";

let activeCloseDrawerHandler: (() => void) | null = null;

export function closeMobileDrawer(): void {
  activeCloseDrawerHandler?.();
}

export interface UseMobileDrawerOptions {
  sidebarId: string;
  breakpointQuery?: string;
  onClose?: () => void;
  onOpen?: () => void;
}

export interface UseMobileDrawerReturn {
  isDrawerActive: () => boolean;
  isMobileViewport: () => boolean;
  mobileDrawerOpen: () => boolean;
  setMobileDrawerOpen: (open: boolean) => void;
  closeMobileDrawer: () => void;
  openMobileDrawer: () => void;
  handleAppLayoutClick: (event: MouseEvent) => void;
  handleNavClick: (event: MouseEvent) => void;
  handleKeydown: (event: KeyboardEvent) => void;
}

export function useMobileDrawer(options: UseMobileDrawerOptions): UseMobileDrawerReturn {
  const location = useLocation();
  const [mobileDrawerOpen, setMobileDrawerOpen] = createSignal(false);
  const isDrawerActive = createMediaQuery(options.breakpointQuery ?? DRAWER_MEDIA_QUERY);
  const isMobileViewport = isDrawerActive;

  const closeDrawer = () => {
    setMobileDrawerOpen(false);
    options.onClose?.();
  };

  const openDrawer = () => {
    setMobileDrawerOpen(true);
    options.onOpen?.();
  };

  activeCloseDrawerHandler = closeDrawer;
  onCleanup(() => {
    if (activeCloseDrawerHandler === closeDrawer) {
      activeCloseDrawerHandler = null;
    }
  });

  const drawerVisible = () => isDrawerActive() && mobileDrawerOpen();
  useBodyScrollLock(drawerVisible);
  const isTop = useFocusTrap({
    container: () => document.getElementById(options.sidebarId) ?? undefined,
    active: drawerVisible,
  });

  createEffect(() => {
    if (!isDrawerActive()) {
      setMobileDrawerOpen(false);
    }
  });

  let lastPathname = location.pathname;
  createEffect(() => {
    const currentPathname = location.pathname;
    if (currentPathname === lastPathname) {
      return;
    }
    lastPathname = currentPathname;
    if (isDrawerActive() && mobileDrawerOpen()) {
      closeDrawer();
    }
  });

  let orientationDisposer: (() => void) | null = null;
  onMount(() => {
    const handleOrientationChange = () => {
      if (isDrawerActive() && mobileDrawerOpen()) {
        closeDrawer();
      }
    };
    window.addEventListener("orientationchange", handleOrientationChange);
    orientationDisposer = () => window.removeEventListener("orientationchange", handleOrientationChange);
  });
  onCleanup(() => orientationDisposer?.());

  const handleAppLayoutClick = (event: MouseEvent) => {
    if (mobileDrawerOpen() && event.target === event.currentTarget) {
      closeDrawer();
    }
  };

  const handleNavClick = (event: MouseEvent) => {
    const target = event.target as HTMLElement | null;
    if (target?.closest("a") && isDrawerActive() && mobileDrawerOpen()) {
      closeDrawer();
    }
  };

  const handleKeydown = (event: KeyboardEvent) => {
    if (event.key === "Escape" && !event.isComposing && isTop()) {
      closeDrawer();
    }
  };

  return {
    isDrawerActive,
    isMobileViewport,
    mobileDrawerOpen,
    setMobileDrawerOpen,
    closeMobileDrawer: closeDrawer,
    openMobileDrawer: openDrawer,
    handleAppLayoutClick,
    handleNavClick,
    handleKeydown,
  };
}
