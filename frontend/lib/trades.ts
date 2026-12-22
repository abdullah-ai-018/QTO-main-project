import type { ToolDef } from "@/components/viewer/tools";
import type {
  Classification,
  Kind,
  RoofCondition,
  RoofDocumentPage,
  RoofPageDetail,
  RoofSheetSummary,
  RoofTakeoffItem,
  Sheet,
  SheetSummary,
  TakeoffItem,
  Trade,
} from "./types";

export const ROOF_PITCH_PRESETS = ["0:12", "1/4\" / ft", "1/2\" / ft", "2:12", "3:12", "4:12", "5:12", "6:12", "8:12", "10:12", "12:12"];

export interface TradeStudioConfig {
  trade: Trade;
  label: string;
  rightSecondTabLabel: string;
  toolOverrides: Partial<Record<string, { label: string; hint: string }>>;
  leftKindLabels: Record<Kind, string>;
  autoPresets: { id: string; label: string; hint: string }[];
  emptyTakeoffHint: string;
  selectItemHint: string;
}

const STUDIO_CONFIGS: Record<Trade, TradeStudioConfig> = {
  drywall: {
    trade: "drywall",
    label: "Drywall",
    rightSecondTabLabel: "Walls",
    toolOverrides: {},
    leftKindLabels: { linear: "Lines and Walls", area: "Areas", count: "Counts" },
    autoPresets: [
      { id: "walls", label: "Walls (wall tags)", hint: "Find the printed wall tags of this plan and mark them" },
      { id: "rooms", label: "Rooms (floor areas)", hint: "Find the closed rooms and offer them as floor areas" },
      { id: "both", label: "Walls and rooms", hint: "Both: wall tags first, then the rooms" },
    ],
    emptyTakeoffHint: "Nothing is measured on this plan yet.",
    selectItemHint: "Select a wall on the plan to change its materials, split its height or double trace it.",
  },
  roofing: {
    trade: "roofing",
    label: "Roofing",
    rightSecondTabLabel: "Roofing",
    toolOverrides: {
      rect: { label: "Roof Plane", hint: "Click two opposite corners to measure a rectangular roof area" },
      area: { label: "Roof Polygon", hint: "Click roof field corners; double-click to close and compute Squares" },
      linear: { label: "Ridge / Valley", hint: "Trace a ridge, hip, valley, or flashing line; double-click to finish" },
      segment: { label: "Perimeter", hint: "Measure roof eave, rake, or parapet edge length" },
      count: { label: "Penetration", hint: "Count roof drains, scuppers, skylights, or curbs" },
      cutout: { label: "Curb Cutout", hint: "Cut a skylight, hatch, or HVAC curb opening out of the selected roof area" },
      angle: { label: "Slope / Angle", hint: "Measure roof valley, hip, or pitch angle" },
    },
    leftKindLabels: { linear: "Ridges, Valleys & Flashing", area: "Roof Planes & Sections", count: "Drains & Penetrations" },
    autoPresets: [
      { id: "roof_all", label: "Roofing AI (Jev + Docs)", hint: "Detect roof planes, drains/scuppers, slopes, and assemblies with Jev" },
    ],
    emptyTakeoffHint: "Use Roof Polygon, Roof Plane, Ridge/Valley, or Penetration tools to measure this sheet.",
    selectItemHint: "Select a measured roof area, edge run, or penetration to adjust pitch, condition, or delete it.",
  },
};

export function getTradeStudioConfig(trade?: Trade | null): TradeStudioConfig {
  return STUDIO_CONFIGS[trade === "roofing" ? "roofing" : "drywall"];
}

export function applyToolOverrides(groups: { name: string; tools: ToolDef[] }[], trade?: Trade | null) {
  const overrides = getTradeStudioConfig(trade).toolOverrides;
  if (!Object.keys(overrides).length) return groups;
  return groups.map((g) => ({
    ...g,
    tools: g.tools.map((t) => (overrides[t.id] ? { ...t, ...overrides[t.id] } : t)),
  }));
}

const VALID_SCALE_SOURCES = new Set<Sheet["scale_source"]>(["none", "detected", "preset", "calibrated", "ai"]);

