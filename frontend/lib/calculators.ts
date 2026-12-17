import { parseFeet } from "@/lib/geometry";

/** One number the estimator types. "len" takes feet-and-inches too (10'-6", 10 6, 10.5); "num" is a plain number. */
export interface CalcInput { key: string; label: string; unit?: string; def?: number | string; kind?: "len" | "num"; hint?: string }
export interface CalcOutput { label: string; value: string; strong?: boolean }
export interface CalcDef {
  id: string; group: string; title: string;
  /** The formula, written the way an estimator writes it. */
  formula: string; note?: string;
  inputs: CalcInput[];
  run: (v: Record<string, number>) => CalcOutput[];
}

const n1 = (x: number, dp = 1) => (Number.isFinite(x) ? x.toLocaleString("en-US", { maximumFractionDigits: dp, minimumFractionDigits: 0 }) : "-");
const up = (x: number) => (Number.isFinite(x) ? String(Math.ceil(x - 1e-9)) : "-");
export function feetInches(feet: number): string {
  if (!Number.isFinite(feet)) return "-";
  const total = Math.round(Math.abs(feet) * 12 * 16) / 16; // to 1/16 in
  const f = Math.floor(total / 12), inch = total - f * 12;
  const whole = Math.floor(inch), frac = Math.round((inch - whole) * 16);
  const fr = frac ? ` ${frac / gcd(frac, 16)}/${16 / gcd(frac, 16)}` : "";
  return `${feet < 0 ? "-" : ""}${f}'-${whole}${fr}"`;
}
function gcd(a: number, b: number): number { return b ? gcd(b, a % b) : a; }

/** Reads what was typed in an input: a length in feet for "len", a number for "num". null when it is not readable. */
export function readInput(input: CalcInput, text: string): number | null {
  const s = text.trim();
  if (!s) return null;
  if (input.kind === "len") return parseFeet(s) ?? (Number(s) === 0 ? 0 : null);
  const x = Number(s.replace(/,/g, ""));
  return Number.isFinite(x) ? x : null;
}

export const GROUPS = ["Length and area", "Walls and drywall", "Finishes", "Concrete and structure", "Cost and markup"] as const;

