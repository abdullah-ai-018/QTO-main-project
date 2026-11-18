"""Automatic rooms (ceiling areas) and door counts. Same flow as walls: detect, review, apply with proof."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import require_editor
from app.core.db import get_db
from app.core.deps import get_sheet
from app.models import AiRun, Classification, TakeoffItem, User, uid
from app.schemas import AiRunOut, ApplyDoorsIn, ApplyRoomsIn, DetectDoorsIn, DetectWallsIn, ItemOut
from app.services.takeoff.geometry import compute_quantity, validate_points
from app.services.detection.runs import run_detection

router = APIRouter(tags=["rooms & doors"])


def _need_scale(s):
    if not s.pixels_per_foot:
        raise HTTPException(400, "Set this sheet's scale first.")


def _run(db: Session, run_id: str, kind: str, user: User):
    run = db.get(AiRun, run_id)
    if not run or run.kind != kind:
        raise HTTPException(404, "Detection run not found")
    s = get_sheet(db, run.sheet_id, user)
    if run.status not in ("done", "applied"):
        raise HTTPException(400, "This detection has nothing to apply")
    return run, s


@router.post("/sheets/{sheet_id}/detect-rooms", response_model=AiRunOut, status_code=201)
def detect_rooms_ep(sheet_id: str, body: DetectWallsIn, db: Session = Depends(get_db),
                    user: User = Depends(require_editor)):
    s = get_sheet(db, sheet_id, user)
    _need_scale(s)
    run = AiRun(project_id=s.project_id, sheet_id=s.id, kind="room_detect", rect=body.rect, created_by=user.id)
    run_detection(db, run, s, body)
    db.add(run)
    db.commit()
    return run


@router.post("/ai/runs/{run_id}/apply-rooms", response_model=list[ItemOut], status_code=201)
def apply_rooms(run_id: str, body: ApplyRoomsIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    run, s = _run(db, run_id, "room_detect", user)
    found = (run.result or {}).get("rooms", [])
    idx = [r.index for r in body.rooms]
    if any(i >= len(found) for i in idx) or len(idx) != len(set(idx)):
        raise HTTPException(400, "Room index out of range or used twice")
    classes = {c.id: c for c in db.query(Classification).filter(Classification.project_id == s.project_id)}
    now = datetime.now(timezone.utc).isoformat()
    items = []
    for r in body.rooms:
        c = classes.get(r.classification_id)
        if not c or c.kind != "area":
            raise HTTPException(400, "Every room needs a ceiling or area condition from this project")
        err = validate_points("area", r.points)
        if err:
            raise HTTPException(400, err)
        d = found[r.index]
        ev = {"source": d.get("source", "vector"), "detect_run_id": run.id, "approved_by": user.email,
              "approved_at": now, "room_name": d.get("name") or "",
              "geometry": {"drawn_as": "space enclosed by detected walls (door openings closed)",
                           "area_sqft": d.get("area_sqft"), "points": d["points"], "moved": d["points"] != r.points},
              "wall_type": {"id": c.id, "tag": c.tag, "name": c.name, "from": c.source, "notes": (c.notes or "")[:500]},
              "history": [{"at": now, "by": user.email, "action": "approved"}]}
        items.append(TakeoffItem(id=uid(), sheet_id=s.id, classification_id=c.id, kind="area", points=r.points,
                                 quantity=compute_quantity("area", r.points, s.pixels_per_foot), created_by=user.id,
                                 evidence=ev))
    db.add_all(items)
    run.status = "applied"
    db.commit()
    return items


@router.post("/sheets/{sheet_id}/detect-doors", response_model=AiRunOut, status_code=201)
def detect_doors_ep(sheet_id: str, body: DetectDoorsIn, db: Session = Depends(get_db),
                    user: User = Depends(require_editor)):
    s = get_sheet(db, sheet_id, user)
    _need_scale(s)
    run = AiRun(project_id=s.project_id, sheet_id=s.id, kind="door_detect", rect=body.rect, model="vector",
                created_by=user.id)
    run_detection(db, run, s, DetectWallsIn(rect=body.rect))
    db.add(run)
    db.commit()
    return run


@router.post("/ai/runs/{run_id}/apply-doors", response_model=list[ItemOut], status_code=201)
def apply_doors(run_id: str, body: ApplyDoorsIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    run, s = _run(db, run_id, "door_detect", user)
    found = (run.result or {}).get("doors", [])
    idx = [d.index for d in body.doors]
    if any(i >= len(found) for i in idx) or len(idx) != len(set(idx)):
        raise HTTPException(400, "Door index out of range or used twice")
    classes = {c.id: c for c in db.query(Classification).filter(Classification.project_id == s.project_id)}
    now = datetime.now(timezone.utc).isoformat()
    items = []
    for p in body.doors:
        c = classes.get(p.classification_id)
        if not c or c.kind != "count":
            raise HTTPException(400, "Every door needs a count condition from this project")
        d = found[p.index]
        ev = {"source": "vector", "detect_run_id": run.id, "approved_by": user.email, "approved_at": now,
              "geometry": {"drawn_as": f"{d['kind']} door swing arc" + (" with leaf line" if d["leaf_line"] else ""),
                           "width_in": d["width_in"], "points": [d["at"]], "moved": False},
              "wall_type": {"id": c.id, "tag": c.tag, "name": c.name, "from": c.source, "notes": (c.notes or "")[:500]},
              "history": [{"at": now, "by": user.email, "action": "approved"}]}
        items.append(TakeoffItem(id=uid(), sheet_id=s.id, classification_id=c.id, kind="count", points=[d["at"]],
                                 quantity=1.0, created_by=user.id, evidence=ev))
    db.add_all(items)
    run.status = "applied"
    db.commit()
    return items
