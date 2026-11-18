import type { Kind, Point } from "./types";

export const dist = (a: Point, b: Point) => Math.hypot(a[0] - b[0], a[1] - b[1]);

export function polylineLength(pts: Point[]): number {
  let s = 0;
  for (let i = 0; i < pts.length - 1; i++) s += dist(pts[i], pts[i + 1]);
  return s;
}

export function polygonArea(pts: Point[]): number {
  let s = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    s += x1 * y2 - x2 * y1;
  }
  return Math.abs(s) / 2;
}

export function quantity(kind: Kind, pts: Point[], ppf: number | null): number | null {
  if (kind === "count") return pts.length;
  if (!ppf) return null;
  return kind === "linear" ? polylineLength(pts) / ppf : polygonArea(pts) / (ppf * ppf);
}

/** 12.5 -> 12'-6" */
export function formatFeet(ft: number): string {
  const sign = ft < 0 ? "-" : "";
  ft = Math.abs(ft);
  let whole = Math.floor(ft);
  let inches = Math.round((ft - whole) * 12);
  if (inches === 12) {
    whole += 1;
    inches = 0;
  }
  return `${sign}${whole}'-${inches}"`;
}

export function formatQty(kind: Kind, q: number | null): string {
  if (q === null) return "No scale";
  if (kind === "linear") return `${formatFeet(q)}  (${q.toFixed(1)} LF)`;
  if (kind === "area") return `${q.toFixed(1)} SF`;
  return `${q} EA`;
}

/** Accepts 12.5 | 12' | 12'6" | 12' 6 | 12-6 | 12ft 6in. Returns feet or null. */
export function parseFeet(input: string): number | null {
  const s = input.trim().toLowerCase().replace(/[’′]/g, "'").replace(/[”″]/g, '"');
  if (!s) return null;
  if (/^\d+(\.\d+)?$/.test(s)) return parseFloat(s);
  const m = /^(\d+(?:\.\d+)?)\s*(?:'|ft|-|\s)\s*-?\s*(?:(\d+(?:\.\d+)?)\s*(?:"|in)?)?$/.exec(s);
  if (!m) return null;
  const ft = parseFloat(m[1]) + (m[2] ? parseFloat(m[2]) / 12 : 0);
  return ft > 0 ? ft : null;
}

export const SCALE_PRESETS: { label: string; inchesPerFoot: number }[] = [
  { label: '1/16" = 1\'-0"', inchesPerFoot: 1 / 16 },
  { label: '3/32" = 1\'-0"', inchesPerFoot: 3 / 32 },
  { label: '1/8" = 1\'-0"', inchesPerFoot: 1 / 8 },
  { label: '3/16" = 1\'-0"', inchesPerFoot: 3 / 16 },
  { label: '1/4" = 1\'-0"', inchesPerFoot: 1 / 4 },
  { label: '3/8" = 1\'-0"', inchesPerFoot: 3 / 8 },
  { label: '1/2" = 1\'-0"', inchesPerFoot: 1 / 2 },
  { label: '3/4" = 1\'-0"', inchesPerFoot: 3 / 4 },
  { label: '1" = 1\'-0"', inchesPerFoot: 1 },
  { label: '1 1/2" = 1\'-0"', inchesPerFoot: 1.5 },
  { label: '3" = 1\'-0"', inchesPerFoot: 3 },
  { label: "1\" = 10'", inchesPerFoot: 1 / 10 },
  { label: "1\" = 20'", inchesPerFoot: 1 / 20 },
  { label: "1\" = 30'", inchesPerFoot: 1 / 30 },
  { label: "1\" = 40'", inchesPerFoot: 1 / 40 },
  { label: "1\" = 50'", inchesPerFoot: 1 / 50 },
  { label: "1\" = 100'", inchesPerFoot: 1 / 100 },
];

export const KIND_LABEL: Record<Kind, string> = { linear: "Wall (linear)", area: "Ceiling / area", count: "Count" };
