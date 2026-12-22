import { formatQty } from "@/lib/geometry";
import type { Classification } from "@/lib/types";
import type { ConditionType } from "./conditionTypes";

/** The unit a condition is billed in: its type's, or the shape's own for a hand-made one. */
export const unitOf = (c: Classification, types: ConditionType[]) =>
  types.find((t) => t.key === c.tag)?.unit || { area: "SF", linear: "LF", count: "EA" }[c.kind];

/** A saved quantity as flooring bills it. Wall tile is traced as a length and billed as length x tile height. */
export const billed = (c: Classification, quantity: number) =>
  c.tag === "wall_tile" && c.kind === "linear" ? quantity * c.height_ft : quantity;

export function quantityText(c: Classification, quantity: number | null): string {
  if (quantity === null) return "not measured";
  if (c.tag === "wall_tile" && c.kind === "linear") return `${(Math.round(billed(c, quantity) * 10) / 10).toLocaleString()} SF`;
  return formatQty(c.kind, quantity).split("  ")[0];
}
