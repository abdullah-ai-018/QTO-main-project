import uuid
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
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


def uid() -> str:
    return str(uuid.uuid4())


DEFAULT_PROJECT_SETTINGS = {
    "screws_per_sqft": 1.0,
    "tape_ft_per_1000_sqft": 380.0,
    "mud_buckets_per_1000_sqft": 3.0,
    # The sheet an estimator takes cement backer board off in (3x5 ft); gypsum keeps the wall type's own sheet size.
    "cement_board_width_ft": 3.0,
    "cement_board_length_ft": 5.0,
}


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(255), default="")  # unused: there is no login
    # owner | admin | estimator | viewer, or member: a person a project's team added, who sees only that project
    role: Mapped[str] = mapped_column(String(20), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    org_id: Mapped[str] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    client: Mapped[str] = mapped_column(String(200), default="")
    address: Mapped[str] = mapped_column(String(300), default="")
    bid_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    # The trades the estimator chose for this job, e.g. ["drywall", "flooring"]. Only these are offered on the project,
    # only their processing steps run, and only their work is exported. Never empty.
    trades: Mapped[list] = mapped_column(JSON, default=lambda: ["drywall"], server_default='["drywall"]')
    settings: Mapped[dict] = mapped_column(JSON, default=lambda: dict(DEFAULT_PROJECT_SETTINGS))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PlanFile(Base):
    __tablename__ = "plan_files"
    __table_args__ = (Index("ix_plan_files_project_sha256", "project_id", "sha256"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(300))
    path: Mapped[str] = mapped_column(String(500))
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(20), default="uploaded")  # uploaded | processing | ready | failed
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    pages_done: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Set when the same plan is uploaded again: the old copy stays in the database but is hidden everywhere.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    # The PDF this upload replaces ("Replace PDF"). It stays in use until this one is ready, then it is archived.
    replaces_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # The document context indexing: when the running task started (cleared when it ends; a task killed at its hard
    # limit leaves it set, so the gate can report the step as failed), and why the last run stopped early.
    context_index_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    context_index_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ContextDeletion(Base):
    """Durable cleanup requests for records in the separate document database."""

    __tablename__ = "document_context_deletions"
    scope: Mapped[str] = mapped_column(String(12), primary_key=True)
    target_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Sheet(Base):
    __tablename__ = "sheets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(ForeignKey("plan_files.id", ondelete="CASCADE"), index=True)
    page_index: Mapped[int] = mapped_column(Integer)
    number: Mapped[str] = mapped_column(String(50), default="")
    title: Mapped[str] = mapped_column(String(255), default="")
    image_path: Mapped[str] = mapped_column(String(500))
    thumb_path: Mapped[str] = mapped_column(String(500))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    dpi: Mapped[float] = mapped_column(Float)
    scale_text: Mapped[str | None] = mapped_column(String(80), nullable=True)
    pixels_per_foot: Mapped[float | None] = mapped_column(Float, nullable=True)
    scale_source: Mapped[str] = mapped_column(String(20), default="none")  # none | detected | preset | calibrated | ai
    scale_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    scale_verified_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    scale_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scale_verification: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    discipline: Mapped[str | None] = mapped_column(String(30), nullable=True)
    sheet_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Phase 4: user says every wall on this sheet is now in the takeoff, so it can be a training mask.
    walls_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    # Wall height of this floor plan, in feet, as entered or confirmed by the estimator (often read from the chatbot).
    wall_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    wall_height_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)  # its file was replaced
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Classification(Base):
    """A drywall condition: a wall type (linear), a ceiling/soffit (area) or a counted item."""

    __tablename__ = "classifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))  # linear | area | count
    trade: Mapped[str] = mapped_column(String(20), default="drywall", server_default="drywall", index=True)  # which trade owns this row
    color: Mapped[str] = mapped_column(String(20), default="#2563eb")
    height_ft: Mapped[float] = mapped_column(Float, default=10.0)
    sides: Mapped[int] = mapped_column(Integer, default=2)
    layers: Mapped[int] = mapped_column(Integer, default=1)
    board_width_ft: Mapped[float] = mapped_column(Float, default=4.0)
    board_length_ft: Mapped[float] = mapped_column(Float, default=12.0)
    waste_pct: Mapped[float] = mapped_column(Float, default=10.0)
    stud_spacing_in: Mapped[float] = mapped_column(Float, default=16.0)
    include_framing: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    # Phase 2
    tag: Mapped[str] = mapped_column(String(30), default="")  # e.g. "A3" from the partition legend
    notes: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(10), default="manual")  # manual | ai
    # Count conditions that are openings (doors/windows): deducted from a wall type's board.
    opening_width_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    opening_height_ft: Mapped[float | None] = mapped_column(Float, nullable=True)
    deduct_from_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    schedule_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)  # from the door schedule
    # Drywall scope of a wall type, decided from its legend line (Jev) or by hand. None = not decided yet.
    is_drywall: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    drywall_prob: Mapped[float | None] = mapped_column(Float, nullable=True)
    drywall_proof: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # legend line, model, who, when
    # What goes on each side of this wall type, as chosen by the estimator:
    # {"sides": [{"name": "Side A", "material": "5/8\" Type X GWB", "layers": 2}, ...], "framing": {"include": true, "spacing_in": 16}}
    # None = not chosen: the layers and sides above are used.
    build: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AiRun(Base):
    """A background job and its progress, provider usage, and result."""

    __tablename__ = "ai_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    sheet_id: Mapped[str | None] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str | None] = mapped_column(ForeignKey("plan_files.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # sheet_info | wall_types | door_schedule | wall_detect | wall_check
    trade: Mapped[str] = mapped_column(String(20), default="drywall", server_default="drywall", index=True)  # which trade owns this row
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # wall_check -> its wall_detect run
    status: Mapped[str] = mapped_column(String(10), default="queued")  # queued | running | paused | done | failed | applied | dismissed
    rect: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [x0, y0, x1, y1] sheet image px
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(60), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)  # None: some call's price unknown
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class WallPage(Base):
    """Page classification, catalog evidence, and the original detection checkpoint."""

    __tablename__ = "wall_pages"
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), primary_key=True)
    classification: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    wall_types: Mapped[list | None] = mapped_column(JSON, nullable=True)
    catalog_stage: Mapped[str] = mapped_column(String(24), default="page_classification")
    catalog_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    catalog_warning: Mapped[str | None] = mapped_column(Text, nullable=True)
    detected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    red_ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detection_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    detection_coverage: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # OCR state of this page: status, reason, seconds, engine, at (see services/documents/ocr_fallback.py). Kept apart
    # from detection_coverage, which a rescan replaces.
    ocr: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WallTypeColor(Base):
    """Keep the same visible assignment for a tag across every sheet in a project."""

    __tablename__ = "wall_type_colors"
    __table_args__ = (UniqueConstraint("project_id", "color"),)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    tag_key: Mapped[str] = mapped_column(String(60), primary_key=True)
    color: Mapped[str] = mapped_column(String(7))


