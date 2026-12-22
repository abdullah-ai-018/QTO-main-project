"""HTTP routes of the flooring trade. Every route is under /trades/flooring/ so it can never clash with another trade.

Flooring's conditions and items are the shared ones (`/projects/{id}/classifications?trade=flooring`,
`/sheets/{id}/items?trade=flooring`); only what is flooring's own lives here."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.db import get_db
from app.core.deps import get_project
from app.models import User
from app.trades.flooring import rules

router = APIRouter(prefix="/trades/flooring", tags=["flooring"])


@router.get("/status")
def flooring_status():
    """What the trade can do today, so the screen never has to guess.

    `status` is the module's own, so this and the trade list can never disagree. The flags below are the honest detail:
    an estimator can measure and download a floor by hand; nothing is found for them yet."""
    from app.trades.flooring import MODULE

    return {"trade": MODULE.key, "status": MODULE.status, "manual_takeoff": True, "auto_rooms": False,
            "reads_finish_schedule": False}


@router.get("/condition-types")
def condition_types():
    """The conditions an estimator can create, with the shape each one is drawn as and the unit it is billed in."""
    return {"types": list(rules.CONDITION_TYPES), "wall_base_height_in": rules.WALL_BASE_HEIGHT_IN,
            "wall_tile_heights": [{"ft": round(ft, 4), "label": label} for ft, label in rules.WALL_TILE_HEIGHTS_FT]}


@router.get("/projects/{project_id}/by-sheet")
def quantities_by_sheet(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    from app.trades.flooring.export import by_sheet

    return {"sheets": by_sheet(db, get_project(db, project_id, user))}
