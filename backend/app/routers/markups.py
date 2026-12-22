"""Markups on a plan: pen lines, highlights, notes and pictures, drawn by the estimator on top of the sheet.

They are kept apart from the takeoff items (they have no quantity) and soft deleted, so Undo can bring one back.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.db import get_db
from app.core.deps import get_sheet
from app.models import SheetMarkup, User
from app.schemas import MarkupIn, MarkupOut
from app.trades import registry as trade_registry

router = APIRouter(tags=["markups"])

# How many points each kind of markup has.
POINTS = {"pen": (2, 2000), "highlight": (2, 2), "note": (1, 1), "image": (2, 2)}


def _check(body: MarkupIn) -> None:
    lo, hi = POINTS[body.kind]
    if not lo <= len(body.points) <= hi:
        raise HTTPException(400, f"A {body.kind} markup needs {lo if lo == hi else f'{lo} to {hi}'} points.")
    for p in body.points:
        if len(p) != 2 or not all(isinstance(v, (int, float)) for v in p):
            raise HTTPException(400, "Each point is an x and a y.")
    if body.kind == "note" and not (body.text or "").strip():
        raise HTTPException(400, "A note needs some text.")
    if body.kind == "image" and not (body.data or "").startswith("data:image/"):
        raise HTTPException(400, "A picture must be a PNG, JPEG or similar image.")


@router.get("/sheets/{sheet_id}/markups", response_model=list[MarkupOut])
def list_markups(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
                 trade: str = "drywall"):
    get_sheet(db, sheet_id, user)
    return (db.query(SheetMarkup).filter(SheetMarkup.sheet_id == sheet_id, SheetMarkup.deleted_at.is_(None),
                                         SheetMarkup.trade == trade)
            .order_by(SheetMarkup.created_at).all())


@router.post("/sheets/{sheet_id}/markups", response_model=MarkupOut, status_code=201)
def create_markup(sheet_id: str, body: MarkupIn, db: Session = Depends(get_db), user: User = Depends(require_editor),
                  trade: str = "drywall"):
    s = get_sheet(db, sheet_id, user)
    _check(body)
    if trade not in trade_registry.ALL:
        raise HTTPException(422, "Unknown trade")
    m = SheetMarkup(sheet_id=s.id, kind=body.kind, points=body.points, color=body.color,
                    text=((body.text or "").strip() or None) if body.kind == "note" else None,
                    data=body.data if body.kind == "image" else None, created_by=user.id, trade=trade)
    db.add(m)
    db.commit()
    return m


def _markup(db: Session, markup_id: str, user: User) -> SheetMarkup:
    m = db.get(SheetMarkup, markup_id)
    if not m:
        raise HTTPException(404, "Markup not found")
    get_sheet(db, m.sheet_id, user)  # the same project check as the plan itself
    return m


@router.delete("/markups/{markup_id}", status_code=204)
def delete_markup(markup_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    m = _markup(db, markup_id, user)
    m.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return Response(status_code=204)


@router.post("/markups/{markup_id}/restore", response_model=MarkupOut)
def restore_markup(markup_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    m = _markup(db, markup_id, user)
    m.deleted_at = None
    db.commit()
    return m
