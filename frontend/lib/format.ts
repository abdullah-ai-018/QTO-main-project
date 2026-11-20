/** Shared labels and date helpers for project lists and headers. */

export const STATUS: Record<string, { label: string; cls: string }> = {
  draft: { label: "Draft", cls: "" },
  in_progress: { label: "In progress", cls: "info" },
  submitted: { label: "Bid sent", cls: "ai" },
  won: { label: "Won", cls: "ok" },
  lost: { label: "Lost", cls: "bad" },
};

/** "in 4 days", "today", "2 days late" from a yyyy-mm-dd bid date. */
export function dueText(date: string | null): { text: string; cls: string } | null {
  if (!date) return null;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const d = new Date(`${date}T00:00:00`);
  const days = Math.round((d.getTime() - today.getTime()) / 86400000);
  if (days === 0) return { text: "Due today", cls: "soon" };
  if (days === 1) return { text: "Due tomorrow", cls: "soon" };
  if (days > 1) return { text: `In ${days} days`, cls: days <= 5 ? "soon" : "" };
  return { text: `${-days} day${days === -1 ? "" : "s"} past due`, cls: "late" };
}

const SHEET_TYPE_LABEL: Record<string, string> = {
  floor_plan: "Floor plan",
  reflected_ceiling_plan: "Ceiling plan",
  partition_types: "Partition types",
  wall_schedule: "Wall schedule",
  wall_legend: "Wall legend",
  wall_detail: "Wall detail",
  legend: "Legend",
  detail: "Detail or section",
  information: "Information",
  door_schedule: "Door schedule",
  finish_schedule: "Finish schedule",
  wall_sections: "Wall sections",
  details: "Details",
  elevations: "Elevations",
  cover: "Cover",
  site_plan: "Site plan",
  notes: "Notes",
  other: "Other",
};

export function sheetTypeLabel(type: string) {
  return SHEET_TYPE_LABEL[type] || type.replaceAll("_", " ");
}
