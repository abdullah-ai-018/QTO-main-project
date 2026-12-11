"use client";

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
// The open plans are drawn as tabs by PlanBar (the bar under the viewer's header).
