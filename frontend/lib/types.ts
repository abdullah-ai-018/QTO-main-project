export type Kind = "linear" | "area" | "count";
export type Point = [number, number];
export type Trade = "drywall" | "roofing";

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
  trade?: Trade;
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

/** "waiting" is only used by the client's fallback (the backend sends done, running or failed). */
export type ProcessingStepState = "done" | "running" | "failed" | "waiting";

/** One step of a PDF's processing: state and a message for the progress popup. */
export interface ProcessingStep {
  key: string;
  label: string;
  state: ProcessingStepState;
  message: string | null;
}

/** GET /projects/{id}/processing: the project gate, and each PDF's own gate and steps. */
export interface ProcessingGate {
  processing_done: boolean;
  files: {
    file_id: string;
    filename: string;
    processing_done: boolean;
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
  quantity_review?: { verified: boolean; by: string; at: string };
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

// ---------------------------------------------------------------------------
// Roofing Trade Document Intelligence Types (Phase 1)
// ---------------------------------------------------------------------------

export const ROOF_PAGE_CATEGORIES = [
  "Roof Plan",
  "Roof Framing Plan",
  "Roof Demolition Plan",
  "Roof Assembly Schedule",
  "Roof Detail",
  "Building Section",
  "Building Elevation",
  "Roof Drainage Plan",
  "Roofing Specification",
  "General Architectural Plan",
  "Other / Unknown",
] as const;

export type RoofPageCategory = (typeof ROOF_PAGE_CATEGORIES)[number];
export type RoofReviewStatus = "unverified" | "needs_review" | "verified" | "corrected";

export interface RoofProcessingStep {
  key: string;
  label: string;
  state: ProcessingStepState;
  message: string;
}

export interface RoofDocument {
  id: string;
  project_id: string;
  filename: string;
  size_bytes: number;
  sha256: string;
  page_count: number;
  pages_done: number;
  status: string;
  error?: string | null;
  replaces_id?: string | null;
  revision_label?: string | null;
  is_duplicate?: boolean;
  restored?: "restored" | "already_here" | null;
  ocr_pending: number;
  processing_done: boolean;
  processing_steps: RoofProcessingStep[];
  created_at: string;
  updated_at: string;
}

export interface RoofPageClassification {
  id: string;
  project_id: string;
  document_id: string;
  page_id: string;
  page_number: number;
  detected_page_type: RoofPageCategory | string;
  extracted_title: string;
  drawing_number: string;
  revision_identifier: string;
  classification_confidence: number;
  detection_source: string;
  review_status: RoofReviewStatus | string;
  evidence?: Record<string, unknown> | null;
  corrected_by?: string | null;
  corrected_at?: string | null;
  correction_history: {
    at: string;
    by: string;
    from_page_type: string;
    to_page_type: string;
    from_drawing_number?: string;
    to_drawing_number?: string;
    from_title?: string;
    to_title?: string;
    review_status: string;
    note?: string;
  }[];
  created_at: string;
  updated_at: string;
}

export interface RoofExtractedEntity {
  id: string;
  project_id: string;
  document_id: string;
  page_id: string;
  page_number: number;
  category: "geometry" | "terminology" | "assembly" | "specification" | string;
  entity_type: string;
  label: string;
  normalized_value: string;
  raw_text: string;
  confidence: number;
  source_type: string;
  verified: boolean;
  bbox?: number[] | null;
  details: Record<string, unknown>;
  created_at: string;
}

export interface RoofDocumentReference {
  id: string;
  project_id: string;
  document_id: string;
  source_page_id: string;
  source_page_number: number;
  reference_type: string;
  reference_label: string;
  target_drawing_number?: string | null;
  target_sheet_key?: string | null;
  target_identifier?: string | null;
  target_page_id?: string | null;
  status: "pending" | "resolved" | "ambiguous" | string;
  evidence_text: string;
  bbox?: number[] | null;
  confidence: number;
  created_at: string;
}

export interface RoofDocumentPage {
  id: string;
  project_id: string;
  document_id: string;
  page_number: number;
  width: number;
  height: number;
  dpi: number;
  drawing_number: string;
  extracted_title: string;
  revision_identifier: string;
  scale_text?: string | null;
  pixels_per_foot?: number | null;
  scale_source?: string;
  scale_verified?: boolean;
  default_pitch?: string | null;
  ocr_status: string;
  ocr_engine?: string | null;
  ocr_error?: string | null;
  ocr_text_count: number;
  text_source: string;
  processing_status: string;
  classification?: RoofPageClassification | null;
  entity_counts: Record<string, number>;
  reference_count: number;
  created_at: string;
  updated_at: string;
}

export interface RoofPageDetail {
  page: RoofDocumentPage;
  entities: RoofExtractedEntity[];
  outbound_references: RoofDocumentReference[];
  inbound_references: RoofDocumentReference[];
  text_preview: string;
}

export interface RoofProcessingGate {
  processing_done: boolean;
  documents: {
    document_id: string;
    filename: string;
    status: string;
    page_count: number;
    processing_done: boolean;
    error?: string | null;
    steps: RoofProcessingStep[];
  }[];
}

export interface RoofContextSearchHit {
  id: string;
  document_id: string;
  page_id: string;
  page_number: number;
  sheet_number?: string | null;
  title?: string | null;
  text: string;
  source?: string | null;
  confidence?: number | null;
}

export interface RoofCondition {
  id: string;
  project_id: string;
  name: string;
  kind: Kind;
  roof_system?: string | null;
  scope?: string;
  edge_role?: string | null;
  color: string;
  tag?: string | null;
  pitch?: string | null;
  parapet_height_ft?: number | null;
  waste_pct: number;
  assembly_spec: string;
  sort_order: number;
  created_at: string;
}

export interface RoofLevel {
  id: string;
  project_id: string;
  name: string;
  code: string;
  roof_system: string;
  elevation_ft?: number | null;
  parapet_height_ft?: number | null;
  default_pitch?: string | null;
  source_page_id?: string | null;
  sort_order: number;
  notes: string;
}

export interface RoofMaterialLayer {
  id: string;
  assembly_id: string;
  product_id?: string | null;
  layer_order: number;
  role: string;
  material_name: string;
  thickness: string;
  r_value?: number | null;
  waste_pct_override?: number | null;
  rule_key?: string | null;
  notes: string;
}

export interface RoofAssembly {
  id: string;
  project_id: string;
  code: string;
  name: string;
  roof_system: string;
  scope: string;
  attachment_method: string;
  spec_section: string;
  source_page_id?: string | null;
  source_revision: string;
  verified: boolean;
  notes: string;
  layers: RoofMaterialLayer[];
}

export interface RoofCalculationResult {
  id: string;
  project_id: string;
  page_id: string;
  takeoff_item_id: string;
  level_id?: string | null;
  assembly_id?: string | null;
  product_id?: string | null;
  rule_profile_id?: string | null;
  rule_version: number;
  material_name: string;
  unit: string;
  gross_quantity?: number | null;
  deductions_quantity: number;
  net_quantity?: number | null;
  slope_factor: number;
  surface_quantity?: number | null;
  waste_pct: number;
  waste_quantity?: number | null;
  total_quantity?: number | null;
  coverage_per_unit?: number | null;
  packaging_unit: string;
  order_quantity?: number | null;
  formula: string;
  source_refs: {
    pending_reasons?: string[];
    measurement_method?: string;
    edge_role?: string;
    pitch?: string;
    [key: string]: unknown;
  };
  approval_status: string;
  calculated_at: string;
}

export interface RoofReviewIssue {
  id: string;
  project_id: string;
  document_id?: string | null;
  page_id?: string | null;
  takeoff_item_id?: string | null;
  assembly_id?: string | null;
  rule_profile_id?: string | null;
  issue_type: string;
  severity: "info" | "warning" | "blocking" | string;
  status: "open" | "resolved" | "dismissed" | string;
  title: string;
  description: string;
  required_action: string;
  affected_items: string[];
  source_evidence: Record<string, unknown>;
  resolution_note: string;
  created_at: string;
}

export interface RoofAiStatus {
  project_id: string;
  provider: {
    configured?: boolean;
    provider?: string;
    model?: string;
    status?: string;
    error_code?: string | null;
    error_message?: string | null;
    [key: string]: unknown;
  };
  open_ai_issues: number;
}

export interface RoofMarkingInterpret {
  page_id: string;
  item_id?: string | null;
  component: string;
  edge_role?: string | null;
  scope: "new" | "demo" | string;
  roof_system?: string | null;
  suggested_pitch?: string | null;
  suggested_parapet_height_ft?: number | null;
  suggested_condition_id?: string | null;
  suggested_assembly_id?: string | null;
  confidence: number;
  requires_confirmation: boolean;
  detection_source: string;
  ai_status: string;
  ai_error?: string | null;
  ai_error_code?: string | null;
  reason: string;
  candidates: { component: string; confidence: number }[];
  nearby_evidence: { text: string; box: number[]; distance_px: number }[];
  cross_sheet_evidence: string;
}

export interface RoofBoqLine {
  calc_id: string;
  takeoff_item_id: string;
  page_id: string;
  sheet_number: string;
  sheet_title: string;
  category: string;
  level_id?: string | null;
  level_name: string;
  roof_plane_label: string;
  kind: Kind;
  assembly_id?: string | null;
  assembly_code: string;
  assembly_name: string;
  assembly_verified: boolean;
  material_name: string;
  scope: string;
  edge_role?: string | null;
  pitch: string;
  gross_quantity?: number | null;
  deduction_quantity: number;
  net_quantity?: number | null;
  slope_factor: number;
  surface_quantity?: number | null;
  waste_pct: number;
  waste_quantity?: number | null;
  total_quantity?: number | null;
  order_quantity?: number | null;
  unit: string;
  product_id?: string | null;
  product_name: string;
  manufacturer: string;
  coverage_per_unit?: number | null;
  packaging_unit: string;
  rule_version: number;
  approval_status: string;
  is_pending: boolean;
  pending_reasons: string[];
  is_layer_row: boolean;
  include_in_material: boolean;
  measurement_method: string;
  formula: string;
  calculated_at: string;
}

export interface RoofBoqOut {
  project: Record<string, unknown>;
  summary: {
    total_items: number;
    approved_items: number;
    pending_items: number;
    draft_items: number;
    rejected_items: number;
    total_boq_lines: number;
    pending_boq_lines: number;
    approved_boq_lines: number;
    stale_historical_snapshots: number;
    open_issues_count: number;
    unconfirmed_rules_count: number;
  };
  groups: Record<string, { group: string; line_count: number; pending_count: number; approved_count: number; totals_by_unit: Record<string, number> }[]>;
  lines: RoofBoqLine[];
  material_breakdown: {
    category: string;
    scope: string;
    material_name: string;
    unit: string;
    product_name: string;
    manufacturer: string;
    coverage_per_unit?: number | null;
    packaging_unit: string;
    line_count: number;
    net_quantity?: number | null;
    waste_quantity?: number | null;
    total_quantity?: number | null;
    order_quantity?: number | null;
    is_pending: boolean;
    pending_reasons: string[];
  }[];
  pending_items: RoofBoqLine[];
  open_issues: { id: string; sheet_number: string; issue_type: string; severity: string; title: string; description: string; required_action: string }[];
  rules: { key: string; label: string; category: string; status: string; value?: unknown; unit?: string | null }[];
}

export interface RoofTakeoffItem {
  id: string;
  project_id: string;
  page_id: string;
  condition_id: string;
  level_id?: string | null;
  assembly_id?: string | null;
  kind: Kind;
  scope?: string;
  edge_role?: string | null;
  points: Point[];
  holes: Point[][];
  quantity: number | null;
  pitch?: string | null;
  parapet_height_ft?: number | null;
  slope_factor: number;
  surface_quantity: number | null;
  rule_version?: number | null;
  approval_status?: string;
  evidence?: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
}

export interface RoofSummaryRow {
  condition_id: string;
  name: string;
  tag: string;
  color: string;
  kind: Kind;
  unit: string;
  item_count: number;
  plan_quantity: number;
  surface_quantity: number;
  squares: number;
  pitch?: string | null;
  waste_pct: number;
  total_with_waste: number;
  missing_scale: boolean;
}

export interface RoofSheetSummary {
  sheet_id: string;
  number: string;
  title: string;
  rows: RoofSummaryRow[];
}
