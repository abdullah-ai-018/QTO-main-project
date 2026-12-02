"use client";

import Link from "next/link";
import Icon from "@/components/layout/Icon";

/** One open plan. The list is kept per project in this browser tab (sessionStorage), so it survives moving between plans. */
export interface OpenTab {
  sheetId: string;
  label: string;
}

const keyFor = (projectId: string) => `protake-tabs-${projectId}`;

export function readTabs(projectId: string): OpenTab[] {
  try {
    const parsed = JSON.parse(window.sessionStorage.getItem(keyFor(projectId)) || "[]");
    return Array.isArray(parsed) ? parsed.filter((t) => t && typeof t.sheetId === "string") : [];
  } catch {
    return [];
  }
}

export function writeTabs(projectId: string, tabs: OpenTab[]): void {
  try {
    window.sessionStorage.setItem(keyFor(projectId), JSON.stringify(tabs));
  } catch {
    /* private window: the tabs work for this visit only */
  }
}

/** Adds a plan to the open tabs (once) and returns the new list. */
export function addTab(projectId: string, tab: OpenTab): OpenTab[] {
  const tabs = readTabs(projectId);
  const next = tabs.some((t) => t.sheetId === tab.sheetId)
    ? tabs.map((t) => (t.sheetId === tab.sheetId ? { ...t, label: tab.label || t.label } : t))
    : [...tabs, tab];
  writeTabs(projectId, next);
  return next;
}

/** The row of open plans: click one to show it, x to close it. Stays on one line and scrolls sideways if needed. */
export default function SheetTabs({ projectId, activeId, tabs, onClose }: {
  projectId: string; activeId: string; tabs: OpenTab[]; onClose: (sheetId: string) => void;
}) {
  // The row is drawn even when empty: it is a row of the viewer's grid, and without it the canvas loses its height.
  return (
    <nav className="sheet-tabs" aria-label="Open plans">
      {tabs.map((t) => {
        const on = t.sheetId === activeId;
        return (
          <div key={t.sheetId} className={`sheet-tab ${on ? "on" : ""}`}>
            <Link href={`/projects/${projectId}/sheets/${t.sheetId}`} aria-current={on ? "page" : undefined} title={t.label}>
              {t.label || "Plan"}
            </Link>
            <button type="button" className="sheet-tab-x" onClick={() => onClose(t.sheetId)} aria-label={`Close ${t.label}`} title="Close this plan">
              <Icon name="close" size={12} />
            </button>
          </div>
        );
      })}
    </nav>
  );
}
