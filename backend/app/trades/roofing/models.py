"""SQLAlchemy models owned by the Roofing trade.

Every Roofing-owned table uses the `roofing_` prefix and links to the shared platform tables (`projects`, `sheets`,
`plan_files`, `classifications`, `takeoff_items`) via foreign keys without duplicating uploaded PDFs or renders.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models import uid


class RoofingSheetMeta(Base):
    """Roofing classification, roof system, pitch, and revision metadata for a shared Sheet."""

    __tablename__ = "roofing_sheet_meta"
    __table_args__ = (Index("ix_roofing_sheet_meta_project", "project_id"),)

    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    detected_page_type: Mapped[str] = mapped_column(String(64), default="Other / Unknown")
    drawing_number: Mapped[str] = mapped_column(String(64), default="")
    extracted_title: Mapped[str] = mapped_column(String(255), default="")
    revision_identifier: Mapped[str] = mapped_column(String(64), default="")
    classification_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    detection_source: Mapped[str] = mapped_column(String(32), default="deterministic_rules")
    review_status: Mapped[str] = mapped_column(String(24), default="unverified")  # unverified | needs_review | verified | corrected
    roof_system: Mapped[str | None] = mapped_column(String(16), nullable=True)  # pitched | flat | mixed | None
    default_pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)
    is_superseded: Mapped[bool] = mapped_column(Boolean, default=False)
    superseded_by_sheet_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofingExtractedEntity(Base):
    """Structured roofing geometry, slope, parapet height, assembly, drainage & spec entity extracted from a sheet."""

    __tablename__ = "roofing_extracted_entities"
    __table_args__ = (
        Index("ix_roofing_entities_project_cat", "project_id", "category"),
        Index("ix_roofing_entities_sheet", "sheet_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str | None] = mapped_column(
        ForeignKey("plan_files.id", ondelete="CASCADE"), nullable=True, index=True
    )
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(32))
    entity_type: Mapped[str] = mapped_column(String(48))
    label: Mapped[str] = mapped_column(String(255))
    normalized_value: Mapped[str] = mapped_column(String(255), default="")
    raw_text: Mapped[str] = mapped_column(Text, default="")
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    source_type: Mapped[str] = mapped_column(String(24), default="pdf_text")
    confidence: Mapped[float] = mapped_column(Float, default=0.7)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofingSheetReference(Base):
    """Cross-sheet reference linking roof plans to sections, details, and schedules."""

    __tablename__ = "roofing_sheet_references"
    __table_args__ = (
        Index("ix_roofing_refs_project_target", "project_id", "target_sheet_key"),
        Index("ix_roofing_refs_source_sheet", "source_sheet_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str | None] = mapped_column(
        ForeignKey("plan_files.id", ondelete="CASCADE"), nullable=True, index=True
    )
    source_sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    source_page_number: Mapped[int] = mapped_column(Integer)
    reference_type: Mapped[str] = mapped_column(String(48))
    reference_label: Mapped[str] = mapped_column(String(128))
    target_drawing_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_sheet_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_sheet_id: Mapped[str | None] = mapped_column(
        ForeignKey("sheets.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | resolved | ambiguous
    evidence_text: Mapped[str] = mapped_column(Text, default="")
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.7)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofingRuleProfile(Base):
    """Immutable versioned Roofing company & project [CONFIRM] rule registry."""

    __tablename__ = "roofing_rule_profiles"
    __table_args__ = (
        Index("ix_roofing_rules_org_active", "org_id", "scope", "is_active"),
        Index("ix_roofing_rules_project_version", "project_id", "version"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    scope: Mapped[str] = mapped_column(String(16), default="company")  # company | project
    name: Mapped[str] = mapped_column(String(160), default="Company Roofing Rules")
    version: Mapped[int] = mapped_column(Integer, default=1)
    parent_profile_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    rules: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofingLevel(Base):
    """Distinct roof elevation/level within a project (supports pitched, flat, or mixed systems)."""

    __tablename__ = "roofing_levels"
    __table_args__ = (Index("ix_roofing_levels_project", "project_id", "sort_order"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(32), default="")
    roof_system: Mapped[str] = mapped_column(String(16), default="flat")  # pitched | flat | mixed
    elevation_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    parapet_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    overhang_width_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    downspout_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    default_pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)
    source_sheet_id: Mapped[str | None] = mapped_column(
        ForeignKey("sheets.id", ondelete="SET NULL"), nullable=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofingProduct(Base):
    """Verified manufacturer roofing product with packaging, coverage, and confirmed waste %."""

    __tablename__ = "roofing_products"
    __table_args__ = (Index("ix_roofing_products_org_cat", "org_id", "category"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(48))
    manufacturer: Mapped[str] = mapped_column(String(120), default="")
    sku: Mapped[str] = mapped_column(String(80), default="")
    unit: Mapped[str] = mapped_column(String(24), default="SF")
    coverage_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage_unit: Mapped[str | None] = mapped_column(String(24), nullable=True)
    roll_width_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    roll_length_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    board_width_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    board_length_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    bundle_coverage_sqft: Mapped[float | None] = mapped_column(Float, nullable=True)
    lap_pct: Mapped[float] = mapped_column(Float, default=0.0)
    packaging_unit: Mapped[str] = mapped_column(String(32), default="unit")
    units_per_package: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_order_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    confirmed_waste_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_sheet_id: Mapped[str | None] = mapped_column(
        ForeignKey("sheets.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofingAssembly(Base):
    """Pitched or Flat/Low-Slope roof assembly definition linked to spec & layer stack."""

    __tablename__ = "roofing_assemblies"
    __table_args__ = (Index("ix_roofing_assemblies_project_code", "project_id", "code"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(48))
    name: Mapped[str] = mapped_column(String(200))
    roof_system: Mapped[str] = mapped_column(String(16), default="flat")  # pitched | flat
    scope: Mapped[str] = mapped_column(String(24), default="new")  # new | demo | existing_to_remain
    attachment_method: Mapped[str] = mapped_column(String(80), default="")
    spec_section: Mapped[str] = mapped_column(String(64), default="")
    source_sheet_id: Mapped[str | None] = mapped_column(
        ForeignKey("sheets.id", ondelete="SET NULL"), nullable=True
    )
    source_revision: Mapped[str] = mapped_column(String(64), default="")
    confirmed_waste_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofingMaterialLayer(Base):
    """Ordered material layer inside a RoofingAssembly mapped to an optional RoofingProduct."""

    __tablename__ = "roofing_material_layers"
    __table_args__ = (Index("ix_roofing_layers_assembly_order", "assembly_id", "layer_order"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    assembly_id: Mapped[str] = mapped_column(ForeignKey("roofing_assemblies.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    layer_order: Mapped[int] = mapped_column(Integer, default=0)
    role: Mapped[str] = mapped_column(String(48))
    material_name: Mapped[str] = mapped_column(String(200))
    thickness: Mapped[str] = mapped_column(String(64), default="")
    r_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    confirmed_waste_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    rule_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofingItemConfig(Base):
    """Roofing-specific metadata keyed 1-to-1 to a shared TakeoffItem (`trade='roofing'`)."""

    __tablename__ = "roofing_item_configs"
    __table_args__ = (
        Index("ix_roofing_item_cfg_project", "project_id"),
        Index("ix_roofing_item_cfg_sheet", "sheet_id"),
    )

    item_id: Mapped[str] = mapped_column(ForeignKey("takeoff_items.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    condition_type: Mapped[str] = mapped_column(String(48), default="")
    level_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_levels.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assembly_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_assemblies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    scope: Mapped[str] = mapped_column(String(24), default="new")  # new | demo | existing_to_remain
    edge_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)
    secondary_pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)
    valley_angle_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    parapet_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    overhang_width_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    downspout_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    ice_water_width_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    waste_pct_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    waste_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    slope_factor: Mapped[float] = mapped_column(Float, default=1.0)
    surface_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    rule_version: Mapped[int] = mapped_column(Integer, default=1)
    approval_status: Mapped[str] = mapped_column(String(24), default="pending")  # confirmed | pending | approved | rejected
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str] = mapped_column(String(500), default="")
    ai_suggestion: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofingCalculation(Base):
    """Deterministic, traceable Roofing calculation snapshot per takeoff item / component / assembly layer."""

    __tablename__ = "roofing_calculations"
    __table_args__ = (
        Index("ix_roofing_calc_project_item", "project_id", "item_id"),
        Index("ix_roofing_calc_status", "project_id", "calc_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("takeoff_items.id", ondelete="CASCADE"), index=True)
    level_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_levels.id", ondelete="SET NULL"), nullable=True
    )
    assembly_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_assemblies.id", ondelete="SET NULL"), nullable=True
    )
    product_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_products.id", ondelete="SET NULL"), nullable=True
    )
    rule_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_rule_profiles.id", ondelete="SET NULL"), nullable=True
    )
    rule_version: Mapped[int] = mapped_column(Integer, default=1)
    component_key: Mapped[str] = mapped_column(String(64), default="base")  # base | parapet_membrane | layer:<id> | downspout | soffit | ice_water_shield
    material_name: Mapped[str] = mapped_column(String(200), default="")
    category: Mapped[str] = mapped_column(String(48), default="Flat / Low-Slope Roof")
    scope: Mapped[str] = mapped_column(String(24), default="new")
    unit: Mapped[str] = mapped_column(String(24), default="SF")
    gross_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    deductions_quantity: Mapped[float] = mapped_column(Float, default=0.0)
    net_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    slope_factor: Mapped[float] = mapped_column(Float, default=1.0)
    surface_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    waste_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    waste_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage_per_unit: Mapped[float | None] = mapped_column(Float, nullable=True)
    packaging_unit: Mapped[str] = mapped_column(String(32), default="unit")
    order_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    calc_status: Mapped[str] = mapped_column(String(24), default="pending")  # confirmed | pending | approved | rejected | stale | invalidated
    pending_reasons: Mapped[list] = mapped_column(JSON, default=list)
    missing_inputs: Mapped[list] = mapped_column(JSON, default=list)
    formula: Mapped[str] = mapped_column(Text, default="")
    source_refs: Mapped[dict] = mapped_column(JSON, default=dict)
    calculated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofingReviewIssue(Base):
    """Persistent issue record for missing scale/pitch/height/coverage/waste, scale invalidation, or AI failure."""

    __tablename__ = "roofing_review_issues"
    __table_args__ = (
        Index("ix_roofing_issues_project_status", "project_id", "status"),
        Index("ix_roofing_issues_item", "item_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    sheet_id: Mapped[str | None] = mapped_column(
        ForeignKey("sheets.id", ondelete="CASCADE"), nullable=True, index=True
    )
    item_id: Mapped[str | None] = mapped_column(
        ForeignKey("takeoff_items.id", ondelete="CASCADE"), nullable=True, index=True
    )
    assembly_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_assemblies.id", ondelete="SET NULL"), nullable=True
    )
    rule_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("roofing_rule_profiles.id", ondelete="SET NULL"), nullable=True
    )
    issue_type: Mapped[str] = mapped_column(String(48))
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | resolved | dismissed
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="")
    required_action: Mapped[str] = mapped_column(Text, default="")
    affected_items: Mapped[list] = mapped_column(JSON, default=list)
    source_evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    resolution_note: Mapped[str] = mapped_column(Text, default="")
    resolved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofingAuditEvent(Base):
    """Immutable audit trail for Roofing rules, approvals, scale invalidations, overrides & confirmations."""

    __tablename__ = "roofing_audit_events"
    __table_args__ = (
        Index("ix_roofing_audit_project_at", "project_id", "created_at"),
        Index("ix_roofing_audit_entity", "entity_type", "entity_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    org_id: Mapped[str | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    entity_type: Mapped[str] = mapped_column(String(48))
    entity_id: Mapped[str] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(48))
    actor_email: Mapped[str] = mapped_column(String(255), default="system")
    before_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
