import { formatQty } from "@/lib/geometry";
import type { Classification, TakeoffItem } from "@/lib/types";
import type { ConditionType } from "./conditionTypes";

/** The unit a condition is billed in: its type's, or the shape's own for a hand-made one. */
export const unitOf = (c: Classification, types: ConditionType[]) =>
  types.find((t) => t.key === c.tag)?.unit || { area: "SF", linear: "LF", count: "EA" }[c.kind];

/** A saved quantity as flooring bills it. Wall tile is traced as a length and billed as length x tile height. */
export const billed = (c: Classification, quantity: number) =>
  c.tag === "wall_tile" && c.kind === "linear" ? quantity * c.height_ft : quantity;

/** What a saved piece counts for: a base or wall tile made from a room outline has its doorways taken off. */
export function netOf(c: Classification, item: TakeoffItem): number {
  const q = item.quantity || 0;
  if (c.tag !== "wall_base" && c.tag !== "wall_tile") return q;
  const note = item.evidence as { door_width_ft?: number; outline_ft?: number; outline?: number[][] } | null;
  // A redrawn or moved line is the estimator's own: nothing comes off it. A new scale rescales the doors with it.
  if (!note?.door_width_ft || !note.outline_ft || JSON.stringify(item.points) !== JSON.stringify(note.outline)) return q;
  return Math.max(0, q * (1 - note.door_width_ft / note.outline_ft));
}

export function quantityText(c: Classification, quantity: number | null): string {
  if (quantity === null) return "not measured";
  if (c.tag === "wall_tile" && c.kind === "linear") return `${(Math.round(billed(c, quantity) * 10) / 10).toLocaleString()} SF`;
  return formatQty(c.kind, quantity).split("  ")[0];
}
