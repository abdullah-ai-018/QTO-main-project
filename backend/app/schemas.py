from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

Kind = Literal["linear", "area", "count"]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- auth ----------
class UserOut(ORM):
    id: str
    org_id: str
    email: str
    name: str
    role: str


# ---------- projects ----------
class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    client: str = ""
    address: str = ""
    bid_due_date: date | None = None
    # The trades this job is bid on. Empty means the caller did not choose, and the server falls back to drywall.
    trades: list[str] = Field(default_factory=list)


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    client: str | None = None
    address: str | None = None
    bid_due_date: date | None = None
    status: Literal["draft", "in_progress", "submitted", "won", "lost"] | None = None
    trades: list[str] | None = None  # trades can be added to a job later; removing one hides its work, never deletes it
    settings: dict[str, float] | None = None


class ProjectOut(ORM):
    id: str
    name: str
    client: str
    address: str
    bid_due_date: date | None
    status: str
    trades: list[str]
    settings: dict
    created_at: datetime
    updated_at: datetime
    sheet_count: int = 0


# ---------- files & sheets ----------
class ProcessingStep(BaseModel):
    """One step of a PDF's processing gate: state is done, running or failed; message is for the progress popup."""
    key: str
    label: str
    state: Literal["done", "running", "failed"]
    message: str


class PlanFileOut(ORM):
    id: str
    project_id: str
    filename: str
    size_bytes: int
    status: str
    error: str | None
    page_count: int
    pages_done: int
    replaces_id: str | None = None
    # Scanned pages still waiting for their OCR (queued or being read). The file is ready without them.
    ocr_pending: int = 0
    # True only when render, page text, title block, classification and OCR are all finished. Sheets open only then.
    processing_done: bool = False
    processing_steps: list[ProcessingStep] = []
    # Set when this upload was a PDF read here before: "restored" (it had been deleted or replaced) or
    # "already_here" (it is in use). Its earlier work comes back and nothing is read again.
    restored: str | None = None
    restored_walls: int | None = None
    created_at: datetime


class SheetOut(ORM):
    id: str
    project_id: str
    file_id: str
    page_index: int
    number: str
    title: str
    width: int
    height: int
    dpi: float
    scale_text: str | None
    pixels_per_foot: float | None
    scale_source: str
    scale_verified: bool = False
    scale_verified_by: str | None = None
    scale_verified_at: datetime | None = None
    scale_verification: dict | None = None
    sort_order: int
    discipline: str | None = None
    sheet_type: str | None = None
    walls_complete: bool = False
    wall_height_ft: float | None = None
    wall_height_note: str | None = None


class SheetPatch(BaseModel):
    walls_complete: bool | None = None
    wall_height_ft: float | None = Field(default=None, gt=0, le=200, allow_inf_nan=False)
    wall_height_note: str | None = Field(default=None, max_length=300)
    number: str | None = Field(default=None, max_length=50)
    title: str | None = Field(default=None, max_length=255)
    scale_text: str | None = Field(default=None, max_length=80)
    pixels_per_foot: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    scale_source: Literal["none", "detected", "preset", "calibrated", "ai"] | None = None
    scale_verified: bool | None = None
    discipline: str | None = Field(default=None, max_length=30)
    sheet_type: str | None = Field(default=None, max_length=40)


# ---------- classifications ----------
class DuplicateIn(BaseModel):
    """Copy a traced item: a little way off on the same sheet, or (with sheet_id) at the same place on another sheet."""
    dx: float = 0.0
    dy: float = 0.0
    sheet_id: str | None = None


class ClassificationIn(BaseModel):
    trade: Literal["drywall", "flooring", "roofing"] = "drywall"  # which trade owns this condition
    name: str = Field(min_length=1, max_length=200)
    kind: Kind
    color: str = "#2563eb"
    height_ft: float = Field(default=10.0, ge=0)
    sides: int = Field(default=2, ge=0, le=2)
    layers: int = Field(default=1, ge=0, le=6)
    board_width_ft: float = Field(default=4.0, gt=0)
    board_length_ft: float = Field(default=12.0, gt=0)
    waste_pct: float = Field(default=10.0, ge=0, le=100)
    stud_spacing_in: float = Field(default=16.0, gt=0)
    include_framing: bool = True
    tag: str = Field(default="", max_length=30)
    notes: str = ""
    source: Literal["manual", "ai"] = "manual"
    opening_width_ft: float | None = Field(default=None, gt=0)
    opening_height_ft: float | None = Field(default=None, gt=0)
    deduct_from_id: str | None = None
    schedule_qty: int | None = Field(default=None, ge=0)


class ClassificationPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    color: str | None = None
    height_ft: float | None = Field(default=None, ge=0)
    sides: int | None = Field(default=None, ge=0, le=2)
    layers: int | None = Field(default=None, ge=0, le=6)
    board_width_ft: float | None = Field(default=None, gt=0)
    board_length_ft: float | None = Field(default=None, gt=0)
    waste_pct: float | None = Field(default=None, ge=0, le=100)
    stud_spacing_in: float | None = Field(default=None, gt=0)
    include_framing: bool | None = None
    sort_order: int | None = None
    tag: str | None = Field(default=None, max_length=30)
    notes: str | None = None
    opening_width_ft: float | None = Field(default=None, gt=0)
    opening_height_ft: float | None = Field(default=None, gt=0)
    deduct_from_id: str | None = None
    schedule_qty: int | None = Field(default=None, ge=0)
    is_drywall: bool | None = None  # set by hand: overrides the legend decision


class ClassificationOut(ORM):
    id: str
    trade: str = "drywall"
    project_id: str
    name: str
    kind: str
    color: str
    height_ft: float
    sides: int
    layers: int
    board_width_ft: float
    board_length_ft: float
    waste_pct: float
    stud_spacing_in: float
    include_framing: bool
    sort_order: int
    tag: str
    notes: str
    source: str
    opening_width_ft: float | None
    opening_height_ft: float | None
    deduct_from_id: str | None
    schedule_qty: int | None
    is_drywall: bool | None = None
    build: dict | None = None
    drywall_prob: float | None = None
    drywall_proof: dict | None = None

    @computed_field
    @property
    def legend_build(self) -> dict | None:
        """What the legend puts on each side (board and layers), so the materials form opens already filled in."""
        if self.kind != "linear":
            return None
        from app.services.takeoff.materials import build_of

        found = build_of(None, self)
        return {"sides": found["sides"], "framing": {"include": found["include_framing"],
                                                    "spacing_in": found["stud_spacing_in"]}}


class AiRunOut(ORM):
    id: str
    project_id: str
    sheet_id: str | None
    file_id: str | None = None
    kind: str
    parent_id: str | None = None
    status: str
    rect: list[float] | None
    result: dict | None
    error: str | None
    model: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: float | None = None
    created_at: datetime


class WallReviewIn(BaseModel):
    action: Literal["keep", "remove", "change_type", "reverify"]
    tag: str | None = Field(default=None, min_length=1, max_length=60)
    note: str = Field(default="", max_length=1000)


class TrainingStatsOut(BaseModel):
    sheets_labeled: int
    sheets_complete: int
    walls: int
    not_walls: int
    manual_walls: int  # drawn by hand on complete sheets: walls the detector missed


# ---------- takeoff items ----------
Point = list[float]


class ItemIn(BaseModel):
    classification_id: str
    points: list[Point] = Field(min_length=1, max_length=5000)


class ItemPatch(BaseModel):
    classification_id: str | None = None
    points: list[Point] | None = Field(default=None, min_length=1, max_length=5000)
    holes: list[list[Point]] | None = Field(default=None, max_length=200)  # area cutouts; [] removes all


class ItemOut(ORM):
    id: str
    sheet_id: str
    classification_id: str
    kind: str
    points: list[Point]
    quantity: float | None
    evidence: dict | None = None
    holes: list[list[Point]] | None = None
    created_at: datetime


# ---------- rooms (ceilings) ----------
class DetectRoomsIn(BaseModel):
    rect: list[float] | None = Field(default=None, min_length=4, max_length=4)  # image px; None = whole sheet
    min_thickness_in: float = Field(default=2.5, gt=0, le=24)
    max_thickness_in: float = Field(default=12.0, gt=0, le=36)
    min_length_ft: float = Field(default=1.5, gt=0, le=50)
    mode: Literal["auto", "vector", "raster"] = "auto"


class PickedRoomIn(BaseModel):
    index: int = Field(ge=0)
    points: list[Point] = Field(min_length=3, max_length=2000)  # the user may have left it as detected
    classification_id: str


class ApplyRoomsIn(BaseModel):
    rooms: list[PickedRoomIn] = Field(min_length=1, max_length=2000)


# ---------- QTO Assistant ----------
class AssistantClarification(BaseModel):
    question: str = Field(min_length=1, max_length=600)
    sheet_id: str | None = Field(default=None, max_length=36)
    file_id: str | None = Field(default=None, max_length=36)


class AssistantTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)
    clarification: AssistantClarification | None = None


class AssistantChatIn(BaseModel):
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{16,64}$")
    message: str = Field(max_length=4000)
    sheet_id: str | None = Field(default=None, max_length=36)  # the sheet the estimator has open; preferred in search
    history: list[AssistantTurn] = Field(default_factory=list, max_length=40)


class AssistantCitation(BaseModel):
    label: str  # "Sheet A-103 · page 12"
    sheet_id: str | None = None
    file_id: str | None = None
    page_number: int | None = None
    sheet_number: str = ""
    quote: str = ""


