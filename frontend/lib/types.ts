export type Kind = "linear" | "area" | "count";
export type Point = [number, number];

export interface User {
  id: string;
  org_id: string;
  email: string;
  name: string;
  role: string;
}

export interface ProjectSettings {
  screws_per_sqft: number;
  tape_ft_per_1000_sqft: number;
  mud_buckets_per_1000_sqft: number;
}

export interface Project {
  id: string;
  name: string;
  client: string;
  address: string;
  bid_due_date: string | null;
  status: string;
  settings: ProjectSettings;
  created_at: string;
  updated_at: string;
  sheet_count: number;
}

export interface PlanFile {
  id: string;
  project_id: string;
  filename: string;
  size_bytes: number;
  status: "uploaded" | "processing" | "ready" | "failed";
  error: string | null;
  page_count: number;
  pages_done: number;
  created_at: string;
}

export interface Sheet {
  id: string;
  project_id: string;
  file_id: string;
  page_index: number;
  number: string;
  title: string;
  width: number;
  height: number;
  dpi: number;
  scale_text: string | null;
  pixels_per_foot: number | null;
  scale_source: "none" | "detected" | "preset" | "calibrated" | "ai";
  sort_order: number;
  discipline: string | null;
  sheet_type: string | null;
  walls_complete: boolean;
}

export interface TrainingStats {
  sheets_labeled: number;
  sheets_complete: number;
  walls: number;
  not_walls: number;
  manual_walls: number;
}

export type AiKind = "sheet_info" | "wall_types" | "door_schedule";

export interface AiRun {
  id: string;
  project_id: string;
  sheet_id: string | null;
  kind: AiKind;
  status: "queued" | "running" | "done" | "failed" | "applied";
  rect: number[] | null;
  result: Record<string, any> | null; // eslint-disable-line @typescript-eslint/no-explicit-any
  error: string | null;
  model: string | null;
  input_tokens: number;
  output_tokens: number;
  created_at: string;
}

export interface AiStatus {
  enabled: boolean;
  model: string;
  effort: string;
  wall_check: string[]; // providers that will check walls: "claude", "gemini"
  gemini_model: string | null;
}

export interface AiVote {
  provider: string;
  model: string;
  is_wall: boolean;
  is_drywall: boolean;
  type_tag: string | null;
  type_id: string | null;
  confidence: "high" | "medium" | "low";
  reason: string;
}

export type WallVerdict = "wall" | "not_wall" | "not_drywall" | "review";

export interface AiWallDecision {
  index: number;
  verdict: WallVerdict;
  why: string;
  classification_id: string | null;
  votes: AiVote[];
  trace?: WallTrace[]; // the tagged wall(s) this segment was traced into
}

/** Proof stored on a takeoff item: how it was found and who approved or changed it. */
export interface Evidence {
  source: "vector" | "raster" | "manual" | string;
  detect_run_id?: string;
  approved_by?: string;
  approved_at?: string;
  geometry?: { drawn_as: string | null; thickness_in?: number; length_ft?: number; area_sqft?: number; width_in?: number;
    points: Point[]; moved: boolean };
  tag?: { text: string; at: Point | null; matched_type: boolean };
  wall_type?: { id: string; tag: string; name: string; from: string; notes: string;
    drywall?: DrywallProof & { is_drywall: boolean | null } };
  ai?: { check_run_id: string; verdict: WallVerdict; why: string; votes: AiVote[]; overridden: boolean;
    trace?: WallTrace[] };
  note?: string;
  room_name?: string;
  history?: { at: string; by: string; action: string }[];
}

/** A condition the AI proposes; same fields as a new Classification plus `exists`. */
export type ClassificationDraft = Omit<Classification, "id" | "project_id" | "sort_order"> & { exists?: boolean };

export interface Classification {
  id: string;
  project_id: string;
  name: string;
  kind: Kind;
  color: string;
  height_ft: number;
  sides: number;
  layers: number;
  board_width_ft: number;
  board_length_ft: number;
  waste_pct: number;
  stud_spacing_in: number;
  include_framing: boolean;
  sort_order: number;
  tag: string;
  notes: string;
  source: "manual" | "ai";
  opening_width_ft: number | null;
  opening_height_ft: number | null;
  deduct_from_id: string | null;
  schedule_qty: number | null;
  /** Drywall scope from the legend (Jev, above 85%) or by hand. null = not decided. */
  is_drywall: boolean | null;
  drywall_prob: number | null;
  drywall_proof: DrywallProof | null;
}

export interface DrywallProof {
  legend_line?: string;
  prob?: number;
  threshold?: number;
  model?: string | null;
  by?: string;
  at?: string;
  manual?: boolean;
}

export interface DrywallTypesResult {
  decided: number;
  manual: number;
  unanswered: string[];
  model: string | null;
  classifications: Classification[];
}

export interface WallTrace {
  seed: number;
  tag: string;
  segments: number[];
  length_ft: number;
}

export interface TakeoffItem {
  id: string;
  sheet_id: string;
  classification_id: string;
  kind: Kind;
  points: Point[];
  quantity: number | null;
  evidence?: Evidence | null;
  holes?: Point[][] | null;
  created_at: string;
}

export interface SummaryRow {
  classification_id: string;
  name: string;
  kind: Kind;
  color: string;
  unit: string;
  quantity: number;
  item_count: number;
  missing_scale: boolean;
  wall_sqft: number;
  board_sqft: number;
  board_sheets: number;
  board_size: string;
  studs: number;
  track_lf: number;
  screws: number;
  tape_lf: number;
  mud_buckets: number;
  openings_deducted_sqft: number;
  opening_qty: number | null;
}

export interface Summary {
  rows: SummaryRow[];
  totals: Record<string, number>;
  settings: ProjectSettings;
}
