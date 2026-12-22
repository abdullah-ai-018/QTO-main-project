from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.db import get_db
from app.core.deps import get_classification, get_item, get_project, get_sheet
from app.models import Sheet, TakeoffItem, User
from app.schemas import DuplicateIn, ItemIn, ItemOut, ItemPatch
from app.services.ai import wall_workflow
from app.services.takeoff import materials
from app.services.takeoff.geometry import compute_quantity, validate_holes, validate_points

router = APIRouter(tags=["takeoff"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check(kind: str, points: list[list[float]]):
    err = validate_points(kind, points)
    if err:
        raise HTTPException(400, err)


def _log(it: TakeoffItem, user: User, action: str) -> None:
    """Keep the proof honest: record who changed what after approval."""
    ev = dict(it.evidence or {"source": "unknown"})
    ev["history"] = list(ev.get("history", [])) + [{"at": _now(), "by": user.email, "action": action}]
    it.evidence = ev


@router.get("/projects/{project_id}/material-options")
def project_material_options(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The boards, stud sizes and layer counts this project's wall-type catalog prints, then the standard boards.
    The material popup offers these first and labels anything else "other"."""
    get_project(db, project_id, user, expected_trade="drywall")
    rows = wall_workflow._sheet_rows(db, project_id=project_id).all()
    texts = [entry.get("description") for entry in wall_workflow._type_rows(rows) if not entry.get("requires_review")]
    return materials.material_options(texts)


@router.get("/sheets/{sheet_id}/items", response_model=list[ItemOut])
def list_items(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_sheet(db, sheet_id, user)
    return (db.query(TakeoffItem).filter(TakeoffItem.sheet_id == sheet_id, TakeoffItem.deleted_at.is_(None))
            .order_by(TakeoffItem.created_at).all())


@router.post("/sheets/{sheet_id}/items", response_model=ItemOut, status_code=201)
def create_item(sheet_id: str, body: ItemIn, db: Session = Depends(get_db),
                user: User = Depends(require_editor)):
    s = get_sheet(db, sheet_id, user)
    c = get_classification(db, body.classification_id, user)
    if c.project_id != s.project_id:
        raise HTTPException(400, "Classification belongs to another project")
    _check(c.kind, body.points)
    now = _now()
    it = TakeoffItem(sheet_id=s.id, classification_id=c.id, kind=c.kind, points=body.points,
                     quantity=compute_quantity(c.kind, body.points, s.pixels_per_foot), created_by=user.id,
                     evidence={"source": "manual", "approved_by": user.email, "approved_at": now,
                               "history": [{"at": now, "by": user.email, "action": "drawn by hand"}]})
    db.add(it)
    db.commit()
    return it


@router.patch("/items/{item_id}", response_model=ItemOut)
def update_item(item_id: str, body: ItemPatch, db: Session = Depends(get_db),
                user: User = Depends(require_editor)):
    it = get_item(db, item_id, user)
    if it.deleted_at:
        raise HTTPException(400, "This item was deleted. Undo the delete first.")
    s = db.get(Sheet, it.sheet_id)
    changes = []
    if body.classification_id is not None and body.classification_id != it.classification_id:
        c = get_classification(db, body.classification_id, user)
        if c.project_id != s.project_id or c.kind != it.kind:
            raise HTTPException(400, "Pick a condition of the same type in this project")
        it.classification_id = c.id
        changes.append(f"type changed to {c.tag or c.name}")
    old = it.quantity
    points = body.points if body.points is not None else it.points
    holes = body.holes if body.holes is not None else (it.holes or [])
    if body.points is not None and body.points != it.points:
        _check(it.kind, body.points)
        changes.append("reshaped")
    if body.holes is not None and body.holes != (it.holes or []):
        if it.kind != "area":
            raise HTTPException(400, "Only areas can have cutouts")
        changes.append(f"cutouts: {len(it.holes or [])} -> {len(body.holes)}")
    if holes and (body.points is not None or body.holes is not None):
        err = validate_holes(points, holes)
        if err:
            raise HTTPException(400, err)
    it.points, it.holes = points, (holes or None)
    it.quantity = compute_quantity(it.kind, points, s.pixels_per_foot, holes)
    if changes:
        if it.quantity != old and it.kind != "count":
            changes.append(f"{old or 0:.1f} -> {it.quantity or 0:.1f}")
        _log(it, user, "; ".join(changes))
        evidence = dict(it.evidence or {})
        if evidence.get("quantity_review", {}).get("verified"):
            now = _now()
            evidence["quantity_review"] = {"verified": False, "by": user.email, "at": now}
            evidence["history"] = list(evidence.get("history", [])) + [
                {"at": now, "by": user.email, "action": "quantity verification cleared after measurement edit"}
            ]
            it.evidence = evidence
    if body.quantity_verified is not None:
        evidence = dict(it.evidence or {"source": "unknown"})
        now = _now()
        evidence["quantity_review"] = {"verified": body.quantity_verified, "by": user.email, "at": now}
        evidence["history"] = list(evidence.get("history", [])) + [
            {"at": now, "by": user.email, "action": "quantity verified" if body.quantity_verified else "quantity verification cleared"}
        ]
        it.evidence = evidence
    db.commit()
    return it


@router.delete("/items/{item_id}", status_code=204)
def delete_item(item_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    it = get_item(db, item_id, user)
    if not it.deleted_at:
        it.deleted_at = datetime.now(timezone.utc)
        _log(it, user, "deleted")
        db.commit()
    return Response(status_code=204)


@router.post("/items/{item_id}/restore", response_model=ItemOut)
def restore_item(item_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Undo a delete. The item comes back with the same id, proof and history."""
    it = get_item(db, item_id, user)
    if it.deleted_at:
        it.deleted_at = None
        s = db.get(Sheet, it.sheet_id)
        it.quantity = compute_quantity(it.kind, it.points, s.pixels_per_foot, it.holes)  # scale may have changed
        _log(it, user, "restored")
        db.commit()
    return it


@router.post("/items/{item_id}/duplicate", response_model=ItemOut, status_code=201)
def duplicate_item(item_id: str, body: DuplicateIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Copy and paste: the same condition, shape and materials, as a new item. A double-traced wall is pasted as one
    ordinary wall (its faces are made again with Double trace)."""
    src = get_item(db, item_id, user)
    if src.deleted_at:
        raise HTTPException(404, "Item not found")
    sheet = get_sheet(db, body.sheet_id or src.sheet_id, user)
    source_sheet = db.get(Sheet, src.sheet_id)
    if sheet.project_id != source_sheet.project_id:
        raise HTTPException(400, "Paste on a sheet of the same project")
    move = lambda pts: [[p[0] + body.dx, p[1] + body.dy] for p in pts]  # noqa: E731
    points, holes = move(src.points), [move(h) for h in (src.holes or [])]
    _check(src.kind, points)
    paired = ("face", "twin_of", "before_double", "kept_faces")  # what ties a trace to its other face
    evidence = {k: v for k, v in (src.evidence or {}).items() if k not in (*paired, "history")}
    if (src.evidence or {}).get("face"):
        evidence.pop("build", None)  # a face-only build would leave the pasted wall with one side
    now = _now()
    evidence.update({"approved_by": user.email, "approved_at": now,
                     "history": [{"at": now, "by": user.email, "action": "pasted from another item"}]})
    copy = TakeoffItem(sheet_id=sheet.id, classification_id=src.classification_id, kind=src.kind, points=points,
                       holes=holes, quantity=compute_quantity(src.kind, points, sheet.pixels_per_foot, holes),
                       created_by=user.id, evidence=evidence)
    db.add(copy)
    db.commit()
    return copy