class WallInstance(Base):
    """A stable detection paired with its annotations, verification, and estimator history."""

    __tablename__ = "wall_instances"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    detection: Mapped[dict] = mapped_column(JSON)
    wall_type: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    annotation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    verification: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    review_status: Mapped[str] = mapped_column(String(12), default="pending")
    review_type: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    history: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class WallLabel(Base):
    """Phase 4 training data: what the user decided about one detected wall during review."""

    __tablename__ = "wall_labels"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("ai_runs.id", ondelete="CASCADE"), index=True)
    # position in the run's result["walls"]; len(walls) + i is result["rejected"][i] (added back by the user)
    wall_index: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(10))  # wall | not_wall
    points: Mapped[list] = mapped_column(JSON)  # as detected, sheet image px
    thickness_in: Mapped[float] = mapped_column(Float)
    length_ft: Mapped[float] = mapped_column(Float)
    tag: Mapped[str] = mapped_column(String(30), default="")
    classification_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    item_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # takeoff item it became
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SectionHeightResult(Base):
    """The wall heights the sections show for one wall type on one floor plan, kept so the model is not asked twice."""

    __tablename__ = "section_height_results"
    __table_args__ = (UniqueConstraint("sheet_id", "tag", name="uq_section_height_sheet_tag"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    tag: Mapped[str] = mapped_column(String(30))  # upper case
    result: Mapped[dict] = mapped_column(JSON)
    extractor_version: Mapped[int] = mapped_column(Integer)  # stale when the page text was read again
    page_count: Mapped[int] = mapped_column(Integer)  # ...or when pages were added to or removed from the set
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class TakeoffItem(Base):
    __tablename__ = "takeoff_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    classification_id: Mapped[str] = mapped_column(
        ForeignKey("classifications.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(10))
    points: Mapped[list] = mapped_column(JSON)  # [[x, y], ...] in sheet image pixels
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)  # ft | sq ft | count
    # Proof: how this item was found (geometry, tag, AI answers with reasons) and who approved/edited it.
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    holes: Mapped[list | None] = mapped_column(JSON, nullable=True)  # area cutouts: [[[x, y], ...], ...]
    # Soft delete, so Undo can bring an item back with its proof and history intact.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SheetMarkup(Base):
    """A markup drawn on a plan: a pen line, a highlight, a note or a picture. Soft deleted, so Undo can bring it back."""

    __tablename__ = "sheet_markups"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    sheet_id: Mapped[str] = mapped_column(ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12))  # pen | highlight | note | image
    points: Mapped[list] = mapped_column(JSON)  # sheet image pixels; see the router for the count per kind
    color: Mapped[str] = mapped_column(String(7), default="#dc2626")
    text: Mapped[str | None] = mapped_column(String(500), nullable=True)  # note text
    data: Mapped[str | None] = mapped_column(Text, nullable=True)  # picture as a data URL (image only)
    trade: Mapped[str] = mapped_column(String(20), default="drywall", server_default="drywall")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectFact(Base):
    """One thing known about a project (a floor height, a scale, a wall type's boards) with where it came from and who
    confirmed it. The estimator's work is written here as it happens, so every feature, the assistant included, reads
    the same facts. One current fact per (project, subject, key); earlier values stay in project_fact_events."""

    __tablename__ = "project_facts"
    __table_args__ = (UniqueConstraint("project_id", "subject_type", "subject_key", "key", name="uq_project_fact"),)
    trade: Mapped[str] = mapped_column(String(20), default="drywall", server_default="drywall", index=True)  # which trade owns this row
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    subject_type: Mapped[str] = mapped_column(String(20))  # project | sheet | wall_type | wall_item
    subject_key: Mapped[str] = mapped_column(String(100))  # sheet number, wall tag or item id (not a sheet id: survives re-upload)
    key: Mapped[str] = mapped_column(String(60))  # height.floor | scale.sheet | wall_type.build | wall_item.height ...
    value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="estimator")  # estimator | pdf_text | legend_ai | section_measure
    status: Mapped[str] = mapped_column(String(12), default="confirmed")  # proposed | confirmed | stale
    confirmed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ProjectFactEvent(Base):
    """Append-only history of the facts: what changed, from what, by whom."""

    __tablename__ = "project_fact_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    fact_id: Mapped[str] = mapped_column(String(36), index=True)
    subject_type: Mapped[str] = mapped_column(String(20))
    subject_key: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(60))
    old: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    new: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OpenQuestion(Base):
    """Something the system could not decide and a person has to: asked once, answered with one click, and the answer
    becomes a fact. The list is rebuilt from the project's real state, so a question closes by itself once answered."""

    __tablename__ = "open_questions"
    __table_args__ = (UniqueConstraint("project_id", "dedupe_key", name="uq_open_question"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # height_missing | scale_unverified | wall_input | rated_not_deck
    trade: Mapped[str] = mapped_column(String(20), default="drywall", server_default="drywall", index=True)  # which trade owns this row
    subject_type: Mapped[str] = mapped_column(String(20))
    subject_key: Mapped[str] = mapped_column(String(100))
    sheet_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    prompt: Mapped[str] = mapped_column(String(400))
    options: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [{"label", "value"}] suggestions, never auto-applied
    dedupe_key: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(12), default="open")  # open | resolved | dismissed | closed
    resolved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TradeProcessingJob(Base):
    """Persisted per-file, per-trade processing pipeline execution, stages, identified sheets, and errors."""

    __tablename__ = "trade_processing_jobs"
    __table_args__ = (UniqueConstraint("file_id", "trade", name="uq_trade_processing_file_trade"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(ForeignKey("plan_files.id", ondelete="CASCADE"), index=True)
    trade: Mapped[str] = mapped_column(String(24), index=True)
    status: Mapped[str] = mapped_column(String(24), default="queued")  # queued | running | completed | warning | failed
    current_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    stages: Mapped[list] = mapped_column(JSON, default=list)
    identified_sheets: Mapped[list] = mapped_column(JSON, default=list)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
