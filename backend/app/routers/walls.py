"""Automatic walls: geometry finds them (vector lines, or the image for scans), AI checks what they are,
the estimator approves. Every approved wall keeps its proof in TakeoffItem.evidence."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import require_editor
from app.core.db import get_db
from app.core.deps import get_sheet
from app.models import AiRun, Classification, TakeoffItem, User, WallLabel, uid
from app.schemas import AiRunOut, ApplyWallsIn, DetectWallsIn, ItemOut
from app.services.takeoff.geometry import compute_quantity, validate_points
from app.services.ai.wall_ai import providers
from app.services.detection.runs import run_detection
from app.routers.ai import enqueue

router = APIRouter(tags=["walls"])


@router.post("/sheets/{sheet_id}/detect-walls", response_model=AiRunOut, status_code=201)
def detect_walls(sheet_id: str, body: DetectWallsIn, db: Session = Depends(get_db),
                 user: User = Depends(require_editor)):
    s = get_sheet(db, sheet_id, user)
    if not s.pixels_per_foot:
        raise HTTPException(400, "Set this sheet's scale first. Wall thickness is checked in real inches.")
    if body.min_thickness_in >= body.max_thickness_in:
        raise HTTPException(400, "Min thickness must be less than max thickness")

    run = AiRun(project_id=s.project_id, sheet_id=s.id, kind="wall_detect", rect=body.rect,
                model="vector", created_by=user.id)
    run_detection(db, run, s, body)
    db.add(run)
    db.commit()
    return run


@router.post("/ai/runs/{run_id}/wall-check", response_model=AiRunOut, status_code=201)
def check_walls(run_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Ask the vision models what each detected wall is. Runs in the worker; poll /ai/runs/{id}."""
    parent = db.get(AiRun, run_id)
    if not parent or parent.kind != "wall_detect":
        raise HTTPException(404, "Detection run not found")
    s = get_sheet(db, parent.sheet_id, user)
    if parent.status not in ("done", "applied") or not (parent.result or {}).get("walls"):
        raise HTTPException(400, "This detection has no walls to check")
    if not providers():
        raise HTTPException(503, "AI is not set up. Add ANTHROPIC_API_KEY (and optionally GEMINI_API_KEY) to .env.")
    run = AiRun(project_id=s.project_id, sheet_id=s.id, kind="wall_check", parent_id=parent.id,
                rect=parent.rect, created_by=user.id)
    enqueue(db, [run], user)
    return run


