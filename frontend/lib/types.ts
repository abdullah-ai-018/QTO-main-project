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
  /** The trades this job is bid on, e.g. ["drywall", "flooring"]. Only these are offered inside the project. */
  trades: string[];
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
  /** The PDF this upload replaces: it stays in use until this one is ready. */
  replaces_id?: string | null;
  /** "restored": this PDF was read here before and its earlier work came back; "already_here": it is in use. */
  restored?: "restored" | "already_here" | null;
  restored_walls?: number | null;
  /** The backend's gate for this PDF: true once every step of its processing is finished. */
  processing_done?: boolean;
  /** The backend's steps for this PDF, shown in the processing popup. */
  processing_steps?: ProcessingStep[];
  created_at: string;
}

/** "waiting" is only used by the client's fallback (backend sends done/completed, running, queued, warning or failed). */
export type ProcessingStepState = "done" | "completed" | "running" | "queued" | "warning" | "failed" | "waiting";

/** One step of a PDF's processing: state and a message for the progress popup. */
export interface ProcessingStep {
  key: string;
  label: string;
  state: ProcessingStepState;
  message: string | null;
  error?: string | null;
}

export interface IdentifiedTradeSheet {
  sheet_id: string;
  sheet_number: string;
  title: string;
  page_number: number;
  category: string;
  confidence?: number;
}

export interface TradePipelineState {
  trade: string;
  label: string;
  status: "queued" | "running" | "completed" | "warning" | "failed";
  ready_to_open: boolean;
  can_retry: boolean;
  attempts?: number;
  error: string | null;
  warnings: string[];
  identified_sheets: IdentifiedTradeSheet[];
  stages: ProcessingStep[];
}

/** GET /projects/{id}/processing: the project gate, shared steps, and each selected trade's independent pipeline. */
export interface ProcessingGate {
  processing_done: boolean;
  shared_done?: boolean;
  selected_trades?: string[];
  trades?: TradePipelineState[];
  files: {
    file_id: string;
    filename: string;
    processing_done: boolean;
    shared_done?: boolean;
    shared_steps?: ProcessingStep[];
    trade_pipelines?: TradePipelineState[];
    steps: ProcessingStep[];
    blocking?: unknown;
  }[];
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
  scale_verified: boolean;
  scale_verification?: ScaleVerification | null;
  sort_order: number;
  discipline: string | null;
  sheet_type: string | null;
  walls_complete: boolean;
  wall_height_ft?: number | null;
  wall_height_note?: string | null;
}

export type WallWorkflowStage = "pdf_upload" | "page_classification" | "wall_information" | "wall_identification"
  | "scale_verification" | "red_detection" | "gemini_annotation" | "claude_verification" | "estimator_review" | "final_results";

export type WallReviewAction = "keep" | "remove" | "change_type" | "reverify";

export interface ScaleVerification {
  method: "automatic" | "manual" | "preset" | "calibrated" | "unresolved" | "held";
  label?: string | null;
  reason?: string;
  evidence?: string;
  page_number?: number;
}

export interface WorkflowWallType {
  tag: string;
  color: string;
  description?: string | null;
  category?: string | null;
  material?: string | null;
  thickness?: string | null;
  assembly?: string | null;
  sheet_id: string;
  page_number: number;
  evidence?: string | Record<string, unknown> | null;
  requires_review?: boolean;
  conflicting_sources?: boolean;
}

export interface WorkflowWall {
  id: string;
  tag: string | null;
  color: string | null;
  wall_type: WorkflowWallType | null;
  detection_box: [number, number, number, number] | null;
  detection_paths: Point[][];
  confidence: number | null;
  evidence: string | Record<string, unknown> | null;
  annotation: { boundaries: Point[][]; centerline: Point[]; confidence: number | null; reason: string | null } | null;
  verification: { status: "verified" | "needs_review"; reason: string | null; issues: string[]; confidence: number | null } | null;
  requires_review: boolean;
  review_status: "pending" | "kept" | "removed";
  review_tag: string | null;
  review_type?: WorkflowWallType | null;
  history: { at: string; by: string; action: string; tag?: string | null; note?: string | null }[];
}

/** OCR state of one page: what happened to its text, and the last result. `pending` while a retry is queued or running. */
export interface OcrState {
  status: "read" | "read from cache" | "skipped: over the per-PDF limit" | "timed out" | "could not read" | null;
  reason?: string | null;
  seconds?: number | null;
  engine?: string | null;
  at?: string | null;
  pending?: boolean;
}

