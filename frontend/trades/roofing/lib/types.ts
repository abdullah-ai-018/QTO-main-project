import type { Kind } from "@/lib/types";

export interface RoofingConditionType {
  key: string;
  label: string;
  kind: Kind;
  unit: string;
  color: string;
  category: string;
  roof_system: string;
  edge_role: string | null;
  default_scope: string;
  hint: string;
}

export interface ConfirmRuleDefinition {
  key: string;
  label: string;
  category: string;
  description: string;
  allowed_units: string[];
}

export interface RoofingConditionTypesResponse {
  types: RoofingConditionType[];
  pitch_options: string[];
  scopes: string[];
  confirm_rule_definitions: ConfirmRuleDefinition[];
}

export interface RoofingRuleEntry {
  label: string;
  category: string;
  description: string;
  allowed_units: string[];
  status: "pending_confirmation" | "confirmed" | "rejected";
  value: string | number | Record<string, unknown> | null;
  unit: string | null;
  confirmed_by: string | null;
  confirmed_at: string | null;
  note: string;
}

export interface RoofingRuleProfile {
  id: string;
  scope: "company" | "project";
  version: number;
  name: string;
  rules: Record<string, RoofingRuleEntry>;
  pending_confirmations: number;
}

export interface RoofingSheetMeta {
  sheet_id: string;
  project_id: string;
  detected_page_type: string;
  drawing_number: string;
  extracted_title: string;
  revision_identifier: string;
  classification_confidence: number;
  detection_source: string;
  review_status: string;
  roof_system: string | null;
  default_pitch: string | null;
  is_superseded: boolean;
  superseded_by_sheet_id: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_note: string;
}

export interface RoofingLevel {
  id: string;
  project_id: string;
  name: string;
  code: string;
  roof_system: "pitched" | "flat" | "mixed";
  elevation_ft: number | null;
  parapet_height_ft: number | null;
  overhang_width_ft: number | null;
  downspout_height_ft: number | null;
  default_pitch: string | null;
  source_sheet_id: string | null;
  sort_order: number;
  notes: string;
}

export interface RoofingProduct {
  id: string;
  org_id: string;
  project_id: string | null;
  name: string;
  category: string;
  manufacturer: string;
  sku: string;
  unit: string;
  coverage_qty: number | null;
  coverage_unit: string | null;
  roll_width_in: number | null;
  roll_length_ft: number | null;
  board_width_ft: number | null;
  board_length_ft: number | null;
  bundle_coverage_sqft: number | null;
  lap_pct: number;
  packaging_unit: string;
  units_per_package: number | null;
  min_order_qty: number | null;
  confirmed_waste_pct: number | null;
  coverage_verified: boolean;
  verified_by: string | null;
  verified_at: string | null;
  notes: string;
}

export interface RoofingMaterialLayer {
  id: string;
  assembly_id: string;
  product_id: string | null;
  layer_order: number;
  role: string;
  material_name: string;
  thickness: string;
  r_value: number | null;
  confirmed_waste_pct: number | null;
  rule_key: string | null;
  notes: string;
}

export interface RoofingAssembly {
  id: string;
  project_id: string;
  code: string;
  name: string;
  roof_system: string;
  scope: string;
  attachment_method: string;
  spec_section: string;
  confirmed_waste_pct: number | null;
  source_sheet_id: string | null;
  source_revision: string;
  verified: boolean;
  verified_by: string | null;
  verified_at: string | null;
  notes: string;
  layers: RoofingMaterialLayer[];
}

export interface RoofingItemConfig {
  item_id: string;
  project_id: string;
  sheet_id: string;
  condition_type: string;
  level_id: string | null;
  assembly_id: string | null;
  scope: "new" | "demo" | "existing_to_remain";
  edge_role: string | null;
  pitch: string | null;
  secondary_pitch: string | null;
  valley_angle_deg: number | null;
  parapet_height_ft: number | null;
  overhang_width_ft: number | null;
  downspout_height_ft: number | null;
  ice_water_width_in: number | null;
  waste_pct_override: number | null;
  waste_confirmed: boolean;
  slope_factor: number;
  surface_quantity: number | null;
  rule_version: number;
  approval_status: "confirmed" | "pending" | "approved" | "rejected";
  approved_by: string | null;
  approved_at: string | null;
  rejection_reason: string;
  ai_suggestion: Record<string, unknown> | null;
}

export interface RoofingCalculation {
  id: string;
  project_id: string;
  sheet_id: string;
  item_id: string;
  level_id: string | null;
  assembly_id: string | null;
  product_id: string | null;
  rule_profile_id: string | null;
  rule_version: number;
  component_key: string;
  material_name: string;
  category: string;
  scope: string;
  unit: string;
  gross_quantity: number | null;
  deductions_quantity: number;
  net_quantity: number | null;
  slope_factor: number;
  surface_quantity: number | null;
  waste_pct: number | null;
  waste_quantity: number | null;
  total_quantity: number | null;
  coverage_per_unit: number | null;
  packaging_unit: string;
  order_quantity: number | null;
  calc_status: "confirmed" | "pending" | "approved" | "rejected" | "stale" | "invalidated";
  pending_reasons: string[];
  missing_inputs: string[];
  formula: string;
  source_refs: Record<string, unknown>;
  calculated_at: string | null;
}