@router.post("/ai/runs/{run_id}/apply-walls", response_model=list[ItemOut], status_code=201)
def apply_walls(run_id: str, body: ApplyWallsIn, db: Session = Depends(get_db),
                user: User = Depends(require_editor)):
    run = db.get(AiRun, run_id)
    if not run or run.kind != "wall_detect":
        raise HTTPException(404, "Detection run not found")
    s = get_sheet(db, run.sheet_id, user)
    if run.status not in ("done", "applied"):
        raise HTTPException(400, "This detection has nothing to apply")

    if not body.walls and not body.skipped:
        raise HTTPException(400, "Nothing to apply")
    detected = (run.result or {}).get("walls", [])
    rejected = (run.result or {}).get("rejected", [])
    n = len(detected)
    used = [w.index for w in body.walls if w.index is not None] + body.skipped
    if any(i >= n for i in used) or len(used) != len(set(used)):
        raise HTTPException(400, "Wall index out of range or used twice")
    back = [w.rejected_index for w in body.walls if w.rejected_index is not None]
    if any(i >= len(rejected) for i in back) or len(back) != len(set(back)) or \
            any(w.index is not None and w.rejected_index is not None for w in body.walls):
        raise HTTPException(400, "Removed-wall index out of range, used twice, or sent with a wall index")

    ai_by_index, check = {}, None
    if body.check_run_id:
        check = db.get(AiRun, body.check_run_id)
        if not check or check.kind != "wall_check" or check.parent_id != run.id or check.status != "done":
            raise HTTPException(400, "That AI check does not belong to this detection")
        ai_by_index = {d["index"]: d for d in (check.result or {}).get("walls", [])}

    classes = {c.id: c for c in db.query(Classification).filter(Classification.project_id == s.project_id)}
    now = datetime.now(timezone.utc).isoformat()
    items, labels = [], []
    for w in body.walls:
        c = classes.get(w.classification_id)
        if not c or c.kind != "linear":
            raise HTTPException(400, "Every wall needs a wall type (linear condition) from this project")
        err = validate_points("linear", w.points)
        if err:
            raise HTTPException(400, err)
        d = detected[w.index] if w.index is not None else \
            rejected[w.rejected_index] if w.rejected_index is not None else None
        ai = ai_by_index.get(w.index) if w.index is not None else None
        it = TakeoffItem(id=uid(), sheet_id=s.id, classification_id=c.id, kind="linear", points=w.points,
                         quantity=compute_quantity("linear", w.points, s.pixels_per_foot), created_by=user.id,
                         evidence=_evidence(run, check, d, ai, c, w.points, w.note, user, now))
        items.append(it)
        if w.index is not None:
            labels.append(_label(run, s, w.index, detected[w.index], "wall", c.id, it.id, user))
        elif w.rejected_index is not None:  # the cleanup was wrong: a detector false negative
            labels.append(_label(run, s, n + w.rejected_index, d, "wall", c.id, it.id, user))
    for i in body.skipped:
        labels.append(_label(run, s, i, detected[i], "not_wall", None, None, user))

    # Applying the same run again replaces its earlier labels instead of doubling them.
    db.query(WallLabel).filter(WallLabel.run_id == run.id).delete()
    db.add_all(items + labels)
    run.status = "applied"
    if check:
        check.status = "applied"
    db.commit()
    return items


def _evidence(run: AiRun, check: AiRun | None, d: dict | None, ai: dict | None, c: Classification,
              points, note: str, user: User, now: str) -> dict:
    """Everything that explains this wall, frozen at approval time."""
    ev: dict = {"source": (d or {}).get("source", "vector") if d else "manual", "detect_run_id": run.id,
                "approved_by": user.email, "approved_at": now}
    if d:
        if d.get("reason"):
            ev["restored"] = {"removed_by": d["reason"]}  # cleanup dropped it; the reviewer added it back
        ev["geometry"] = {"drawn_as": d.get("drawn_as"), "thickness_in": d.get("thickness_in"),
                          "length_ft": d.get("length_ft"), "points": d.get("points"),
                          "moved": d.get("points") != points}
        if d.get("tag"):
            ev["tag"] = {"text": d["tag"], "at": d.get("tag_at"),
                         "matched_type": d.get("classification_id") == c.id}
    ev["wall_type"] = {"id": c.id, "tag": c.tag, "name": c.name, "from": c.source, "notes": (c.notes or "")[:500]}
    if ai and check:
        ev["ai"] = {"check_run_id": check.id, "verdict": ai.get("verdict"), "why": ai.get("why"),
                    "votes": ai.get("votes", []), "overridden": ai.get("verdict") in ("not_wall", "not_drywall")
                    or (ai.get("classification_id") not in (None, c.id))}
        if ai.get("trace"):
            ev["ai"]["trace"] = ai["trace"]  # which tag's wall this segment was traced into, and its full run
    if c.drywall_proof:
        ev["wall_type"]["drywall"] = {"is_drywall": c.is_drywall, **c.drywall_proof}
    if note:
        ev["note"] = note
    ev["history"] = [{"at": now, "by": user.email, "action": "approved"}]
    return ev


def _label(run: AiRun, s, i: int, d: dict, label: str, cid: str | None, item_id: str | None,
           user: User) -> WallLabel:
    return WallLabel(project_id=s.project_id, sheet_id=s.id, run_id=run.id, wall_index=i, label=label,
                     points=d["points"], thickness_in=d.get("thickness_in") or 0, length_ft=d.get("length_ft") or 0,
                     tag=d.get("tag") or "", classification_id=cid, item_id=item_id, created_by=user.id)