class HeightOption(BaseModel):
    """One height the saved context holds, copied from it (never computed by the model)."""
    label: str
    height_ft: float
    source: Literal["legend", "section", "traced", "drawing"]
    sheet: str | None = None
    page: int | None = None
    method: Literal["printed", "computed", "measured", "traced"]
    tag: str = ""
    note: str = ""
    share: float | None = None
    room: str = ""
    from_level: str = ""
    to_level: str = ""
    more_sources: list[dict] = Field(default_factory=list)


class MeasureRun(BaseModel):
    """One traced wall a chosen height could be saved to."""

    id: str
    sheet: str = ""
    length_ft: float | None = None
    height: str = ""  # what it uses now
    split: bool = False  # it has parts, which one height would replace


class MeasureAction(BaseModel):
    """Offered to an editor (no printed height, several heights, a short wall, or on request): one section measurement
    for this tag. Nothing is measured or saved until the estimator presses it."""
    tag: str
    sheet_id: str | None = None
    item_ids: list[str] = Field(default_factory=list)  # the traced runs of this wall type a chosen height is saved to
    reason: str = ""  # why a measurement is offered
    runs: list[MeasureRun] = Field(default_factory=list)


class AssistantChatOut(BaseModel):
    answer: str
    status: Literal["answered", "clarification", "no_answer", "out_of_scope", "other_trade", "unavailable", "not_ready"]
    citations: list[AssistantCitation] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    clarification: AssistantClarification | None = None
    height_options: list[HeightOption] = Field(default_factory=list)
    measure_action: MeasureAction | None = None


class OcrStateOut(BaseModel):
    status: str | None = None  # read | read from cache | skipped: over the per-PDF limit | timed out | could not read
    reason: str | None = None
    seconds: float | None = None
    engine: str | None = None
    at: str | None = None
    pending: bool = False  # a retry is queued or running


class OcrPageOut(BaseModel):
    sheet_id: str
    ocr: OcrStateOut | None = None


class OcrRetryOut(BaseModel):
    sheet_id: str
    task_id: str
    state: str
    ocr: OcrStateOut | None = None


class SectionHeightsIn(BaseModel):
    tag: str = Field(min_length=1, max_length=30)
    refresh: bool = False
    measure: bool = False  # the estimator asks for a measurement even when a height is printed
    sections: list[str] = Field(default_factory=list, max_length=2)  # sheet names to measure, e.g. ["A-501", "A-502"]
    points: dict[str, list[float]] = Field(default_factory=dict)  # optional: {sheet name: [x, y]} the cut point, sheet px
    trace_points: list[tuple[float, float]] | None = Field(default=None, min_length=2, max_length=5000)
    section_reference: str | None = Field(default=None, max_length=60)


class SectionHeightSource(BaseModel):
    sheet: str = ""
    page: int | None = None
    method: str
    note: str = ""


class SectionHeightVariant(BaseModel):
    top: Literal["deck", "ceiling", "partial", "unknown"]
    height_ft: float
    label: str
    method: Literal["printed", "computed", "measured"]
    confidence: float
    sheet: str = ""
    page: int | None = None
    note: str = ""
    sources: list[SectionHeightSource] = Field(default_factory=list)


class SectionHeightsOut(BaseModel):
    tag: str
    variants: list[SectionHeightVariant] = Field(default_factory=list)
    statements: list[str] = Field(default_factory=list)  # one line per named section: the height and its accuracy
    sections: list[str] = Field(default_factory=list)
    usage: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    pages: list[dict] = Field(default_factory=list)
    cached: bool = False


class AssistantStartOut(BaseModel):
    greeting: str
    suggestions: list[str] = Field(default_factory=list)
    ready: bool
    note: str | None = None


# ---------- markups (pen, highlight, note, picture) ----------
class MarkupIn(BaseModel):
    kind: Literal["pen", "highlight", "note", "image"]
    points: list[Point] = Field(min_length=1, max_length=2000)
    color: str = Field(default="#dc2626", pattern=r"^#[0-9a-fA-F]{6}$")
    text: str | None = Field(default=None, max_length=500)
    data: str | None = Field(default=None, max_length=2_800_000)  # a picture: about 2 MB as a data URL


class MarkupOut(ORM):
    id: str
    sheet_id: str
    kind: str
    points: list[Point]
    color: str
    text: str | None = None
    data: str | None = None
    created_at: datetime

class WallPartIn(BaseModel):
    """One part of a traced wall: the fraction of its length that goes to one height."""
    share: float = Field(gt=0, le=1, allow_inf_nan=False)
    height_ft: float = Field(gt=0, le=200, allow_inf_nan=False)
    height_label: str = Field(default="", max_length=120)
    # "estimator" typed or chose it; "legend", "room" and "section" are filled in by the system and flagged to check.
    source: Literal["estimator", "legend", "room", "section"] = "estimator"


class WallHeightsIn(BaseModel):
    parts: list[WallPartIn] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def shares_make_the_whole_wall(self):
        if abs(sum(part.share for part in self.parts) - 1) > 0.001:
            raise ValueError("The parts must add up to the whole wall (shares sum to 1)")
        return self
