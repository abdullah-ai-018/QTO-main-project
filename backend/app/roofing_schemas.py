"""Strict Pydantic request/response schemas for Roofing PDF ingestion and document intelligence."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ROOF_PAGE_CATEGORIES = (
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
)

RoofPageCategory = Literal[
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
]

RoofReviewStatus = Literal["unverified", "needs_review", "verified", "corrected"]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RoofProcessingStepOut(BaseModel):
    key: str
    label: str
    state: Literal["done", "running", "failed", "waiting"]
    message: str


class RoofDocumentOut(ORM):
    id: str
    project_id: str
    filename: str
    size_bytes: int
    sha256: str
    page_count: int
    pages_done: int
    status: str
    error: str | None = None
    replaces_id: str | None = None
    revision_label: str | None = None
    is_duplicate: bool = False
    ai_status: str = "pending"
    ai_error: str | None = None
    restored: str | None = None
    ocr_pending: int = 0
    processing_done: bool = False
    processing_steps: list[RoofProcessingStepOut] = []
    created_at: datetime
    updated_at: datetime


class RoofPageClassificationOut(ORM):
    id: str
    project_id: str
    document_id: str
    page_id: str
    page_number: int
    detected_page_type: str
    extracted_title: str
    drawing_number: str
    revision_identifier: str
    classification_confidence: float
    detection_source: str
    review_status: str
    evidence: dict | None = None
    corrected_by: str | None = None
    corrected_at: datetime | None = None
    correction_history: list[dict] = []
    created_at: datetime
    updated_at: datetime


class RoofClassificationPatch(BaseModel):
    detected_page_type: RoofPageCategory
    review_status: Literal["verified", "corrected"] = "corrected"
    drawing_number: str | None = Field(default=None, max_length=64)
    extracted_title: str | None = Field(default=None, max_length=255)
    revision_identifier: str | None = Field(default=None, max_length=64)
    note: str = Field(default="", max_length=500)


class RoofExtractedEntityOut(ORM):
    id: str
    project_id: str
    document_id: str
    page_id: str
    page_number: int
    category: str
    entity_type: str
    label: str
    normalized_value: str
    raw_text: str
    confidence: float
    source_type: str
    verified: bool
    bbox: list | None = None
    details: dict = {}
    created_at: datetime


class RoofDocumentReferenceOut(ORM):
    id: str
    project_id: str
    document_id: str
    source_page_id: str
    source_page_number: int
    reference_type: str
    reference_label: str
    target_drawing_number: str | None = None
    target_sheet_key: str | None = None
    target_identifier: str | None = None
    target_page_id: str | None = None
    status: str
    evidence_text: str
    bbox: list | None = None
    confidence: float
    created_at: datetime


class RoofDocumentPageOut(ORM):
    id: str
    project_id: str
    document_id: str
    page_number: int
    width: int
    height: int
    dpi: float
    drawing_number: str
    extracted_title: str
    revision_identifier: str
    scale_text: str | None = None
    pixels_per_foot: float | None = None
    scale_source: str = "none"
    scale_verified: bool = False
    default_pitch: str | None = None
    roof_system: str | None = None
    is_superseded: bool = False
    superseded_by_page_id: str | None = None
    ocr_status: str
    ocr_engine: str | None = None
    ocr_error: str | None = None
    ocr_text_count: int = 0
    text_source: str
    processing_status: str
    classification: RoofPageClassificationOut | None = None
    entity_counts: dict[str, int] = {}
    reference_count: int = 0
    created_at: datetime
    updated_at: datetime


class RoofPageDetailOut(BaseModel):
    page: RoofDocumentPageOut
    entities: list[RoofExtractedEntityOut] = []
    outbound_references: list[RoofDocumentReferenceOut] = []
    inbound_references: list[RoofDocumentReferenceOut] = []
    text_preview: str = ""


class RoofProcessingJobOut(ORM):
    id: str
    project_id: str
    document_id: str
    page_id: str | None = None
    job_type: str
    task_name: str
    celery_task_id: str | None = None
    status: str
    attempt: int
    error_code: str | None = None
    error: str | None = None
    result: dict | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class RoofProcessingGateOut(BaseModel):
    processing_done: bool
    documents: list[dict]


class RoofDocumentPagePatch(BaseModel):
    scale_text: str | None = Field(default=None, max_length=80)
    pixels_per_foot: float | None = Field(default=None, gt=0)
    scale_source: Literal["none", "detected", "preset", "calibrated", "manual"] | None = None
    scale_verified: bool | None = None
    default_pitch: str | None = Field(default=None, max_length=24)
    roof_system: Literal["pitched", "flat", "mixed"] | None = None


class RoofConditionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["linear", "area", "count"]
    level_id: str | None = None
    assembly_id: str | None = None
    roof_system: Literal["pitched", "flat"] | None = None
    scope: Literal["new", "demo"] = "new"
    edge_role: Literal["eave", "rake", "ridge", "hip", "valley", "parapet", "flashing"] | None = None
    color: str = Field(default="#eab308", max_length=20)
    tag: str | None = Field(default=None, max_length=32)
    pitch: str | None = Field(default=None, max_length=24)
    parapet_height_ft: float | None = Field(default=None, ge=0.0, le=100.0)
    waste_pct: float = Field(default=10.0, ge=0.0, le=100.0)
    assembly_spec: str = Field(default="", max_length=2000)


class RoofConditionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    level_id: str | None = None
    assembly_id: str | None = None
    roof_system: Literal["pitched", "flat"] | None = None
    scope: Literal["new", "demo"] | None = None
    edge_role: Literal["eave", "rake", "ridge", "hip", "valley", "parapet", "flashing"] | None = None
    color: str | None = Field(default=None, max_length=20)
    tag: str | None = Field(default=None, max_length=32)
    pitch: str | None = Field(default=None, max_length=24)
    parapet_height_ft: float | None = Field(default=None, ge=0.0, le=100.0)
    waste_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    assembly_spec: str | None = Field(default=None, max_length=2000)


class RoofConditionOut(ORM):
    id: str
    project_id: str
    level_id: str | None = None
    assembly_id: str | None = None
    name: str
    kind: str
    roof_system: str | None = None
    scope: str = "new"
    edge_role: str | None = None
    color: str
    tag: str | None = None
    pitch: str | None = None
    parapet_height_ft: float | None = None
    waste_pct: float
    assembly_spec: str
    sort_order: int
    created_at: datetime


class RoofTakeoffItemIn(BaseModel):
    condition_id: str
    points: list[list[float]]
    holes: list[list[list[float]]] = []
    pitch: str | None = Field(default=None, max_length=24)
    level_id: str | None = None
    assembly_id: str | None = None
    scope: Literal["new", "demo"] | None = None
    edge_role: Literal["eave", "rake", "ridge", "hip", "valley", "parapet", "flashing"] | None = None
    parapet_height_ft: float | None = Field(default=None, ge=0.0, le=100.0)


class RoofTakeoffItemPatch(BaseModel):
    condition_id: str | None = None
    points: list[list[float]] | None = None
    holes: list[list[list[float]]] | None = None
    pitch: str | None = Field(default=None, max_length=24)
    level_id: str | None = None
    assembly_id: str | None = None
    scope: Literal["new", "demo"] | None = None
    edge_role: Literal["eave", "rake", "ridge", "hip", "valley", "parapet", "flashing"] | None = None
    parapet_height_ft: float | None = Field(default=None, ge=0.0, le=100.0)


class RoofTakeoffItemOut(ORM):
    id: str
    project_id: str
    page_id: str
    condition_id: str
    level_id: str | None = None
    assembly_id: str | None = None
    kind: str
    scope: str = "new"
    edge_role: str | None = None
    points: list
    holes: list = []
    quantity: float | None = None
    pitch: str | None = None
    parapet_height_ft: float | None = None
    slope_factor: float = 1.0
    surface_quantity: float | None = None
    rule_version: int | None = None
    approval_status: str = "draft"
    approved_by: str | None = None
    approved_at: datetime | None = None
    evidence: dict | None = None
    created_at: datetime
    updated_at: datetime


class RoofMarkupIn(BaseModel):
    kind: Literal["pen", "highlight", "note"]
    points: list[list[float]]
    color: str = Field(default="#eab308", max_length=20)
    text: str | None = Field(default=None, max_length=1000)


class RoofMarkupOut(ORM):
    id: str
    page_id: str
    kind: str
    points: list
    color: str
    text: str | None = None
    created_at: datetime


class RoofDetectionOut(BaseModel):
    page_id: str
    status: str
    source: str
    detections_count: int
    entities: list[RoofExtractedEntityOut] = []


class RoofSummaryRowOut(BaseModel):
    condition_id: str
    name: str
    tag: str
    color: str
    kind: str
    unit: str
    item_count: int
    plan_quantity: float
    surface_quantity: float
    squares: float
    pitch: str | None = None
    waste_pct: float
    total_with_waste: float
    missing_scale: bool = False


class RoofSheetSummaryOut(BaseModel):
    sheet_id: str
    number: str
    title: str
    rows: list[RoofSummaryRowOut] = []


# ---------------------------------------------------------------------------
# Phase 1 Foundation Schemas (Levels, Rules/[CONFIRM], Products, Assemblies, Calc, Review, Audit)
# ---------------------------------------------------------------------------

class RoofLevelIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    code: str = Field(default="", max_length=32)
    roof_system: Literal["pitched", "flat", "mixed"] = "flat"
    elevation_ft: float | None = None
    parapet_height_ft: float | None = Field(default=None, ge=0.0, le=100.0)
    default_pitch: str | None = Field(default=None, max_length=24)
    source_page_id: str | None = None
    notes: str = Field(default="", max_length=2000)


class RoofLevelPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    code: str | None = Field(default=None, max_length=32)
    roof_system: Literal["pitched", "flat", "mixed"] | None = None
    elevation_ft: float | None = None
    parapet_height_ft: float | None = Field(default=None, ge=0.0, le=100.0)
    default_pitch: str | None = Field(default=None, max_length=24)
    source_page_id: str | None = None
    notes: str | None = Field(default=None, max_length=2000)


class RoofLevelOut(ORM):
    id: str
    project_id: str
    name: str
    code: str
    roof_system: str
    elevation_ft: float | None = None
    parapet_height_ft: float | None = None
    default_pitch: str | None = None
    source_page_id: str | None = None
    sort_order: int
    notes: str
    created_at: datetime
    updated_at: datetime


class RoofRuleEntryPatch(BaseModel):
    value: Any = None
    unit: str | None = Field(default=None, max_length=32)
    confirm: bool = False
    status: Literal["pending_confirmation", "confirmed"] | None = None
    note: str | None = Field(default=None, max_length=500)


class RoofRuleProfileUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    reason: str = Field(default="", max_length=500)
    updates: dict[str, RoofRuleEntryPatch] = Field(default_factory=dict)


class RoofRuleConfirmIn(BaseModel):
    key: str = Field(min_length=1, max_length=80)
    value: Any
    unit: str | None = Field(default=None, max_length=32)
    note: str = Field(default="", max_length=500)


class RoofRuleProfileOut(ORM):
    id: str
    org_id: str
    project_id: str | None = None
    scope: str
    name: str
    version: int
    parent_profile_id: str | None = None
    is_active: bool
    rules: dict[str, dict[str, Any]]
    pending_confirmation_count: int = 0
    created_by: str | None = None
    created_at: datetime


class RoofProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=48)
    project_id: str | None = None
    manufacturer: str = Field(default="", max_length=120)
    sku: str = Field(default="", max_length=80)
    unit: str = Field(default="SF", max_length=24)
    coverage_qty: float | None = Field(default=None, gt=0)
    coverage_unit: str | None = Field(default=None, max_length=24)
    roll_width_in: float | None = Field(default=None, gt=0)
    roll_length_ft: float | None = Field(default=None, gt=0)
    board_width_ft: float | None = Field(default=None, gt=0)
    board_length_ft: float | None = Field(default=None, gt=0)
    bundle_coverage_sqft: float | None = Field(default=None, gt=0)
    lap_pct: float = Field(default=0.0, ge=0.0, le=50.0)
    packaging_unit: str = Field(default="unit", max_length=32)
    default_waste_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    source_page_id: str | None = None
    source_entity_id: str | None = None
    notes: str = Field(default="", max_length=2000)


class RoofProductPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=48)
    manufacturer: str | None = Field(default=None, max_length=120)
    sku: str | None = Field(default=None, max_length=80)
    unit: str | None = Field(default=None, max_length=24)
    coverage_qty: float | None = Field(default=None, gt=0)
    coverage_unit: str | None = Field(default=None, max_length=24)
    roll_width_in: float | None = Field(default=None, gt=0)
    roll_length_ft: float | None = Field(default=None, gt=0)
    board_width_ft: float | None = Field(default=None, gt=0)
    board_length_ft: float | None = Field(default=None, gt=0)
    bundle_coverage_sqft: float | None = Field(default=None, gt=0)
    lap_pct: float | None = Field(default=None, ge=0.0, le=50.0)
    packaging_unit: str | None = Field(default=None, max_length=32)
    default_waste_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    notes: str | None = Field(default=None, max_length=2000)


class RoofProductOut(ORM):
    id: str
    org_id: str
    project_id: str | None = None
    name: str
    category: str
    manufacturer: str
    sku: str
    unit: str
    coverage_qty: float | None = None
    coverage_unit: str | None = None
    roll_width_in: float | None = None
    roll_length_ft: float | None = None
    board_width_ft: float | None = None
    board_length_ft: float | None = None
    bundle_coverage_sqft: float | None = None
    lap_pct: float
    packaging_unit: str
    default_waste_pct: float | None = None
    source_page_id: str | None = None
    source_entity_id: str | None = None
    notes: str
    created_at: datetime
    updated_at: datetime


class RoofMaterialLayerIn(BaseModel):
    product_id: str | None = None
    layer_order: int = 0
    role: str = Field(min_length=1, max_length=48)
    material_name: str = Field(min_length=1, max_length=200)
    thickness: str = Field(default="", max_length=64)
    r_value: float | None = Field(default=None, ge=0.0)
    waste_pct_override: float | None = Field(default=None, ge=0.0, le=100.0)
    rule_key: str | None = Field(default=None, max_length=64)
    notes: str = Field(default="", max_length=1000)


class RoofMaterialLayerOut(ORM):
    id: str
    assembly_id: str
    product_id: str | None = None
    layer_order: int
    role: str
    material_name: str
    thickness: str
    r_value: float | None = None
    waste_pct_override: float | None = None
    rule_key: str | None = None
    notes: str
    created_at: datetime


class RoofAssemblyIn(BaseModel):
    code: str = Field(min_length=1, max_length=48)
    name: str = Field(min_length=1, max_length=200)
    roof_system: Literal["pitched", "flat"] = "flat"
    scope: Literal["new", "demo"] = "new"
    attachment_method: str = Field(default="", max_length=80)
    spec_section: str = Field(default="", max_length=64)
    source_page_id: str | None = None
    source_revision: str = Field(default="", max_length=64)
    verified: bool = False
    notes: str = Field(default="", max_length=2000)
    layers: list[RoofMaterialLayerIn] = Field(default_factory=list)


class RoofAssemblyPatch(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=48)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    roof_system: Literal["pitched", "flat"] | None = None
    scope: Literal["new", "demo"] | None = None
    attachment_method: str | None = Field(default=None, max_length=80)
    spec_section: str | None = Field(default=None, max_length=64)
    source_page_id: str | None = None
    source_revision: str | None = Field(default=None, max_length=64)
    verified: bool | None = None
    notes: str | None = Field(default=None, max_length=2000)
    layers: list[RoofMaterialLayerIn] | None = None


class RoofAssemblyOut(ORM):
    id: str
    project_id: str
    code: str
    name: str
    roof_system: str
    scope: str
    attachment_method: str
    spec_section: str
    source_page_id: str | None = None
    source_revision: str
    verified: bool
    notes: str
    layers: list[RoofMaterialLayerOut] = []
    created_at: datetime
    updated_at: datetime


class RoofCalculationResultOut(ORM):
    id: str
    project_id: str
    page_id: str
    takeoff_item_id: str
    level_id: str | None = None
    assembly_id: str | None = None
    product_id: str | None = None
    rule_profile_id: str | None = None
    rule_version: int
    material_name: str
    unit: str
    gross_quantity: float | None = None
    deductions_quantity: float
    net_quantity: float | None = None
    slope_factor: float
    surface_quantity: float | None = None
    waste_pct: float
    waste_quantity: float | None = None
    total_quantity: float | None = None
    coverage_per_unit: float | None = None
    packaging_unit: str
    order_quantity: float | None = None
    formula: str
    source_refs: dict[str, Any] = {}
    approval_status: str
    calculated_at: datetime


class RoofReviewIssueIn(BaseModel):
    document_id: str | None = None
    page_id: str | None = None
    takeoff_item_id: str | None = None
    assembly_id: str | None = None
    rule_profile_id: str | None = None
    issue_type: str = Field(min_length=1, max_length=48)
    severity: Literal["info", "warning", "blocking"] = "warning"
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    required_action: str = Field(default="", max_length=2000)
    affected_items: list[str] = Field(default_factory=list)
    source_evidence: dict[str, Any] = Field(default_factory=dict)


class RoofReviewIssueResolveIn(BaseModel):
    status: Literal["open", "resolved", "dismissed"]
    resolution_note: str = Field(default="", max_length=1000)


class RoofReviewIssueOut(ORM):
    id: str
    project_id: str
    document_id: str | None = None
    page_id: str | None = None
    takeoff_item_id: str | None = None
    assembly_id: str | None = None
    rule_profile_id: str | None = None
    issue_type: str
    severity: str
    status: str
    title: str
    description: str
    required_action: str
    affected_items: list = []
    source_evidence: dict[str, Any] = {}
    resolution_note: str
    resolved_by: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class RoofAuditEventOut(ORM):
    id: str
    project_id: str | None = None
    org_id: str | None = None
    entity_type: str
    entity_id: str
    action: str
    actor_email: str
    before_state: dict[str, Any] | None = None
    after_state: dict[str, Any] | None = None
    reason: str
    created_at: datetime


class RoofAiStatusOut(BaseModel):
    project_id: str
    provider: dict[str, Any]
    documents: list[dict[str, Any]] = []
    recent_failed_jobs: list[RoofProcessingJobOut] = []
    open_ai_issues: int = 0


# ---------------------------------------------------------------------------
# Phase 2 Document Intelligence Response Schemas
# ---------------------------------------------------------------------------

class RoofPageIntelligenceOut(BaseModel):
    page_id: str
    document_id: str
    page_number: int
    drawing_number: str
    extracted_title: str
    revision_identifier: str
    is_superseded: bool = False
    superseded_by_page_id: str | None = None
    roof_system: str | None = None
    default_pitch: str | None = None
    scale_text: str | None = None
    scale_verified: bool = False
    detected_page_type: str
    classification_confidence: float
    review_status: str
    levels: list[dict[str, Any]] = []
    slopes_and_pitches: list[dict[str, Any]] = []
    heights: list[dict[str, Any]] = []
    assemblies_and_materials: list[dict[str, Any]] = []
    proposed_assemblies: list[dict[str, Any]] = []
    drainage: list[dict[str, Any]] = []
    equipment_and_penetrations: list[dict[str, Any]] = []
    demolition_scope: list[dict[str, Any]] = []
    products_and_coverage: list[dict[str, Any]] = []
    cross_sheet_references: list[dict[str, Any]] = []
    inbound_references_count: int = 0
    open_issues_count: int = 0


class RoofProjectIntelligenceOut(ORM):
    project_id: str
    roof_system: str = "unknown"
    document_count: int = 0
    active_page_count: int = 0
    superseded_page_count: int = 0
    documents: list[dict[str, Any]] = []
    levels: list[dict[str, Any]] = []
    slopes_and_pitches: list[dict[str, Any]] = []
    heights: list[dict[str, Any]] = []
    assemblies_and_materials: list[dict[str, Any]] = []
    proposed_assemblies: list[dict[str, Any]] = []
    drainage: list[dict[str, Any]] = []
    equipment_and_penetrations: list[dict[str, Any]] = []
    demolition_scope: list[dict[str, Any]] = []
    products_and_coverage: list[dict[str, Any]] = []
    pages: list[RoofPageIntelligenceOut] = []
    open_issues_count: int = 0
    open_issues: list[dict[str, Any]] = []


# ---------------------------------------------------------------------------
# Phase 3 Calculation Engine & Review Schemas
# ---------------------------------------------------------------------------

class RoofItemRejectIn(BaseModel):
    reason: str = Field(default="", max_length=500)


class RoofRecalculateOut(BaseModel):
    project_id: str
    rule_profile_id: str
    rule_version: int
    recalculated_items: int
    approved_locked_items: int
    snapshots_created: int
    overlapping_planes: int = 0
    pending_reasons: list[str] = []
    open_issues_count: int = 0


class RoofMarkingInterpretIn(BaseModel):
    kind: Literal["linear", "area", "count"]
    tool: str = Field(default="linear", max_length=24)
    points: list[list[float]]
    item_id: str | None = None
    condition_id: str | None = None


class RoofMarkingInterpretOut(BaseModel):
    page_id: str
    item_id: str | None = None
    component: str
    edge_role: str | None = None
    scope: str = "new"
    roof_system: str | None = None
    suggested_pitch: str | None = None
    suggested_parapet_height_ft: float | None = None
    suggested_condition_id: str | None = None
    suggested_assembly_id: str | None = None
    confidence: float
    requires_confirmation: bool = True
    detection_source: str
    ai_status: str
    ai_error: str | None = None
    ai_error_code: str | None = None
    reason: str = ""
    candidates: list[dict[str, Any]] = []
    nearby_evidence: list[dict[str, Any]] = []
    cross_sheet_evidence: str = ""


class RoofBoqLineOut(BaseModel):
    calc_id: str
    takeoff_item_id: str
    page_id: str
    sheet_number: str
    sheet_title: str = ""
    category: str
    level_id: str | None = None
    level_name: str
    roof_plane_label: str
    kind: str
    assembly_id: str | None = None
    assembly_code: str = ""
    assembly_name: str = ""
    assembly_verified: bool = True
    material_name: str
    scope: str = "new"
    edge_role: str | None = None
    pitch: str = "0:12"
    gross_quantity: float | None = None
    deduction_quantity: float = 0.0
    net_quantity: float | None = None
    slope_factor: float = 1.0
    surface_quantity: float | None = None
    waste_pct: float = 0.0
    waste_quantity: float | None = None
    total_quantity: float | None = None
    order_quantity: float | None = None
    unit: str
    product_id: str | None = None
    product_name: str = ""
    manufacturer: str = ""
    coverage_per_unit: float | None = None
    packaging_unit: str = "unit"
    rule_version: int = 1
    approval_status: str = "draft"
    is_pending: bool = False
    pending_reasons: list[str] = []
    is_layer_row: bool = False
    include_in_material: bool = True
    measurement_method: str = ""
    formula: str = ""
    calculated_at: str = ""


class RoofBoqOut(BaseModel):
    project: dict[str, Any]
    summary: dict[str, Any]
    groups: dict[str, list[dict[str, Any]]]
    lines: list[RoofBoqLineOut] = []
    material_breakdown: list[dict[str, Any]] = []
    pending_items: list[RoofBoqLineOut] = []
    open_issues: list[dict[str, Any]] = []
    traceability: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
