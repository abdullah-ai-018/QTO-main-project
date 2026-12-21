"""Project facts and open questions: what is known about the plan set, and what still needs the estimator."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.db import get_db
from app.core.deps import get_project
from app.models import OpenQuestion, Sheet, TakeoffItem, User
from app.services.facts import questions
from app.services.facts import store as facts

router = APIRouter(tags=["facts"])


def _fact(f) -> dict:
    return {"id": f.id, "subject_type": f.subject_type, "subject_key": f.subject_key, "key": f.key, "value": f.value,
            "source": f.source, "status": f.status, "confirmed_by": f.confirmed_by,
            "confirmed_at": f.confirmed_at.isoformat() if f.confirmed_at else None, "revision": f.revision}


def _question(q: OpenQuestion) -> dict:
    return {"id": q.id, "kind": q.kind, "subject_type": q.subject_type, "subject_key": q.subject_key,
            "sheet_id": q.sheet_id, "prompt": q.prompt, "options": q.options or [], "status": q.status}


class AnswerIn(BaseModel):
    value: dict = Field(default_factory=dict)


@router.get("/projects/{project_id}/facts")
def list_facts(project_id: str, subject_type: str | None = None, subject_key: str | None = None,
               trade: str | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Project facts; ?trade= limits them to one trade (no value = shared view of every trade)."""
    get_project(db, project_id, user)
    found = facts.facts_for(db, project_id, subject_type, subject_key)
    return [_fact(f) for f in found if trade is None or f.trade == trade]


@router.get("/projects/{project_id}/open-questions")
def list_open_questions(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    project = get_project(db, project_id, user)
    open_ones = questions.refresh(db, project)
    db.commit()
    return [_question(q) for q in open_ones]


def _own_question(db: Session, question_id: str, user: User) -> OpenQuestion:
    # the row is locked until commit, so a double click or a second tab waits and then finds the question closed
    q = db.query(OpenQuestion).filter(OpenQuestion.id == question_id).with_for_update().one_or_none()
    if q is None:
        raise HTTPException(404, "Question not found")
    get_project(db, q.project_id, user)
    if q.status != "open":
        raise HTTPException(409, "This question is already closed.")
    return q


def _close(q: OpenQuestion, status: str, user: User) -> None:
    q.status, q.resolved_by, q.resolved_at = status, user.email, datetime.now(timezone.utc)


@router.post("/open-questions/{question_id}/resolve")
def resolve_question(question_id: str, body: AnswerIn, db: Session = Depends(get_db),
                     user: User = Depends(require_editor)):
    """Apply the estimator's answer, record it as a fact and close the question."""
    q = _own_question(db, question_id, user)
    value = body.value or {}
    sheet = (db.query(Sheet).filter(Sheet.id == q.sheet_id).with_for_update().one_or_none()) if q.sheet_id else None
    if q.kind in ("scale_unverified", "height_missing") and sheet is None:
        raise HTTPException(404, "The page of this question is gone.")
    if q.kind == "scale_unverified" and sheet and value.get("confirm_scale"):
        if not sheet.pixels_per_foot:
            raise HTTPException(400, "Set a page scale before verifying it.")
        sheet.scale_verified, sheet.scale_verified_by = True, user.id
        sheet.scale_verified_at = datetime.now(timezone.utc)
        sheet.scale_verification = {"method": "manual", "label": sheet.scale_text,
                                    "pixels_per_foot": sheet.pixels_per_foot, "page_number": sheet.page_index + 1}
        facts.record(db, q.project_id, "sheet", facts.sheet_key(sheet), "scale.sheet",
                     {"label": sheet.scale_text, "pixels_per_foot": sheet.pixels_per_foot, "source": sheet.scale_source},
                     by=user.email)
    elif q.kind == "height_missing" and sheet:
        height = value.get("height_ft")
        if not isinstance(height, (int, float)) or isinstance(height, bool) or not 0 < height <= 200:
            raise HTTPException(400, "Enter the wall height in feet (more than 0, at most 200).")
        sheet.wall_height_ft = float(height)
        facts.record(db, q.project_id, "sheet", facts.sheet_key(sheet), "height.floor",
                     {"height_ft": float(height), "note": sheet.wall_height_note}, by=user.email)
    elif q.kind == "rated_not_deck":
        item = db.get(TakeoffItem, q.subject_key)
        if item is None or item.deleted_at:
            raise HTTPException(404, "The wall is gone.")
        if value.get("keep"):
            facts.record(db, q.project_id, "wall_item", item.id, "height.rated_ok",
                         {"height_ft": (item.evidence or {}).get("height_ft")}, by=user.email)
        else:
            height = value.get("height_ft")
            if not isinstance(height, (int, float)) or isinstance(height, bool) or not 0 < height <= 200:
                raise HTTPException(400, "Choose one of the heights offered.")
            now = datetime.now(timezone.utc).isoformat()
            evidence = dict(item.evidence or {})
            evidence["height_ft"] = float(height)
            evidence["history"] = [*evidence.get("history", []),
                                   {"at": now, "by": user.email, "action": f"height set to {height:g} ft (rated wall)"}]
            item.evidence = evidence
            facts.record(db, q.project_id, "wall_item", item.id, "height.wall",
                         {"height_ft": float(height), "sheet": facts.sheet_key(sheet) if sheet else None}, by=user.email)
    else:
        raise HTTPException(400, "This question is answered where the wall is: open the wall and set its materials.")
    _close(q, "resolved", user)
    db.commit()
    return _question(q)


@router.post("/open-questions/{question_id}/dismiss")
def dismiss_question(question_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """The estimator says this does not need an answer; it is not asked again."""
    q = _own_question(db, question_id, user)
    _close(q, "dismissed", user)
    db.commit()
    return _question(q)