export const CALCULATORS: CalcDef[] = [
  // ------------------------------------------------------------------ length and area
  { id: "ftin", group: "Length and area", title: "Feet-inches converter", formula: "feet = ft + in / 12;   m = feet × 0.3048;   mm = feet × 304.8",
    inputs: [{ key: "l", label: "Length", kind: "len", def: "10'-6\"", hint: "10'-6\", 10 6 or 10.5" }],
    run: ({ l }) => [{ label: "Decimal feet", value: n1(l, 4), strong: true }, { label: "Feet-inches", value: feetInches(l) },
      { label: "Inches", value: n1(l * 12, 3) }, { label: "Metres", value: n1(l * 0.3048, 4) }, { label: "Millimetres", value: n1(l * 304.8, 1) }] },
  { id: "sum", group: "Length and area", title: "Add wall runs (LF)", formula: "total = run 1 + run 2 + ... ;  area = total × height",
    inputs: [{ key: "a", label: "Run 1", kind: "len", def: "12'-0\"" }, { key: "b", label: "Run 2", kind: "len", def: "8'-6\"" }, { key: "c", label: "Run 3", kind: "len", def: 0 },
      { key: "d", label: "Run 4", kind: "len", def: 0 }, { key: "h", label: "Wall height", kind: "len", def: "9'-0\"" }],
    run: ({ a, b, c, d, h }) => { const t = a + b + c + d; return [{ label: "Total length", value: `${n1(t, 2)} LF`, strong: true }, { label: "Feet-inches", value: feetInches(t) }, { label: "Wall area", value: `${n1(t * h, 1)} sq ft` }]; } },
  { id: "rect", group: "Length and area", title: "Rectangle, triangle, circle, trapezoid", formula: "rect = L × W;  triangle = ½ × b × h;  circle = π r²;  trapezoid = (a + b) ÷ 2 × h",
    inputs: [{ key: "l", label: "Length / base a", kind: "len", def: "20'-0\"" }, { key: "w", label: "Width / height", kind: "len", def: "12'-0\"" }, { key: "b2", label: "Second base b (trapezoid)", kind: "len", def: "16'-0\"" }, { key: "r", label: "Radius (circle)", kind: "len", def: "5'-0\"" }],
    run: ({ l, w, b2, r }) => [{ label: "Rectangle", value: `${n1(l * w, 2)} sq ft`, strong: true }, { label: "Perimeter", value: `${n1(2 * (l + w), 2)} LF` }, { label: "Triangle", value: `${n1(0.5 * l * w, 2)} sq ft` },
      { label: "Circle", value: `${n1(Math.PI * r * r, 2)} sq ft` }, { label: "Circle edge", value: `${n1(2 * Math.PI * r, 2)} LF` }, { label: "Trapezoid", value: `${n1(((l + b2) / 2) * w, 2)} sq ft` }] },
  { id: "scale", group: "Length and area", title: "Scale converter (paper ↔ real)", formula: "real feet = paper inches ÷ (scale inches per foot);  paper inches = real feet × scale inches per foot",
    inputs: [{ key: "ipf", label: "Scale: paper inches per 1 ft", unit: "in", kind: "num", def: 0.25, hint: "1/4\" = 1'-0\" is 0.25; 1/8\" is 0.125" }, { key: "paper", label: "Length on paper", unit: "in", kind: "num", def: 3 }, { key: "real", label: "Real length", kind: "len", def: "40'-0\"" }],
    run: ({ ipf, paper, real }) => [{ label: "Paper → real", value: `${n1(paper / ipf, 3)} ft  (${feetInches(paper / ipf)})`, strong: true }, { label: "Real → paper", value: `${n1(real * ipf, 3)} in` }, { label: "Scale ratio", value: `1 : ${n1(12 / ipf, 1)}` }] },
  { id: "area-units", group: "Length and area", title: "Area and length unit converter", formula: "1 sq ft = 0.092903 sq m;  1 sq yd = 9 sq ft;  1 m = 3.28084 ft",
    inputs: [{ key: "sf", label: "Area", unit: "sq ft", kind: "num", def: 1000 }, { key: "m", label: "Length", unit: "m", kind: "num", def: 10 }],
    run: ({ sf, m }) => [{ label: "Square metres", value: n1(sf * 0.092903, 3), strong: true }, { label: "Square yards", value: n1(sf / 9, 3) }, { label: "Feet", value: n1(m * 3.28084, 3) }, { label: "Feet-inches", value: feetInches(m * 3.28084) }] },

  // ------------------------------------------------------------------ walls and drywall
  { id: "wall-area", group: "Walls and drywall", title: "Wall area with openings", formula: "gross = L × H;  openings = Σ(w × h);  net = gross − openings (only openings over the deduction threshold are taken out)",
    note: "Thresholds vary from about 32 to 100 sq ft; small openings are often left in because the cut-outs waste board. Set 0 to deduct every opening.",
    inputs: [{ key: "l", label: "Wall length", kind: "len", def: "40'-0\"" }, { key: "h", label: "Wall height", kind: "len", def: "10'-0\"" }, { key: "n", label: "Number of openings", kind: "num", def: 2 },
      { key: "ow", label: "Opening width", kind: "len", def: "3'-0\"" }, { key: "oh", label: "Opening height", kind: "len", def: "7'-0\"" }, { key: "t", label: "Deduct only openings over", unit: "sq ft", kind: "num", def: 0 }],
    run: ({ l, h, n, ow, oh, t }) => { const one = ow * oh, ded = one > t ? n * one : 0; return [{ label: "Gross area", value: `${n1(l * h, 1)} sq ft` }, { label: "Openings taken out", value: `${n1(ded, 1)} sq ft` }, { label: "Net area", value: `${n1(l * h - ded, 1)} sq ft`, strong: true }]; } },
  { id: "board", group: "Walls and drywall", title: "Drywall sheets", formula: "board sq ft = wall area × faces × layers;  sheets = ⌈ board sq ft × (1 + waste %) ÷ sheet area ⌉",
    note: "Faces = 2 for a normal partition (board on both sides), 1 for furring or a one-sided wall. Sheet 4×8 = 32, 4×10 = 40, 4×12 = 48 sq ft; cement board 3×5 = 15 sq ft.",
    inputs: [{ key: "a", label: "Wall area", unit: "sq ft", kind: "num", def: 400 }, { key: "f", label: "Faces", kind: "num", def: 2 }, { key: "ly", label: "Layers per face", kind: "num", def: 1 },
      { key: "w", label: "Waste", unit: "%", kind: "num", def: 10 }, { key: "sw", label: "Sheet width", kind: "len", def: "4'-0\"" }, { key: "sl", label: "Sheet length", kind: "len", def: "12'-0\"" }],
    run: ({ a, f, ly, w, sw, sl }) => { const b = a * f * ly; return [{ label: "Board", value: `${n1(b, 1)} sq ft` }, { label: "Sheets", value: up((b * (1 + w / 100)) / (sw * sl)), strong: true }, { label: "Sheet area", value: `${n1(sw * sl, 1)} sq ft` }]; } },
  { id: "studs", group: "Walls and drywall", title: "Studs and track", formula: "studs = ⌈ L × 12 ÷ spacing ⌉ + 1 + extra (each corner, opening or intersection);  track = 2 × L (top and bottom)",
    note: "Spacing is 16 in on centre unless the legend says 24. Add a stud each side of a door and at every corner or tee.",
    inputs: [{ key: "l", label: "Wall length", kind: "len", def: "40'-0\"" }, { key: "s", label: "Spacing o.c.", unit: "in", kind: "num", def: 16 }, { key: "x", label: "Extra studs (corners, openings, tees)", kind: "num", def: 4 }, { key: "h", label: "Stud length", kind: "len", def: "10'-0\"" }],
    run: ({ l, s, x, h }) => { const st = Math.ceil((l * 12) / s - 1e-9) + 1 + x; return [{ label: "Studs", value: String(st), strong: true }, { label: "Stud length total", value: `${n1(st * h, 1)} LF` }, { label: "Track", value: `${n1(2 * l, 1)} LF` }, { label: "Track pieces of 10 ft", value: up((2 * l) / 10) }]; } },
  { id: "finish", group: "Walls and drywall", title: "Screws, tape and joint compound", formula: "screws = board sq ft × screws per sq ft;  tape ft = board sq ft ÷ 1000 × ft per 1000;  compound gal = board sq ft ÷ 1000 × gal per 1000",
    note: "Only gypsum is taped and mudded. Cement board takes alkali-resistant mesh tape and thinset instead. Typical: about 1 screw per sq ft, 370 ft tape and 9 gal compound per 1000 sq ft.",
    inputs: [{ key: "b", label: "Gypsum board", unit: "sq ft", kind: "num", def: 1000 }, { key: "sc", label: "Screws per sq ft", kind: "num", def: 1 }, { key: "tp", label: "Tape per 1000 sq ft", unit: "ft", kind: "num", def: 370 }, { key: "mu", label: "Compound per 1000 sq ft", unit: "gal", kind: "num", def: 9 }],
    run: ({ b, sc, tp, mu }) => [{ label: "Screws", value: up(b * sc), strong: true }, { label: "Tape", value: `${n1((b / 1000) * tp, 1)} ft` }, { label: "Compound", value: `${n1((b / 1000) * mu, 1)} gal` }, { label: "5-gal buckets", value: n1(((b / 1000) * mu) / 5, 2) }] },
  { id: "insulation", group: "Walls and drywall", title: "Insulation, corner bead and ceiling board", formula: "batt sq ft = wall area × (1 + waste);  corner bead LF = Σ outside corner heights;  ceiling sheets = ⌈ ceiling area × (1 + waste) ÷ sheet area ⌉",
    inputs: [{ key: "a", label: "Wall area", unit: "sq ft", kind: "num", def: 400 }, { key: "w", label: "Waste", unit: "%", kind: "num", def: 10 }, { key: "c", label: "Outside corners", kind: "num", def: 4 }, { key: "h", label: "Corner height", kind: "len", def: "10'-0\"" },
      { key: "ca", label: "Ceiling area", unit: "sq ft", kind: "num", def: 600 }, { key: "sa", label: "Sheet area", unit: "sq ft", kind: "num", def: 32 }],
    run: ({ a, w, c, h, ca, sa }) => [{ label: "Insulation", value: `${n1(a * (1 + w / 100), 1)} sq ft`, strong: true }, { label: "Corner bead", value: `${n1(c * h, 1)} LF` }, { label: "Ceiling sheets", value: up((ca * (1 + w / 100)) / sa) }] },
  { id: "height", group: "Walls and drywall", title: "Wall height from levels", formula: "floor to deck = B.O. deck − T.O. slab;  floor to ceiling = B.O. ceiling − T.O. slab;  above-ceiling wall = to deck",
    note: "Types of height: partial wall stops at the ceiling; a full-height (deck to deck) wall runs to the structure above.",
    inputs: [{ key: "slab", label: "Top of slab (level, feet)", kind: "num", def: 71.6667, hint: "71'-8\" is 71.6667" }, { key: "clg", label: "Bottom of ceiling (level, feet)", kind: "num", def: 79.6667 }, { key: "deck", label: "Bottom of deck (level, feet)", kind: "num", def: 80.625 }],
    run: ({ slab, clg, deck }) => [{ label: "Floor to ceiling", value: `${feetInches(clg - slab)}  (${n1(clg - slab, 3)} ft)`, strong: true }, { label: "Floor to deck", value: `${feetInches(deck - slab)}  (${n1(deck - slab, 3)} ft)` }, { label: "Above the ceiling", value: feetInches(deck - clg) }] },

  // ------------------------------------------------------------------ finishes
  { id: "paint", group: "Finishes", title: "Paint", formula: "gallons = area × coats ÷ coverage per gallon;  add waste",
    note: "Typical coverage is 350–400 sq ft per gallon, rougher surfaces less.",
    inputs: [{ key: "a", label: "Surface area", unit: "sq ft", kind: "num", def: 1000 }, { key: "c", label: "Coats", kind: "num", def: 2 }, { key: "cov", label: "Coverage", unit: "sq ft/gal", kind: "num", def: 350 }, { key: "w", label: "Waste", unit: "%", kind: "num", def: 5 }],
    run: ({ a, c, cov, w }) => [{ label: "Gallons", value: n1((a * c * (1 + w / 100)) / cov, 2), strong: true }, { label: "Whole gallons", value: up((a * c * (1 + w / 100)) / cov) }] },
  { id: "floor", group: "Finishes", title: "Flooring and tile", formula: "boxes = ⌈ area × (1 + waste) ÷ coverage per box ⌉",
    note: "Waste 10% for straight lay, 15% for diagonal or patterned.",
    inputs: [{ key: "a", label: "Floor area", unit: "sq ft", kind: "num", def: 500 }, { key: "w", label: "Waste", unit: "%", kind: "num", def: 10 }, { key: "box", label: "Coverage per box", unit: "sq ft", kind: "num", def: 20 }],
    run: ({ a, w, box }) => [{ label: "Area with waste", value: `${n1(a * (1 + w / 100), 1)} sq ft` }, { label: "Boxes", value: up((a * (1 + w / 100)) / box), strong: true }] },
  { id: "grid", group: "Finishes", title: "Suspended ceiling grid", formula: "tiles = ⌈ area × (1 + waste) ÷ tile area ⌉;  main runners = area ÷ 4 (rows 4 ft apart);  hanger wires ≈ area ÷ 12",
    note: "2×2 tile = 4 sq ft, 2×4 tile = 8 sq ft. Rules of thumb; confirm with the grid maker's data.",
    inputs: [{ key: "a", label: "Ceiling area", unit: "sq ft", kind: "num", def: 1000 }, { key: "tw", label: "Tile width", unit: "ft", kind: "num", def: 2 }, { key: "tl", label: "Tile length", unit: "ft", kind: "num", def: 4 }, { key: "w", label: "Waste", unit: "%", kind: "num", def: 5 }],
    run: ({ a, tw, tl, w }) => [{ label: "Tiles", value: up((a * (1 + w / 100)) / (tw * tl)), strong: true }, { label: "Main runners (4 ft o.c.)", value: `${n1(a / 4, 0)} LF` }, { label: "Hanger wires (1 per 12 sq ft)", value: up(a / 12) }, { label: "Wall angle (perimeter est.)", value: `${n1(4 * Math.sqrt(a), 0)} LF` }] },
  { id: "base", group: "Finishes", title: "Baseboard and trim", formula: "LF = room perimeter − door openings;  pieces = ⌈ LF × (1 + waste) ÷ piece length ⌉",
    inputs: [{ key: "p", label: "Room perimeter", kind: "len", def: "60'-0\"" }, { key: "d", label: "Door openings", kind: "num", def: 2 }, { key: "dw", label: "Door width", kind: "len", def: "3'-0\"" }, { key: "w", label: "Waste", unit: "%", kind: "num", def: 10 }, { key: "pl", label: "Piece length", kind: "len", def: "12'-0\"" }],
    run: ({ p, d, dw, w, pl }) => { const lf = p - d * dw; return [{ label: "Baseboard", value: `${n1(lf, 1)} LF`, strong: true }, { label: "Pieces", value: up((lf * (1 + w / 100)) / pl) }]; } },

  // ------------------------------------------------------------------ concrete and structure
  { id: "concrete", group: "Concrete and structure", title: "Concrete volume", formula: "cubic yards = L × W × thickness ÷ 27 (all in feet);  add waste",
    note: "Add 5–10% for waste and uneven subgrade.",
    inputs: [{ key: "l", label: "Length", kind: "len", def: "40'-0\"" }, { key: "w", label: "Width", kind: "len", def: "20'-0\"" }, { key: "t", label: "Thickness", unit: "in", kind: "num", def: 6 }, { key: "ws", label: "Waste", unit: "%", kind: "num", def: 7 }],
    run: ({ l, w, t, ws }) => { const cy = (l * w * (t / 12)) / 27; return [{ label: "Cubic yards", value: n1(cy, 2) }, { label: "With waste", value: n1(cy * (1 + ws / 100), 2), strong: true }, { label: "Cubic feet", value: n1(l * w * (t / 12), 1) }]; } },
  { id: "cmu", group: "Concrete and structure", title: "CMU block and mortar", formula: "blocks = wall area × 1.125 (8×16 in block, 112.5 per 100 sq ft) × (1 + waste);  mortar ≈ 8.5 cu ft per 100 sq ft",
    note: "An 8×16 in block face is 0.889 sq ft, so 1.125 blocks cover one sq ft. Grout in cores is counted separately.",
    inputs: [{ key: "a", label: "Wall area", unit: "sq ft", kind: "num", def: 400 }, { key: "w", label: "Waste", unit: "%", kind: "num", def: 5 }, { key: "m", label: "Mortar per 100 sq ft", unit: "cu ft", kind: "num", def: 8.5 }],
    run: ({ a, w, m }) => [{ label: "Blocks", value: up(a * 1.125 * (1 + w / 100)), strong: true }, { label: "Blocks per 100 sq ft", value: "112.5" }, { label: "Mortar", value: `${n1((a / 100) * m, 1)} cu ft` }, { label: "80 lb mortar bags (≈0.6 cu ft)", value: up(((a / 100) * m) / 0.6) }] },
  { id: "rebar", group: "Concrete and structure", title: "Rebar weight", formula: "diameter in = bar # ÷ 8;  lb per ft = π × d² ÷ 4 × 3.4;  weight = lb per ft × total length",
    inputs: [{ key: "bar", label: "Bar size (#)", kind: "num", def: 4 }, { key: "len", label: "Total length", unit: "ft", kind: "num", def: 500 }],
    run: ({ bar, len }) => { const d = bar / 8, lbft = (Math.PI * d * d / 4) * 3.4; return [{ label: "Weight per ft", value: `${n1(lbft, 3)} lb` }, { label: "Total weight", value: `${n1(lbft * len, 1)} lb`, strong: true }, { label: "Tons", value: n1((lbft * len) / 2000, 3) }]; } },
  { id: "pythag", group: "Concrete and structure", title: "Diagonal, squaring and slope", formula: "diagonal = √(a² + b²);  3-4-5 check;  slope % = rise ÷ run × 100",
    inputs: [{ key: "a", label: "Side a", kind: "len", def: "12'-0\"" }, { key: "b", label: "Side b", kind: "len", def: "16'-0\"" }],
    run: ({ a, b }) => [{ label: "Diagonal", value: `${n1(Math.hypot(a, b), 3)} ft  (${feetInches(Math.hypot(a, b))})`, strong: true }, { label: "Slope (a over b)", value: `${n1((a / b) * 100, 2)} %` }, { label: "Angle", value: `${n1((Math.atan(a / b) * 180) / Math.PI, 2)}°` }, { label: "Square if diagonal is", value: feetInches(Math.hypot(a, b)) }] },

  // ------------------------------------------------------------------ cost and markup
  { id: "unit-cost", group: "Cost and markup", title: "Unit cost and labour", formula: "material = qty × unit price;  labour hours = qty ÷ production rate;  labour cost = hours × rate",
    inputs: [{ key: "q", label: "Quantity", kind: "num", def: 1000 }, { key: "u", label: "Unit price", unit: "$", kind: "num", def: 0.65 }, { key: "pr", label: "Production rate (per hour)", kind: "num", def: 60 }, { key: "r", label: "Labour rate", unit: "$/hr", kind: "num", def: 45 }],
    run: ({ q, u, pr, r }) => { const hrs = q / pr; return [{ label: "Material", value: `$${n1(q * u, 2)}` }, { label: "Labour hours", value: n1(hrs, 1) }, { label: "Labour cost", value: `$${n1(hrs * r, 2)}` }, { label: "Total", value: `$${n1(q * u + hrs * r, 2)}`, strong: true }]; } },
  { id: "markup", group: "Cost and markup", title: "Overhead, profit, tax and contingency", formula: "price = cost × (1 + contingency) × (1 + overhead) × (1 + profit) × (1 + tax)",
    note: "Markup on cost is not the same as margin on price: margin % = markup ÷ (1 + markup).",
    inputs: [{ key: "c", label: "Direct cost", unit: "$", kind: "num", def: 10000 }, { key: "ct", label: "Contingency", unit: "%", kind: "num", def: 3 }, { key: "oh", label: "Overhead", unit: "%", kind: "num", def: 10 }, { key: "pf", label: "Profit", unit: "%", kind: "num", def: 8 }, { key: "tx", label: "Sales tax", unit: "%", kind: "num", def: 0 }],
    run: ({ c, ct, oh, pf, tx }) => { const p = c * (1 + ct / 100) * (1 + oh / 100) * (1 + pf / 100) * (1 + tx / 100); return [{ label: "Price", value: `$${n1(p, 2)}`, strong: true }, { label: "Added on top of cost", value: `$${n1(p - c, 2)}` }, { label: "Overall markup", value: `${n1((p / c - 1) * 100, 2)} %` }, { label: "Margin on price", value: `${n1((1 - c / p) * 100, 2)} %` }]; } },
  { id: "percent", group: "Cost and markup", title: "Percent change", formula: "change % = (new − old) ÷ old × 100;  value × (1 + p %)",
    inputs: [{ key: "o", label: "Old value", kind: "num", def: 100 }, { key: "nw", label: "New value", kind: "num", def: 112 }, { key: "p", label: "Add percent", unit: "%", kind: "num", def: 10 }],
    run: ({ o, nw, p }) => [{ label: "Change", value: `${n1(((nw - o) / o) * 100, 2)} %`, strong: true }, { label: "Old plus percent", value: n1(o * (1 + p / 100), 2) }] },
];

