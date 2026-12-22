"""Separate operational database models for the Roofing trade.

Drywall tables remain untouched. All Roofing PDFs, rendered pages, page classifications,
extracted entities, cross-sheet references, and processing jobs live here.
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models import uid


class RoofDocument(Base):
    """An uploaded Roofing PDF document (plans, schedules, specs, details, revisions)."""

    __tablename__ = "roof_documents"
    __table_args__ = (
        Index("ix_roof_documents_project_sha256", "project_id", "sha256"),
        Index("ix_roof_documents_project_archived", "project_id", "archived_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(300))
    path: Mapped[str] = mapped_column(String(500))
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    pages_done: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default="uploaded")  # uploaded|rendering|rendered|processing|ready|failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    replaces_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    revision_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_duplicate: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_status: Mapped[str] = mapped_column(String(32), default="pending")  # pending|ready|degraded|payment_required|failed|unconfigured
    ai_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    context_index_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    context_index_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofDocumentPage(Base):
    """One rendered page of a Roofing PDF, tracking image assets, title block metadata, and OCR status."""

    __tablename__ = "roof_document_pages"
    __table_args__ = (
        UniqueConstraint("document_id", "page_number", name="uq_roof_document_page_number"),
        Index("ix_roof_pages_project_doc", "project_id", "document_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("roof_documents.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int] = mapped_column(Integer)  # 1-based page number
    image_path: Mapped[str] = mapped_column(String(500))
    thumb_path: Mapped[str] = mapped_column(String(500))
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    dpi: Mapped[float] = mapped_column(Float, default=150.0)
    drawing_number: Mapped[str] = mapped_column(String(64), default="")
    extracted_title: Mapped[str] = mapped_column(String(255), default="")
    revision_identifier: Mapped[str] = mapped_column(String(64), default="")
    scale_text: Mapped[str | None] = mapped_column(String(80), nullable=True)
    pixels_per_foot: Mapped[float | None] = mapped_column(Float, nullable=True)
    scale_source: Mapped[str] = mapped_column(String(24), default="none")  # none | detected | preset | calibrated | manual
    scale_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    default_pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)  # e.g. "4:12", "6:12", "1/4:12"
    roof_system: Mapped[str | None] = mapped_column(String(16), nullable=True)  # pitched | flat | mixed
    is_superseded: Mapped[bool] = mapped_column(Boolean, default=False)
    superseded_by_page_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ocr_status: Mapped[str] = mapped_column(String(24), default="pending")
    ocr_engine: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ocr_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    ocr_text_count: Mapped[int] = mapped_column(Integer, default=0)
    text_source: Mapped[str] = mapped_column(String(24), default="none")  # pdf | ocr | pdf_and_ocr | none
    processing_status: Mapped[str] = mapped_column(String(24), default="rendered")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofPageClassification(Base):
    """Roofing-specific sheet classification with confidence, provenance, and correction audit trail."""

    __tablename__ = "roof_page_classifications"
    __table_args__ = (
        UniqueConstraint("page_id", name="uq_roof_page_classification_page"),
        Index("ix_roof_classifications_project_type", "project_id", "detected_page_type"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("roof_documents.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("roof_document_pages.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int] = mapped_column(Integer)
    detected_page_type: Mapped[str] = mapped_column(String(48), default="Other / Unknown")
    extracted_title: Mapped[str] = mapped_column(String(255), default="")
    drawing_number: Mapped[str] = mapped_column(String(64), default="")
    revision_identifier: Mapped[str] = mapped_column(String(64), default="")
    classification_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    detection_source: Mapped[str] = mapped_column(String(32), default="deterministic_rules")
    review_status: Mapped[str] = mapped_column(String(24), default="unverified")  # unverified|needs_review|verified|corrected
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    corrected_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    correction_history: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofExtractedEntity(Base):
    """Structured roofing intelligence extracted from PDF text, OCR, or AI."""

    __tablename__ = "roof_extracted_entities"
    __table_args__ = (
        Index("ix_roof_entities_doc_cat_type", "document_id", "category", "entity_type"),
        Index("ix_roof_entities_project_cat", "project_id", "category"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("roof_documents.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("roof_document_pages.id", ondelete="CASCADE"), index=True)
    page_number: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(32))  # geometry | terminology | assembly | specification
    entity_type: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(255))
    normalized_value: Mapped[str] = mapped_column(String(300))
    raw_text: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    source_type: Mapped[str] = mapped_column(String(24), default="pdf_text")  # pdf_text | ocr | ai
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofDocumentReference(Base):
    """Cross-sheet and assembly-to-spec references inside Roofing documents."""

    __tablename__ = "roof_document_references"
    __table_args__ = (
        Index("ix_roof_refs_project_target", "project_id", "target_sheet_key"),
        Index("ix_roof_refs_doc_source", "document_id", "source_page_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("roof_documents.id", ondelete="CASCADE"), index=True)
    source_page_id: Mapped[str] = mapped_column(ForeignKey("roof_document_pages.id", ondelete="CASCADE"), index=True)
    source_page_number: Mapped[int] = mapped_column(Integer)
    reference_type: Mapped[str] = mapped_column(String(48))
    reference_label: Mapped[str] = mapped_column(String(120))
    target_drawing_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_sheet_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_identifier: Mapped[str | None] = mapped_column(String(120), nullable=True)
    target_page_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_document_pages.id", ondelete="SET NULL"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | resolved | ambiguous
    evidence_text: Mapped[str] = mapped_column(Text, default="")
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofProcessingJob(Base):
    """Idempotent audit log of Celery jobs for Roofing document ingestion and intelligence."""

    __tablename__ = "roof_processing_jobs"
    __table_args__ = (
        Index("ix_roof_jobs_doc_type_status", "document_id", "job_type", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("roof_documents.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_document_pages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    job_type: Mapped[str] = mapped_column(String(48))
    task_name: Mapped[str] = mapped_column(String(80))
    celery_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | completed | failed
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofLevel(Base):
    """Independent roof level / elevation zone (e.g. High Roof, Low Roof, North Pitched Wing)."""

    __tablename__ = "roof_levels"
    __table_args__ = (Index("ix_roof_levels_project_order", "project_id", "sort_order"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    code: Mapped[str] = mapped_column(String(32), default="")
    roof_system: Mapped[str] = mapped_column(String(16), default="flat")  # pitched | flat | mixed
    elevation_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    parapet_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    default_pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)
    source_page_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_document_pages.id", ondelete="SET NULL"), nullable=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofRuleProfile(Base):
    """Versioned Company & Project Roofing Estimating Rules keeping [CONFIRM] rules explicit until approved."""

    __tablename__ = "roof_rule_profiles"
    __table_args__ = (
        Index("ix_roof_rules_org_active", "org_id", "scope", "is_active"),
        Index("ix_roof_rules_project_version", "project_id", "version"),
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
    rules: Mapped[dict] = mapped_column(JSON, default=dict)  # rule_key -> {status, value, unit, confirmed_by, confirmed_at, note}
    created_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofProduct(Base):
    """Manufacturer / roofing product coverage & packaging specification."""

    __tablename__ = "roof_products"
    __table_args__ = (Index("ix_roof_products_org_cat", "org_id", "category"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(48))  # membrane | shingle | insulation | cover_board | underlayment | flashing | accessory | fastener | adhesive
    manufacturer: Mapped[str] = mapped_column(String(120), default="")
    sku: Mapped[str] = mapped_column(String(80), default="")
    unit: Mapped[str] = mapped_column(String(24), default="SF")  # SF | LF | EA | SQ | ROLL | BUNDLE | SHEET | PAIL | BOX
    coverage_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage_unit: Mapped[str | None] = mapped_column(String(24), nullable=True)  # e.g. SF per roll / bundle / sheet
    roll_width_in: Mapped[float | None] = mapped_column(Float, nullable=True)
    roll_length_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    board_width_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    board_length_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    bundle_coverage_sqft: Mapped[float | None] = mapped_column(Float, nullable=True)
    lap_pct: Mapped[float] = mapped_column(Float, default=0.0)
    packaging_unit: Mapped[str] = mapped_column(String(32), default="unit")
    default_waste_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_page_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_document_pages.id", ondelete="SET NULL"), nullable=True
    )
    source_entity_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_extracted_entities.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofAssembly(Base):
    """Pitched or Flat/Low-Slope roof assembly definition linked to spec & layer stack."""

    __tablename__ = "roof_assemblies"
    __table_args__ = (Index("ix_roof_assemblies_project_code", "project_id", "code"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(48))  # e.g. RA-1, RT-2, SH-1
    name: Mapped[str] = mapped_column(String(200))
    roof_system: Mapped[str] = mapped_column(String(16), default="flat")  # pitched | flat
    scope: Mapped[str] = mapped_column(String(16), default="new")  # new | demo
    attachment_method: Mapped[str] = mapped_column(String(80), default="")
    spec_section: Mapped[str] = mapped_column(String(64), default="")
    source_page_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_document_pages.id", ondelete="SET NULL"), nullable=True
    )
    source_revision: Mapped[str] = mapped_column(String(64), default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofMaterialLayer(Base):
    """Ordered material layer inside a RoofAssembly mapped to a RoofProduct."""

    __tablename__ = "roof_material_layers"
    __table_args__ = (Index("ix_roof_layers_assembly_order", "assembly_id", "layer_order"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    assembly_id: Mapped[str] = mapped_column(ForeignKey("roof_assemblies.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    layer_order: Mapped[int] = mapped_column(Integer, default=0)
    role: Mapped[str] = mapped_column(String(48))  # membrane | cover_board | insulation | tapered_insulation | vapor_barrier | underlayment | ice_water_shield | shingle | starter | flashing | coping | tear_off
    material_name: Mapped[str] = mapped_column(String(200))
    thickness: Mapped[str] = mapped_column(String(64), default="")
    r_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    waste_pct_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    rule_key: Mapped[str | None] = mapped_column(String(64), nullable=True)  # links to [CONFIRM] rule key when governed by rule
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofCondition(Base):
    """Roofing takeoff conditions/layers (membrane areas, ridge/valley/flashing runs, drains/curbs)."""

    __tablename__ = "roof_conditions"
    __table_args__ = (Index("ix_roof_conditions_project", "project_id", "sort_order"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    level_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_levels.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assembly_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_assemblies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16))  # linear | area | count
    roof_system: Mapped[str | None] = mapped_column(String(16), nullable=True)  # pitched | flat
    scope: Mapped[str] = mapped_column(String(16), default="new")  # new | demo
    edge_role: Mapped[str | None] = mapped_column(String(32), nullable=True)  # eave | rake | ridge | hip | valley | parapet | flashing
    color: Mapped[str] = mapped_column(String(20), default="#eab308")
    tag: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)  # e.g. "4:12", "6:12", "1/4:12"
    parapet_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    waste_pct: Mapped[float] = mapped_column(Float, default=10.0)
    assembly_spec: Mapped[str] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofTakeoffItem(Base):
    """Measured geometry drawn inside the shared Takeoff Studio on a Roofing page."""

    __tablename__ = "roof_takeoff_items"
    __table_args__ = (Index("ix_roof_takeoff_page_deleted", "page_id", "deleted_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("roof_document_pages.id", ondelete="CASCADE"), index=True)
    condition_id: Mapped[str] = mapped_column(ForeignKey("roof_conditions.id", ondelete="CASCADE"), index=True)
    level_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_levels.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assembly_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_assemblies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(16))  # linear | area | count
    scope: Mapped[str] = mapped_column(String(16), default="new")  # new | demo
    edge_role: Mapped[str | None] = mapped_column(String(32), nullable=True)  # eave | rake | ridge | hip | valley | parapet | flashing
    points: Mapped[list] = mapped_column(JSON)
    holes: Mapped[list] = mapped_column(JSON, default=list)
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)  # flat plan ft / sqft / count
    pitch: Mapped[str | None] = mapped_column(String(24), nullable=True)
    parapet_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    slope_factor: Mapped[float] = mapped_column(Float, default=1.0)
    surface_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)  # slope-adjusted sqft / ft / count
    rule_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    approval_status: Mapped[str] = mapped_column(String(24), default="draft")  # draft | pending_review | approved
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RoofCalculationResult(Base):
    """Deterministic, traceable calculation snapshot per takeoff item / material layer with pinned rule version."""

    __tablename__ = "roof_calculation_results"
    __table_args__ = (
        Index("ix_roof_calc_project_item", "project_id", "takeoff_item_id"),
        Index("ix_roof_calc_status", "project_id", "approval_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    page_id: Mapped[str] = mapped_column(ForeignKey("roof_document_pages.id", ondelete="CASCADE"), index=True)
    takeoff_item_id: Mapped[str] = mapped_column(
        ForeignKey("roof_takeoff_items.id", ondelete="CASCADE"), index=True
    )
    level_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_levels.id", ondelete="SET NULL"), nullable=True
    )
    assembly_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_assemblies.id", ondelete="SET NULL"), nullable=True
    )
    product_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_products.id", ondelete="SET NULL"), nullable=True
    )
    rule_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_rule_profiles.id", ondelete="SET NULL"), nullable=True
    )
    rule_version: Mapped[int] = mapped_column(Integer, default=1)
    material_name: Mapped[str] = mapped_column(String(200), default="")
    unit: Mapped[str] = mapped_column(String(24), default="SF")
    gross_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    deductions_quantity: Mapped[float] = mapped_column(Float, default=0.0)
    net_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    slope_factor: Mapped[float] = mapped_column(Float, default=1.0)
    surface_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    waste_pct: Mapped[float] = mapped_column(Float, default=0.0)
    waste_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    coverage_per_unit: Mapped[float | None] = mapped_column(Float, nullable=True)
    packaging_unit: Mapped[str] = mapped_column(String(32), default="")
    order_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    formula: Mapped[str] = mapped_column(Text, default="")
    source_refs: Mapped[dict] = mapped_column(JSON, default=dict)  # doc, page, coords, pitch, assembly, product, rule_version
    approval_status: Mapped[str] = mapped_column(String(24), default="draft")  # draft | pending_review | approved | stale
    calculated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofReviewIssue(Base):
    """Estimator review queue for uncertain AI, missing pitch/parapet/dims, unconfirmed rules & conflicts."""

    __tablename__ = "roof_review_issues"
    __table_args__ = (
        Index("ix_roof_issues_project_status", "project_id", "status"),
        Index("ix_roof_issues_page", "page_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_documents.id", ondelete="CASCADE"), nullable=True
    )
    page_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_document_pages.id", ondelete="CASCADE"), nullable=True
    )
    takeoff_item_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_takeoff_items.id", ondelete="CASCADE"), nullable=True
    )
    assembly_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_assemblies.id", ondelete="SET NULL"), nullable=True
    )
    rule_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("roof_rule_profiles.id", ondelete="SET NULL"), nullable=True
    )
    issue_type: Mapped[str] = mapped_column(String(48))  # missing_pitch | missing_parapet_height | missing_dimension | conflicting_info | missing_assembly | missing_coverage | unconfirmed_rule | unverified_geometry | uncertain_ai | ai_provider_error
    severity: Mapped[str] = mapped_column(String(16), default="warning")  # info | warning | blocking
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | resolved | dismissed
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


class RoofAuditEvent(Base):
    """Immutable audit log of rule confirmations, manual overrides, calculation approvals & revisions."""

    __tablename__ = "roof_audit_events"
    __table_args__ = (
        Index("ix_roof_audit_project_entity", "project_id", "entity_type", "entity_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    org_id: Mapped[str | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    entity_type: Mapped[str] = mapped_column(String(48))  # rule_profile | classification | takeoff_item | calculation | issue | assembly | level
    entity_id: Mapped[str] = mapped_column(String(36))
    action: Mapped[str] = mapped_column(String(48))
    actor_email: Mapped[str] = mapped_column(String(255), default="system")
    before_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoofMarkup(Base):
    """Non-quantity markups (pen, highlight, note) drawn in the shared Takeoff Studio on a Roofing page."""

    __tablename__ = "roof_markups"
    __table_args__ = (Index("ix_roof_markups_page_deleted", "page_id", "deleted_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    page_id: Mapped[str] = mapped_column(ForeignKey("roof_document_pages.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # pen | highlight | note
    points: Mapped[list] = mapped_column(JSON)
    color: Mapped[str] = mapped_column(String(20), default="#eab308")
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
