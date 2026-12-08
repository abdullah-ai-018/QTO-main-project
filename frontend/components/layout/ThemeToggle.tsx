"use client";

import { useSyncExternalStore } from "react";
import { THEME_KEY as KEY } from "@/lib/theme";

export type Theme = "light" | "dark";

const CHANGED = "protake-theme-change";

/** The theme on the page now. <html data-theme> is the one place it is kept (set before paint from the saved value). */
const currentTheme = (): Theme => (document.documentElement.dataset.theme === "dark" ? "dark" : "light");

function subscribe(changed: () => void) {
  window.addEventListener(CHANGED, changed);
  return () => window.removeEventListener(CHANGED, changed);
}

/** Switches the whole app, remembers the choice and tells every control that shows the theme. */
export function flipTheme() {
  const next: Theme = currentTheme() === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try {
    localStorage.setItem(KEY, next);
  } catch {
    /* private window: the theme still changes for this visit */
  }
  window.dispatchEvent(new Event(CHANGED));
}

/** The theme, kept in step wherever it is switched from. */
export function useTheme(): Theme {
  return useSyncExternalStore<Theme>(subscribe, currentTheme, () => "light");
}

/** The app has one look now (dark glass): there is no theme switch. */
export default function ThemeToggle(_props: { className?: string }) {
  return null;
}
