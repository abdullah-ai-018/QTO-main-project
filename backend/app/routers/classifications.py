from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.db import get_db
from app.core.deps import get_classification, get_project
from app.models import Classification, User
from app.schemas import ClassificationIn, ClassificationOut, ClassificationPatch
from app.services.facts import store as facts

router = APIRouter(tags=["classifications"])


def _check_deduct(db: Session, project_id: str, deduct_from_id: str | None, own_id: str | None = None):
    if not deduct_from_id:
        return
    target = db.get(Classification, deduct_from_id)
    if not target or target.project_id != project_id or target.kind != "linear" or target.id == own_id:
        raise HTTPException(400, "Openings can only be deducted from a wall type in this project")


@router.get("/projects/{project_id}/classifications", response_model=list[ClassificationOut])
def list_classifications(project_id: str, trade: str = "drywall", db: Session = Depends(get_db),
                         user: User = Depends(get_current_user)):
    """The conditions of one trade (drywall unless ?trade= says otherwise): trades never see each other's."""
    get_project(db, project_id, user)
    return (db.query(Classification).filter(Classification.project_id == project_id, Classification.trade == trade)
            .order_by(Classification.sort_order, Classification.created_at).all())


@router.post("/projects/{project_id}/classifications", response_model=ClassificationOut, status_code=201)
def create_classification(project_id: str, body: ClassificationIn, db: Session = Depends(get_db),
                          user: User = Depends(require_editor)):
    get_project(db, project_id, user)
    _check_deduct(db, project_id, body.deduct_from_id)
    order = db.query(Classification).filter(Classification.project_id == project_id,
                                            Classification.trade == body.trade).count()
    c = Classification(project_id=project_id, sort_order=order, **body.model_dump())
    db.add(c)
    db.commit()
    return c


@router.patch("/classifications/{cid}", response_model=ClassificationOut)
def update_classification(cid: str, body: ClassificationPatch, db: Session = Depends(get_db),
                          user: User = Depends(require_editor)):
    c = get_classification(db, cid, user)
    data = body.model_dump(exclude_unset=True)
    if "deduct_from_id" in data:
        _check_deduct(db, c.project_id, data["deduct_from_id"], c.id)
    if "is_drywall" in data and data["is_drywall"] != c.is_drywall:
        # A hand decision replaces the legend decision; keep what the model said as part of the proof.
        data["drywall_proof"] = {**(c.drywall_proof or {}), "manual": True, "by": user.email,
                                 "at": datetime.now(timezone.utc).isoformat()}
    for k, v in data.items():
        setattr(c, k, v)
    if "is_drywall" in data and c.tag:
        facts.record(db, c.project_id, "wall_type", c.tag, "wall_type.drywall", {"is_drywall": c.is_drywall}, by=user.email)
    db.commit()
    return c


@router.delete("/classifications/{cid}", status_code=204)
def delete_classification(cid: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    c = get_classification(db, cid, user)
    db.query(Classification).filter(Classification.deduct_from_id == c.id).update({"deduct_from_id": None})
    db.delete(c)  # takeoff items are removed by the database cascade
    db.commit()
    return Response(status_code=204)
