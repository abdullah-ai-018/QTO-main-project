"""HTTP routes of the flooring trade. Every route is under /trades/flooring/ so it can never clash with another trade.

Flooring's conditions and items are the shared ones (`/projects/{id}/classifications?trade=flooring`,
`/sheets/{id}/items?trade=flooring`); only what is flooring's own lives here."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, FiniteFloat
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.db import get_db
from app.core.deps import get_project, get_sheet
from app.models import AiRun, User
from app.schemas import ItemOut
from app.trades.flooring import rules
from app.trades.flooring.estimating import ATTIC_STOCK_PCT, WASTE_PCT

router = APIRouter(prefix="/trades/flooring", tags=["flooring"])


@router.get("/status")
def flooring_status():
    """What the trade can do today, so the screen never has to guess.

    `status` is the module's own, so this and the trade list can never disagree. The flags below are the honest detail:
    rooms and finishes are
    proposed for the estimator to check; nothing enters the takeoff until they accept it."""
    from app.trades.flooring import MODULE

    return {"trade": MODULE.key, "status": MODULE.status, "manual_takeoff": True, "auto_rooms": True,
            "reads_finish_schedule": True}


@router.get("/condition-types")
def condition_types():
    """The conditions an estimator can create, with the shape each one is drawn as and the unit it is billed in."""
    return {"types": [{**t, "waste_pct": WASTE_PCT[t["key"]], "attic_pct": ATTIC_STOCK_PCT[t["key"]]} for t in rules.CONDITION_TYPES], "wall_base_height_in": rules.WALL_BASE_HEIGHT_IN,
            "wall_tile_heights": [{"ft": round(ft, 4), "label": label} for ft, label in rules.WALL_TILE_HEIGHTS_FT]}


@router.get("/projects/{project_id}/by-sheet")
def quantities_by_sheet(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.trades.flooring.export import by_sheet

    return {"sheets": by_sheet(db, get_project(db, project_id, user))}


class AnalyzeIn(BaseModel):
    use_ai: bool = True     # a pasted-picture schedule may be read by the model, within the daily limit
    refresh: bool = False   # read the whole PDF again instead of using the kept reading


class AcceptedRoom(BaseModel):
    number: str = Field(default="", max_length=40)
    name: str = Field(default="", max_length=120)
    kind: str = Field(default="other", pattern="^(restroom|locker|other)$")
    points: list[tuple[FiniteFloat, FiniteFloat]] = Field(min_length=3, max_length=2000)
    floor: str = Field(default="", max_length=120)
    floor_key: str = Field(default="", max_length=30)
    floor_text: str = Field(default="", max_length=400)
    base: str = Field(default="", max_length=120)
    door_width_lf: float = Field(default=0, ge=0, le=500)


class ApplyIn(BaseModel):
    rooms: list[AcceptedRoom] = Field(min_length=1, max_length=400)
    tile_height_ft: float | None = Field(default=None, gt=0, le=20)


@router.post("/sheets/{sheet_id}/analyze", status_code=202)
def analyze_sheet(sheet_id: str, body: AnalyzeIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Start the takeoff of this sheet. It changes nothing: the rooms come back for the estimator to check."""
    from app.trades.flooring.jobs import start

    return {"job_id": start(db, get_sheet(db, sheet_id, user), user.id, body.use_ai, body.refresh)}


@router.get("/jobs/{job_id}")
def takeoff_job(job_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.trades.flooring.jobs import KIND, view

    run = db.get(AiRun, job_id)
    if run is None or run.kind != KIND:
        raise HTTPException(404, "Takeoff job not found.")
    get_project(db, run.project_id, user)  # another company's job reads as not found
    return view(run)


@router.post("/sheets/{sheet_id}/apply", status_code=201)
def apply_rooms(sheet_id: str, body: ApplyIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    from app.trades.flooring.analyze import apply

    done = apply(db, get_sheet(db, sheet_id, user), body.rooms, body.tile_height_ft, user.id)
    return {"items": [ItemOut.model_validate(i) for i in done["items"]], "skipped": done["skipped"]}