/** Rules estimators work by, shown next to the calculators. */
export const RULES: string[] = [
  "Take off in square feet and linear feet first; turn it into sheets, pieces and boxes only at the end.",
  "Always round bought quantities up: sheets, studs, boxes, buckets.",
  "Board waste is usually 8 to 12 percent (10 is the common default); use more on cut-up work, less on open areas.",
  "A partition legend with '(N) layers' and no side named means N layers on each side. A furring or liner wall has one face.",
  "Tile backer (cement board) goes on the wet face only. Gypsum on the other face if the legend says so.",
  "Studs at 16 in on centre unless the legend or structural notes say 24. Add a stud at every corner, tee and each side of an opening.",
  "Track is top and bottom: 2 × wall length.",
  "Wall height comes from the levels: floor to deck for a full-height wall, floor to ceiling for a partial wall. Check the section.",
  "Openings: the deduction threshold varies by estimator (roughly 32 to 100 sq ft); small openings are often not deducted. Say which rule you used.",
  "Joint compound is about 5 to 9 gal per 1000 sq ft depending on the source and finish level: set your own. Tape and compound are for gypsum only. Cement board takes mesh tape and thinset. Only the last layer of a multi-layer wall is taped and finished.",
  "Count screws on every layer: about 32 per 4×8 sheet on 16 in studs, about 40 on 12 in ceilings, or about 1 per sq ft. Tape is about 0.35 LF per sq ft.",
  "Type X (fire rated) is 5/8 in unless the assembly says otherwise. A rated wall keeps the same layers on both faces unless the UL design shows otherwise.",
  "A general note such as '5/8\" GWB U.O.N.' sets the board for every wall that does not name one.",
  "Standard sheets: 4×8 (32 sq ft), 4×10 (40), 4×12 (48); cement board 3×5 (15) or 4×8.",
  "Concrete: cubic yards = cubic feet ÷ 27; add 5 to 10 percent for waste and round up to a quarter yard. Rebar lap is about 40 bar diameters unless the engineer says otherwise.",
  "CMU 8×16 block: 1.125 blocks per sq ft (112.5 per 100 sq ft), plus 5 to 10 percent waste; mortar about 8.5 cu ft per 100 sq ft.",
  "Markup on cost is not margin on price: a 25 percent markup is a 20 percent margin.",
  "State every assumption (board type, sides, heights, waste) as a clarification on the bid.",
  "Scale first: check the printed scale against a known dimension before measuring anything.",
  "Never mix metric and imperial in one takeoff; convert at the start.",
];
