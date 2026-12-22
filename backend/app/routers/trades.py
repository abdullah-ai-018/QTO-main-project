"""Which trades exist, and which of them a project is bid on.

/trades is the whole catalogue (what an estimator may pick from when they start a job). /projects/{id}/trades is the
shorter list that job actually chose, and it is the one every screen inside a project follows."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.db import get_db
from app.core.deps import get_project
from app.models import User
from app.trades import registry
from app.trades.base import TradeModule

router = APIRouter(tags=["trades"])


def _out(module: TradeModule) -> dict:
    return {
        "key": module.key,
        "label": module.label,
        "status": module.status,
        "assistant_title": module.assistant_title or f"{module.label} assistant",
        "can_export": module.export is not None,
        "has_own_processing": module.processing_steps is not None,
    }


@router.get("/trades")
def list_trades():
    """Every trade switched on in ENABLED_TRADES, in display order: what a new project may be bid on."""
    return [_out(m) for m in registry.enabled()]


@router.get("/projects/{project_id}/trades")
def project_trades(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The trades this project chose. Only these are offered inside the project, and only these are waited for while
    its PDFs are processed."""
    return [_out(m) for m in registry.of_project(get_project(db, project_id, user))]