export interface WallWorkflow {
  sheet_id: string;
  file_id: string;
  page_number: number;
  page_kind: string | null;
  scale_verified: boolean;
  scale_verification?: ScaleVerification | null;
  pixels_per_foot?: number | null;
  red_ready: boolean;
  /** Tags Jev marked on this page (null while the page is not analysed); shown once the scale is verified and the height saved. */
  marks_found?: number | null;
  stage: WallWorkflowStage;
  status: "idle" | "rendering" | "queued" | "running" | "waiting_scale" | "failed" | "done";
  /** Set while the PDF is still being read: what the analysis waits for. */
  message?: string | null;
  error: string | null;
  progress: { completed: number; total: number } | null;
  coverage: { regions_checked: number; limited_regions: { box: number[]; reason: string }[]; callouts_found?: number; walls_linked?: number; tag_warning?: string } | null;
  rescanning?: boolean;
  wall_types: WorkflowWallType[];
  walls: WorkflowWall[];
}

export interface TrainingStats {
  sheets_labeled: number;
  sheets_complete: number;
  walls: number;
  not_walls: number;
  manual_walls: number;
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
  /** On the second face of a double-traced wall: the id of its first trace. */
  twin_of?: string;
  history?: { at: string; by: string; action: string }[];
}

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
  /** What the estimator chose to put on each side of this wall type (null = not chosen). */
  build?: WallBuild | null;
  /** What the legend puts on each side (board and layers): the materials form opens with it filled in. */
  legend_build?: WallBuild | null;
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

export interface WallTrace {
  seed: number;
  annotation_id?: number;
  tag: string;
  tag_at?: Point;
  tag_verified?: boolean;
  segments: number[];
  length_ft: number;
}

/** A markup drawn on a plan: a pen line, a highlight, a note or a picture. It has no quantity. */
export interface SheetMarkup {
  id: string;
  sheet_id: string;
  kind: "pen" | "highlight" | "note" | "image";
  points: Point[];
  color: string;
  text?: string | null;
  data?: string | null;
  created_at: string;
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

/* ---------- QTO Assistant ---------- */
export type AssistantStatus = "answered" | "clarification" | "no_answer" | "out_of_scope" | "other_trade" | "unavailable" | "not_ready";

export interface AssistantClarification {
  question: string;
  sheet_id: string | null;
  file_id: string | null;
}

export interface AssistantCitation {
  label: string;
  sheet_id: string | null;
  file_id: string | null;
  page_number: number | null;
  sheet_number: string;
  quote: string;
}

export interface AssistantStart {
  greeting: string;
  suggestions: string[];
  ready: boolean;
  note: string | null;
}

export interface AssistantReply {
  answer: string;
  status: AssistantStatus;
  citations: AssistantCitation[];
  suggestions: string[];
  clarification?: AssistantClarification | null;
  heightOptions?: AssistantHeightOption[];
  measure?: AssistantMeasureAction | null;
}

/** A height the saved context holds, copied from it (POST /projects/{id}/assistant/chat, height_options). */
export interface AssistantHeightOption {
  label: string;
  height_ft: number;
  source: "legend" | "section" | "traced" | "drawing";
  sheet: string | null;
  page: number | null;
  method: "printed" | "computed" | "measured" | "traced";
  tag: string;
  note: string;
}

/** Offered to an editor when a wall type has no legend or section height (measure_action). */
export interface AssistantMeasureAction {
  tag: string;
  sheet_id: string | null;
  item_ids: string[];
  /** Why a measurement is offered (several heights, a short wall, none printed, or asked for). */
  reason?: string;
  /** The traced walls a chosen height could be saved to. A run with parts would lose them. */
  runs?: AssistantMeasureRun[];
}

export interface AssistantMeasureRun {
  id: string;
  sheet: string;
  length_ft: number | null;
  height: string;
  split: boolean;
}

export interface AssistantHistoryTurn {
  role: "user" | "assistant";
  content: string;
  clarification?: AssistantClarification;
}

/** One chat bubble kept in the panel and in sessionStorage. */
export interface AssistantMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  status?: AssistantStatus;
  citations?: AssistantCitation[];
  suggestions?: string[];
  clarification?: AssistantClarification | null;
  heightOptions?: AssistantHeightOption[];
  measure?: AssistantMeasureAction | null;
  note?: string | null;
  greeting?: boolean;
  /** The question to send again when this message is a failure notice. */
  retry?: string;
  retryRequest?: { id: string; sheetId?: string; history: AssistantHistoryTurn[] };
}

/** A wall type from the project's legend, with the colour already chosen for it (null until its first wall is traced). */
export interface WallTakeoffTag {
  tag: string;
  description: string | null;
  category: string | null;
  material: string | null;
  color: string | null;
  requires_review: boolean;
  /** A wall type the estimator added because the legend does not have it. */
  custom?: boolean;
  /** What the legend prints for the sides: one-sided, the same board on both faces, or a different board on each. */
  sides?: { kind: "one_side" | "same_both" | "different" | "unknown"; label: string };
  /** What the legend says about the wall's height, worked out by the system from its text (check it). */
  height_hint?: "deck" | "ceiling" | "partial" | null;
}