/** Adapt a Roofing page row into the shared Takeoff Studio Sheet shape. */
export function roofPageToSheet(p: RoofDocumentPage): Sheet {
  const src = p.scale_source && VALID_SCALE_SOURCES.has(p.scale_source as Sheet["scale_source"])
    ? (p.scale_source as Sheet["scale_source"])
    : "none";
  return {
    id: p.id,
    project_id: p.project_id,
    file_id: p.document_id,
    page_index: p.page_number - 1,
    number: p.drawing_number || `P-${p.page_number}`,
    title: p.extracted_title || "",
    width: p.width,
    height: p.height,
    dpi: p.dpi,
    scale_text: p.scale_text || null,
    pixels_per_foot: p.pixels_per_foot ?? null,
    scale_source: src,
    scale_verified: !!p.scale_verified,
    wall_height_ft: null,
    wall_height_note: p.default_pitch || null,
    discipline: "Roofing",
    sheet_type: p.classification?.detected_page_type || null,
    sort_order: p.page_number,
    walls_complete: false,
  };
}

/** Adapt a Roofing condition into the shared Classification layer shape. */
export function roofConditionToClassification(c: RoofCondition): Classification {
  return {
    id: c.id,
    project_id: c.project_id,
    name: c.name,
    kind: c.kind,
    color: c.color,
    height_ft: 0,
    sides: 1,
    layers: 1,
    board_width_ft: 4,
    board_length_ft: 8,
    waste_pct: c.waste_pct,
    stud_spacing_in: 16,
    include_framing: false,
    sort_order: c.sort_order,
    tag: c.tag || "",
    notes: c.assembly_spec || "",
    source: "manual",
    opening_width_ft: null,
    opening_height_ft: null,
    deduct_from_id: null,
    schedule_qty: null,
    is_drywall: null,
    drywall_prob: null,
    drywall_proof: null,
    build: c.pitch ? { sides: [], framing: { include: false, spacing_in: 0 }, pitch: c.pitch } as unknown as Classification["build"] : null,
  };
}

/** Adapt a Roofing takeoff item into the shared TakeoffItem canvas shape. */
export function roofItemToTakeoffItem(it: RoofTakeoffItem): TakeoffItem {
  return {
    id: it.id,
    sheet_id: it.page_id,
    classification_id: it.condition_id,
    kind: it.kind,
    points: it.points,
    holes: it.holes || [],
    quantity: it.surface_quantity ?? it.quantity,
    evidence: {
      source: "manual",
      ...(it.evidence || {}),
      roof_pitch: it.pitch || undefined,
      slope_factor: it.slope_factor,
      plan_quantity: it.quantity ?? undefined,
      surface_quantity: it.surface_quantity ?? undefined,
      approval_status: it.approval_status || "draft",
      rule_version: it.rule_version ?? undefined,
      level_id: it.level_id ?? undefined,
      assembly_id: it.assembly_id ?? undefined,
      scope: it.scope || "new",
      edge_role: it.edge_role ?? undefined,
      parapet_height_ft: it.parapet_height_ft ?? undefined,
    } as TakeoffItem["evidence"],
    created_at: it.created_at,
  };
}

/** Adapt Roofing per-sheet summaries into the shared QuantityDrawer SheetSummary shape. */
export function roofSummaryToSheetSummaries(list: RoofSheetSummary[]): SheetSummary[] {
  return list.map((s) => ({
    sheet_id: s.sheet_id,
    number: s.number,
    title: s.title,
    rows: s.rows.map((r) => ({
      classification_id: r.condition_id,
      name: r.name,
      tag: r.tag,
      color: r.color,
      kind: r.kind,
      unit: r.unit,
      item_count: r.item_count,
      quantity: r.surface_quantity,
      missing_scale: r.missing_scale,
      wall_sqft: r.surface_quantity,
      board_sqft: r.total_with_waste,
      board_size: r.pitch || "0:12",
      board_sheets: r.squares, // Displayed as Roofing Squares in Roofing QuantityDrawer columns
      studs: 0,
      track_lf: 0,
      screws: 0,
      tape_lf: 0,
      mud_buckets: 0,
      openings_deducted_sqft: 0,
      opening_qty: 0,
    })),
  }));
}

/** Convert Roofing extracted entities (with bounding boxes) into shared Viewer WallOverlay highlights. */
export function roofDetailToOverlays(detail: RoofPageDetail | null, enabled: boolean) {
  if (!detail || !enabled) return [];
  return detail.entities
    .filter((e) => Array.isArray(e.bbox) && e.bbox.length === 4)
    .map((e) => {
      const [x0, y0, x1, y1] = e.bbox as number[];
      return {
        id: e.id,
        tag: e.label,
        color: e.category === "geometry" ? "#eab308" : e.category === "assembly" ? "#38bdf8" : "#22c55e",
        box: [x0, y0, x1, y1] as [number, number, number, number],
        kind: e.entity_type,
        detection: [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]] as [number, number][][],
        boundaries: [],
        flagged: !e.verified,
        removed: false,
      };
    });
}
