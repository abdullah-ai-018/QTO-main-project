"""A PDF the system has seen before is not read again, and a revised PDF keeps the work done on the earlier one.

- The same PDF uploaded again (same SHA-256 content) in the same project, even after it was deleted or replaced: its
  earlier copy comes back as it was (sheets, analysis, tag marks, scales, heights, traced walls), and the estimator
  carries on where the work stopped. Nothing is rendered, analysed or paid for again.
- A revised PDF (different content) that replaces an earlier one: once it is ready, each of its sheets takes over
  from the earlier sheet with the same sheet number the floor height, the scale (if the sheet is the same size) and
  the traced walls. Carried walls say so, so the estimator can check them against the revision.
"""

from datetime import datetime, timezone

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import PlanFile, Sheet, TakeoffItem
from app.services.takeoff.geometry import compute_quantity


def earlier_copy(db: Session, project_id: str, sha256: str) -> PlanFile | None:
    """The earlier upload of exactly this PDF in this project that was read completely: the one in use first, else the
    most recent archived one (deleted or replaced)."""
    copies = (db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.sha256 == sha256,
                                        PlanFile.status == "ready")
              .order_by(PlanFile.created_at.desc()).all())
    return next((plan for plan in copies if plan.archived_at is None), copies[0] if copies else None)


def archive(db: Session, plan: PlanFile, when: datetime | None = None) -> None:
    """Hide a PDF and its sheets everywhere; everything stays in the database so it can come back."""
    when = when or datetime.now(timezone.utc)
    plan.archived_at = when
    db.query(Sheet).filter(Sheet.file_id == plan.id).update({Sheet.archived_at: when}, synchronize_session=False)


def restore(db: Session, plan: PlanFile) -> int:
    """Bring an archived PDF back with all its work. A PDF in use with the same file name is the copy it replaced (or
    that replaced it), so that one is archived in its place. Returns how many traced items came back with it."""
    if plan.archived_at is not None:
        for other in (db.query(PlanFile).filter(PlanFile.project_id == plan.project_id, PlanFile.id != plan.id,
                                                PlanFile.archived_at.is_(None), PlanFile.filename == plan.filename)):
            archive(db, other)
        plan.archived_at = None
        db.query(Sheet).filter(Sheet.file_id == plan.id).update({Sheet.archived_at: None}, synchronize_session=False)
    return (db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
            .filter(Sheet.file_id == plan.id, TakeoffItem.deleted_at.is_(None)).count())


def _key(number: str | None) -> str:
    return "".join(str(number or "").split()).upper()


def carry_over(db: Session, old_plans: list[PlanFile], new: PlanFile) -> dict:
    """Give each sheet of the revised PDF the work done on the earlier sheet with the same sheet number."""
    olds = {}
    for plan in old_plans:
        for sheet in db.query(Sheet).filter(Sheet.file_id == plan.id):
            if _key(sheet.number):
                olds.setdefault(_key(sheet.number), sheet)
    carried = {"sheets": 0, "walls": 0}
    for sheet in db.query(Sheet).filter(Sheet.file_id == new.id):
        old = olds.get(_key(sheet.number))
        if old is None:
            continue
        same_size = (old.width, old.height) == (sheet.width, sheet.height)
        if old.wall_height_ft and not sheet.wall_height_ft:
            sheet.wall_height_ft = old.wall_height_ft
            sheet.wall_height_note = old.wall_height_note or f"Carried from the earlier revision of {sheet.number}"
        if same_size and old.scale_verified and old.pixels_per_foot and not sheet.scale_verified:
            sheet.pixels_per_foot, sheet.scale_text = old.pixels_per_foot, old.scale_text
            sheet.scale_source, sheet.scale_verified = old.scale_source, True
            sheet.scale_verified_by, sheet.scale_verified_at = old.scale_verified_by, old.scale_verified_at
            sheet.scale_verification = {**(old.scale_verification or {}), "carried_from": old.id}
        if not same_size:
            continue  # a different sheet size means the drawing moved: traced walls would land in the wrong place
        items = (db.query(TakeoffItem).filter(TakeoffItem.sheet_id == old.id, TakeoffItem.deleted_at.is_(None))
                 .order_by(TakeoffItem.created_at).all())
        if not items or db.query(TakeoffItem.id).filter(TakeoffItem.sheet_id == sheet.id).first():
            continue
        ids: dict[str, str] = {}
        copies = []
        for item in items:
            copy = TakeoffItem(sheet_id=sheet.id, classification_id=item.classification_id, kind=item.kind,
                               points=item.points, holes=item.holes, created_by=item.created_by,
                               quantity=compute_quantity(item.kind, item.points, sheet.pixels_per_foot, item.holes),
                               evidence={**(item.evidence or {}), "carried_from": item.id,
                                         "carried_note": "Carried over from the earlier revision: check it against this one."})
            db.add(copy)
            db.flush()
            ids[item.id] = copy.id
            copies.append(copy)
        for copy in copies:  # a double-traced wall keeps its two faces paired on the new sheet
            twin = (copy.evidence or {}).get("twin_of")
            if twin in ids:
                copy.evidence = {**copy.evidence, "twin_of": ids[twin]}
        carried["sheets"] += 1
        carried["walls"] += len(copies)
    return carried


def replaced_by(db: Session, new: PlanFile) -> list[PlanFile]:
    """The PDFs in use that this one takes the place of: the one picked for "Replace PDF", or an earlier upload with
    the same file name."""
    same = [PlanFile.filename == new.filename, PlanFile.sha256 == new.sha256]
    if new.replaces_id:
        same.append(PlanFile.id == new.replaces_id)
    return (db.query(PlanFile).filter(PlanFile.project_id == new.project_id, PlanFile.id != new.id,
                                      PlanFile.archived_at.is_(None), or_(*same)).all())
