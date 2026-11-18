from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

Kind = Literal["linear", "area", "count"]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- auth ----------
class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    name: str = ""
    company: str = Field(min_length=1, max_length=200)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class UserOut(ORM):
    id: str
    org_id: str
    email: str
    name: str
    role: str


class TokenOut(BaseModel):
    token: str
    user: UserOut


# ---------- projects ----------
class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    client: str = ""
    address: str = ""
    bid_due_date: date | None = None


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    client: str | None = None
    address: str | None = None
    bid_due_date: date | None = None
    status: Literal["draft", "in_progress", "submitted", "won", "lost"] | None = None
    settings: dict[str, float] | None = None


class ProjectOut(ORM):
    id: str
    name: str
    client: str
    address: str
    bid_due_date: date | None
    status: str
    settings: dict
    created_at: datetime
    updated_at: datetime
    sheet_count: int = 0


# ---------- files & sheets ----------
class PlanFileOut(ORM):
    id: str
    project_id: str
    filename: str
    size_bytes: int
    status: str
    error: str | None
    page_count: int
    pages_done: int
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
    sort_order: int
    discipline: str | None = None
    sheet_type: str | None = None
    walls_complete: bool = False


class SheetPatch(BaseModel):
    walls_complete: bool | None = None
    number: str | None = Field(default=None, max_length=50)
    title: str | None = Field(default=None, max_length=255)
    scale_text: str | None = Field(default=None, max_length=80)
    pixels_per_foot: float | None = Field(default=None, gt=0)
    scale_source: Literal["none", "detected", "preset", "calibrated", "ai"] | None = None
    discipline: str | None = Field(default=None, max_length=30)
    sheet_type: str | None = Field(default=None, max_length=40)


# ---------- classifications ----------
class ClassificationIn(BaseModel):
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
    drywall_prob: float | None = None
    drywall_proof: dict | None = None


# ---------- AI ----------
class DrywallTypesOut(BaseModel):
    decided: int
    manual: int
    unanswered: list[str]
    model: str | None
    classifications: list[ClassificationOut]


AiKind = Literal["sheet_info", "wall_types", "door_schedule"]


class AiRunOut(ORM):
    id: str
    project_id: str
    sheet_id: str | None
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


class SheetInfoRunIn(BaseModel):
    sheet_ids: list[str] | None = None  # None = every sheet in the project
    only_new: bool = True  # skip sheets that already have a finished AI read


class ExtractIn(BaseModel):
    kind: Literal["wall_types", "door_schedule"]
    rect: list[float] = Field(min_length=4, max_length=4)  # [x0, y0, x1, y1] in sheet image px


class ApplySheetInfoIn(BaseModel):
    fields: list[Literal["number", "title", "scale", "type"]] = ["number", "title", "scale", "type"]


class ApplyClassificationsIn(BaseModel):
    items: list[ClassificationIn] = Field(min_length=1, max_length=200)


# ---------- Phase 3: wall detection ----------
class DetectWallsIn(BaseModel):
    rect: list[float] | None = Field(default=None, min_length=4, max_length=4)  # image px; None = whole sheet
    min_thickness_in: float = Field(default=2.5, gt=0, le=24)
    max_thickness_in: float = Field(default=12.0, gt=0, le=36)  # thicker: masonry / exterior
    min_length_ft: float = Field(default=1.5, gt=0, le=50)
    # auto: vector lines if the page has them, else read the scanned image
    mode: Literal["auto", "vector", "raster"] = "auto"


class DetectedWallIn(BaseModel):
    points: list[list[float]] = Field(min_length=2, max_length=2)
    classification_id: str
    index: int | None = Field(default=None, ge=0)  # position in the run's walls, for training labels
    rejected_index: int | None = Field(default=None, ge=0)  # or in the run's rejected list ("Add back")
    note: str = Field(default="", max_length=500)  # estimator's own note, kept as proof


class ApplyWallsIn(BaseModel):
    walls: list[DetectedWallIn] = Field(default=[], max_length=5000)
    skipped: list[int] = Field(default=[], max_length=5000)  # indices the user marked "not a wall"
    check_run_id: str | None = None  # AI wall check whose answers become each wall's proof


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


# ---------- rooms (ceilings) and doors ----------
class DetectBatchIn(BaseModel):
    sheet_ids: list[str] = Field(min_length=1, max_length=500)
    kinds: list[Literal["walls", "rooms", "doors"]] = Field(min_length=1, max_length=3)


class DetectDoorsIn(BaseModel):
    rect: list[float] | None = Field(default=None, min_length=4, max_length=4)


class PickedRoomIn(BaseModel):
    index: int = Field(ge=0)
    points: list[Point] = Field(min_length=3, max_length=2000)  # the user may have left it as detected
    classification_id: str


class ApplyRoomsIn(BaseModel):
    rooms: list[PickedRoomIn] = Field(min_length=1, max_length=2000)


class PickedDoorIn(BaseModel):
    index: int = Field(ge=0)
    classification_id: str


class ApplyDoorsIn(BaseModel):
    doors: list[PickedDoorIn] = Field(min_length=1, max_length=5000)