/** One part of a wall with its own height; share is the fraction (0..1) of the wall's length. */
export interface WallPart {
  share: number;
  height_ft: number;
  height_label: string;
  source: "estimator" | "legend" | "room" | "section";
}

/** One wall height the sections show for a wall type (POST/GET /sheets/{id}/section-heights). */
export interface SectionHeightVariant {
  top: "deck" | "ceiling" | "partial" | "unknown";
  height_ft: number;
  label: string;
  method: "printed" | "computed" | "measured";
  confidence: number;
  sheet: string;
  page: number | null;
  note: string;
  sources: { sheet: string; page: number | null; method: string; note: string }[];
}

export interface SectionHeightsReply {
  tag: string;
  variants: SectionHeightVariant[];
  warnings: string[];
  cached: boolean;
  usage?: Record<string, unknown>;
  /** One line per section the estimator named: the height found there and its accuracy. */
  statements?: string[];
  sections?: string[];
}

export interface WallTakeoffNumbers {
  quantity: number;
  item_count: number;
  height_ft: number | null;
  wall_sqft: number;
  board_applies: boolean;
  sides_detail: { side: string; material: string | null; layers: number; sqft: number }[];
  material_variants?: { item_count: number; wall_sqft: number; faces: WallBuildSide[] }[];
  board_sqft: number;
  board_sheets: number;
  board_size: string;
  studs: number;
  track_lf: number;
  screws: number;
  tape_lf: number;
  mud_buckets: number;
  missing_scale: boolean;
}

export interface WallTakeoffRow extends WallTakeoffNumbers {
  classification_id: string;
  tag: string;
  name: string;
  color: string;
  layers: number;
  sides: number;
  framing: boolean;
  /** The legend's sides in words, for example "Two-sided, same board: 1 layer of 5/8" Type X GWB on each face". */
  legend_sides?: string;
  runs: {
    id: string; length_ft: number; wall_sqft: number; own_build: boolean; double: boolean; twin_id?: string;
    /** The height this wall uses and where it goes (ceiling, deck, floor to floor). */
    height_ft?: number; height_label?: string;
    /** The wall split into heights ("3 heights"), each with its length in feet; empty when it has one height. */
    parts?: (WallPart & { length_ft: number })[];
    /** How each quantity is counted, with the numbers: the formula an estimator would write. */
    calc?: { item: string; formula: string }[];
    /** A side that takes board has no material yet: the estimator is asked. */
    needs_material: boolean;
    /** The two sides carry different boards, so the wall should be double traced. */
    needs_double: boolean;
    /** "needs estimator input" when the PDF does not settle a face; input_needed says why. */
    flag?: string | null;
    input_needed?: string[];
    board_applies: boolean; sides_detail: { side: string; material: string | null; layers: number; sqft: number }[];
    board_sqft: number; board_sheets: number; board_size: string; studs: number; track_lf: number; screws: number; tape_lf: number; mud_buckets: number;
  }[];
  /** The same wall type counted across every floor of the project. */
  project: WallTakeoffNumbers;
}

export interface WallTakeoffTotals {
  wall_sqft?: number;
  board_sqft: number;
  board_sheets: number;
  studs: number;
  track_lf: number;
  screws: number;
  tape_lf: number;
  mud_buckets: number;
}

export interface WallTakeoff {
  palette: string[];
  tags: WallTakeoffTag[];
  height_ft: number | null;
  rows: WallTakeoffRow[];
  totals: { floor: WallTakeoffTotals; project: WallTakeoffTotals };
}

export interface WallRunReply {
  item: TakeoffItem;
  classification: Classification;
  takeoff: Omit<WallTakeoff, "palette" | "tags">;
}

export interface WallBuildSide {
  name: string;
  material: string | null;
  layers: number;
}

export interface WallBuild {
  sides: WallBuildSide[];
  framing: { include: boolean; spacing_in: number };
}

/** The materials this project's wall types print: the only ones the materials popup offers. */
export interface MaterialOptions {
  boards: string[];
  studs: string[];
  layers: number[];
}

export interface WallBuildReply {
  item: TakeoffItem;
  classification: Classification;
  takeoff: Omit<WallTakeoff, "palette" | "tags">;
}

/** One floor plan's quantities (GET /projects/{id}/summary/by-sheet). */
export interface SheetSummary {
  sheet_id: string;
  number: string;
  title: string;
  rows: (SummaryRow & { tag: string })[];
}

/** A thing the system could not settle (a missing height, an unverified scale, a face with no material) and the answers it offers. */
export type OpenQuestion = {
  id: string; kind: "height_missing" | "scale_unverified" | "wall_input" | "rated_not_deck";
  subject_type: string; subject_key: string; sheet_id: string | null; prompt: string;
  options: { label: string; value: Record<string, unknown> }[]; status: string;
};
