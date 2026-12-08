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

/** A sun / moon switch that changes the whole app, from the login page to the plan viewer, and remembers it. */
function ThemeToggleOld({ className = "" }: { className?: string }) {
  const dark = useTheme() === "dark";
  return (
    <button type="button" className={`theme-toggle ${className}`} onClick={flipTheme} aria-pressed={dark}
      aria-label={dark ? "Switch to the light theme" : "Switch to the dark theme"} title={dark ? "Light theme" : "Dark theme"}>
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8}
        strokeLinecap="round" strokeLinejoin="round" aria-hidden>
        {dark ? (
          <path d="M12 4V2M12 22v-2M4 12H2M22 12h-2M5.6 5.6 4.2 4.2M19.8 19.8l-1.4-1.4M5.6 18.4l-1.4 1.4M19.8 4.2l-1.4 1.4M12 7a5 5 0 100 10 5 5 0 000-10z" />
        ) : (
          <path d="M20 14.5A8 8 0 019.5 4 8 8 0 1020 14.5z" />
        )}
      </svg>
    </button>
  );
}

/** The app has one look now (dark glass): there is no theme switch. */
export default function ThemeToggle(_props: { className?: string }) {
  return null;
}