export interface RoofingReviewIssue {
  id: string;
  project_id: string;
  sheet_id: string | null;
  item_id: string | null;
  assembly_id: string | null;
  rule_profile_id: string | null;
  issue_type: string;
  severity: string;
  status: "open" | "resolved" | "dismissed";
  title: string;
  description: string;
  required_action: string;
  affected_items: string[];
  source_evidence: Record<string, unknown>;
  resolution_note: string;
  resolved_by: string | null;
  resolved_at: string | null;
}

export interface RoofingExtractedEntity {
  id: string;
  sheet_id: string;
  page_number: number;
  category: string;
  entity_type: string;
  label: string;
  normalized_value: string;
  raw_text: string;
  bbox: number[] | null;
  source_type: string;
  confidence: number;
  verified: boolean;
  details: Record<string, unknown>;
}

export interface RoofingSheetReference {
  id: string;
  source_sheet_id: string;
  source_page_number: number;
  reference_type: string;
  reference_label: string;
  target_drawing_number: string | null;
  target_sheet_id: string | null;
  status: string;
  evidence_text: string;
  confidence: number;
}

export interface RoofingWorkspaceBundle {
  project_id: string;
  rule_profile: RoofingRuleProfile;
  sheets_meta: RoofingSheetMeta[];
  levels: RoofingLevel[];
  products: RoofingProduct[];
  assemblies: RoofingAssembly[];
  item_configs: RoofingItemConfig[];
  calculations: RoofingCalculation[];
  open_issues: RoofingReviewIssue[];
  entities: RoofingExtractedEntity[];
  references: RoofingSheetReference[];
}

export interface RoofingMarkingProposal {
  component: string;
  condition_type: string;
  edge_role: string | null;
  scope: "new" | "demo" | "existing_to_remain";
  roof_system: string | null;
  suggested_pitch: string | null;
  suggested_parapet_height_ft: number | null;
  confidence: number;
  reason: string;
  requires_confirmation: boolean;
  detection_source: string;
  ai_status: string;
  ai_error: string | null;
  ai_error_code: string | null;
  source_sheet?: string;
  page_number?: number;
  bbox?: number[] | null;
  missing_inputs?: string[];
  candidates: { component: string; condition_type: string; confidence: number }[];
}

export interface RoofingAuditEvent {
  id: string;
  entity_type: string;
  entity_id: string;
  action: string;
  actor_email: string;
  reason: string;
  created_at: string | null;
}

export interface RoofingBoqLine {
  calc_id: string;
  item_id: string;
  sheet_id: string;
  sheet_number: string;
  sheet_title: string;
  category: string;
  level_id: string | null;
  level_name: string;
  roof_plane_label: string;
  kind: string;
  component_key: string;
  assembly_id: string | null;
  assembly_code: string;
  assembly_name: string;
  assembly_verified: boolean;
  material_name: string;
  scope: string;
  edge_role: string | null;
  pitch: string;
  gross_quantity: number | null;
  deduction_quantity: number;
  net_quantity: number | null;
  slope_factor: number;
  surface_quantity: number | null;
  waste_pct: number | null;
  waste_quantity: number | null;
  total_quantity: number | null;
  unit: string;
  product_name: string;
  manufacturer: string;
  coverage_per_unit: number | null;
  packaging_unit: string;
  order_quantity: number | null;
  rule_version: number;
  calc_status: string;
  is_pending: boolean;
  is_existing_to_remain: boolean;
  include_in_approved_totals: boolean;
  pending_reasons: string[];
  missing_inputs: string[];
  formula: string;
}

export interface RoofingBoqResponse {
  project: {
    id: string;
    name: string;
    client: string;
    rule_version: number;
    exported_at: string;
  };
  summary: {
    total_items: number;
    approved_items: number;
    confirmed_items: number;
    pending_items: number;
    rejected_items: number;
    total_boq_lines: number;
    pending_boq_lines: number;
    approved_boq_lines: number;
    existing_to_remain_lines: number;
    stale_historical_snapshots: number;
    open_issues_count: number;
    unconfirmed_rules_count: number;
    final_approved_totals: Record<string, number>;
    final_order_totals: Record<string, number>;
  };
  groups: {
    by_category: { group: string; line_count: number; pending_count: number; approved_count: number; totals_by_unit: Record<string, number> }[];
    by_level: { group: string; line_count: number; pending_count: number; approved_count: number; totals_by_unit: Record<string, number> }[];
    by_plane: { group: string; line_count: number; pending_count: number; approved_count: number; totals_by_unit: Record<string, number> }[];
    by_assembly: { group: string; line_count: number; pending_count: number; approved_count: number; totals_by_unit: Record<string, number> }[];
    by_scope: { group: string; line_count: number; pending_count: number; approved_count: number; totals_by_unit: Record<string, number> }[];
  };
  lines: RoofingBoqLine[];
  material_breakdown: {
    category: string;
    scope: string;
    material_name: string;
    unit: string;
    product_name: string;
    manufacturer: string;
    coverage_per_unit: number | null;
    packaging_unit: string;
    line_count: number;
    net_quantity: number | null;
    waste_quantity: number | null;
    total_quantity: number | null;
    order_quantity: number | null;
    is_pending: boolean;
    pending_reasons: string[];
  }[];
  pending_items: RoofingBoqLine[];
  open_issues: { id: string; sheet_number: string; issue_type: string; severity: string; title: string; description: string; required_action: string }[];
  rules: { key: string; label: string; category: string; status: string; value: unknown; unit: string | null; confirmed_by: string | null; note: string }[];
}
