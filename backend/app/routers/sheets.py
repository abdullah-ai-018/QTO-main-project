import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import cv2
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_project, get_sheet
from app.models import PlanFile, Sheet, TakeoffItem, User
from app.schemas import SheetOut, SheetPatch
from app.services.documents import clean_view
from app.services.documents.compare import affected_items, compare
from app.services.documents.pdf_processing import require_processed
from app.services.documents.scale_verification import recalculate_quantities
from app.services.documents.search import search_sheets
from app.services.facts import store as facts
from app.trades import registry as trade_registry

router = APIRouter(tags=["sheets"])
IMAGE_HEADERS = {"Cache-Control": "private, max-age=86400"}


@router.get("/projects/{project_id}/sheets", response_model=list[SheetOut])
def list_sheets(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_project(db, project_id, user)
    return db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).order_by(Sheet.sort_order).all()


@router.get("/projects/{project_id}/search")
def search_text(project_id: str, q: str = Query(max_length=100), db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    """Text on the project's sheets matching q: [{sheet_id, number, title, text, box}], box in sheet pixels."""
    get_project(db, project_id, user)
    if len(q.strip()) < 2:
        raise HTTPException(400, "Type at least 2 characters")
    sheets = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).order_by(Sheet.sort_order).all()
    paths = {f.id: f.path for f in db.query(PlanFile).filter(PlanFile.project_id == project_id)}
    return search_sheets(sheets, paths, q)


@router.get("/sheets/{sheet_id}", response_model=SheetOut)
def read_sheet(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    sheet = get_sheet(db, sheet_id, user)
    require_processed(db, sheet)  # 409 until the PDF's processing is done
    return sheet


@router.patch("/sheets/{sheet_id}", response_model=SheetOut)
def update_sheet(sheet_id: str, body: SheetPatch, db: Session = Depends(get_db),
                 user: User = Depends(require_editor)):
    get_sheet(db, sheet_id, user)
    s = db.query(Sheet).filter_by(id=sheet_id).populate_existing().with_for_update().one()
    old_ppf = s.pixels_per_foot
    data = body.model_dump(exclude_unset=True)
    verified = data.pop("scale_verified", None)
    explicitly_unverified = verified is False
    scale_changed = "pixels_per_foot" in data and data["pixels_per_foot"] != s.pixels_per_foot
    new_scale = data.get("pixels_per_foot", s.pixels_per_foot)
    new_source = data.get("scale_source", s.scale_source)
    if verified is True and (not new_scale or new_source in (None, "none")):
        raise HTTPException(400, "Set a page scale before verifying it.")
    if verified is None and "pixels_per_foot" in data and new_scale and data.get("scale_source") in ("preset", "calibrated"):
        verified = True
    if verified is None and (scale_changed or new_source != s.scale_source):
        verified = False
    if verified is not None:
        s.scale_verified = verified
        s.scale_verified_by = user.id if verified else None
        s.scale_verified_at = datetime.now(timezone.utc) if verified else None
    if "scale_source" in data and data["scale_source"] is None:
        data["scale_source"] = "none"
    for k, v in data.items():
        setattr(s, k, v)
    if verified:
        method = s.scale_source if s.scale_source in ("preset", "calibrated") else "manual"
        s.scale_verification = {"method": method, "label": s.scale_text, "pixels_per_foot": s.pixels_per_foot,
                                "page_number": s.page_index + 1}
    elif explicitly_unverified:
        s.scale_verification = {"method": "held", "reason": "Scale verification was cleared by an estimator."}
    elif verified is False:
        s.scale_verification = None
    if scale_changed:
        recalculate_quantities(db, s)
        trade_registry.run_scale_changed_hooks(db, s, old_ppf, user)
    _record_facts(db, s, data, verified, user)
    db.commit()
    return s


def _record_facts(db: Session, s: Sheet, data: dict, verified, user: User) -> None:
    """What the estimator just set on this sheet becomes a project fact (floor height, confirmed scale)."""
    if "wall_height_ft" in data:
        if s.wall_height_ft:
            facts.record(db, s.project_id, "sheet", facts.sheet_key(s), "height.floor",
                         {"height_ft": s.wall_height_ft, "note": s.wall_height_note}, by=user.email)
        else:
            facts.clear(db, s.project_id, "sheet", facts.sheet_key(s), "height.floor", by=user.email)
    if verified is True:
        facts.record(db, s.project_id, "sheet", facts.sheet_key(s), "scale.sheet",
                     {"label": s.scale_text, "pixels_per_foot": s.pixels_per_foot, "source": s.scale_source},
                     by=user.email)
    elif verified is False:
        facts.clear(db, s.project_id, "sheet", facts.sheet_key(s), "scale.sheet", by=user.email)


try:
    import fcntl  # Linux: a lock file shared by every API process
except ImportError:  # pragma: no cover - not Linux
    fcntl = None

_clean_slot = threading.Lock()  # one clean picture at a time in this process


@contextmanager
def _one_clean_at_a_time():
    """Making a clean picture takes about a gigabyte of memory, so only one is made at a time in all API processes
    together (a lock file on the shared storage disk). Whoever waits finds the picture ready when its turn comes."""
    with _clean_slot:
        if fcntl is None:
            yield
            return
        path = os.path.join(settings.storage_dir, ".clean.lock")
        os.makedirs(settings.storage_dir, exist_ok=True)
        with open(path, "w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _clean_files(s: Sheet) -> tuple[str, str]:
    """The cleaned picture of a sheet and its plan box, made once and kept next to the sheet image (images never change).
    The file name carries clean_view.CLEAN_VERSION, so a changed algorithm never serves an older picture."""
    base = os.path.splitext(s.image_path)[0] + f"_clean{clean_view.CLEAN_VERSION}"
    picture, box_file = base + ".png", base + ".json"
    if os.path.exists(picture) and os.path.exists(box_file):
        return picture, box_file
    with _one_clean_at_a_time():
        if not (os.path.exists(picture) and os.path.exists(box_file)):  # another process may have made it meanwhile
            img = cv2.imread(s.image_path)
            if img is None:
                raise HTTPException(409, "The sheet image is missing")
            out, box = clean_view.clean(img)
            token = uuid.uuid4().hex[:8]
            cv2.imwrite(f"{base}.{token}.tmp.png", out, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            os.replace(f"{base}.{token}.tmp.png", picture)
            with open(f"{base}.{token}.tmp.json", "w") as fh:
                json.dump({"box": [int(v) for v in box], "width": int(img.shape[1]), "height": int(img.shape[0])}, fh)
            os.replace(f"{base}.{token}.tmp.json", box_file)
    return picture, box_file


@router.get("/sheets/{sheet_id}/image")
def sheet_image(sheet_id: str, clean: bool = False, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The sheet picture; clean=true gives the plan alone on white (no title block, side notes or paper tint)."""
    s = get_sheet(db, sheet_id, user)
    require_processed(db, s)  # 409 until the PDF's processing is done
    if clean:
        return FileResponse(_clean_files(s)[0], media_type="image/png", headers={"Cache-Control": "no-cache"})
    return FileResponse(s.image_path, media_type="image/png", headers=IMAGE_HEADERS)


@router.get("/sheets/{sheet_id}/clean-box")
def sheet_clean_box(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Where the plan sits on the sheet, in sheet pixels: {box: [x0, y0, x1, y1], width, height}."""
    s = get_sheet(db, sheet_id, user)
    require_processed(db, s)
    with open(_clean_files(s)[1]) as fh:
        return json.load(fh)


@router.get("/sheets/{sheet_id}/thumbnail")
def sheet_thumbnail(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    s = get_sheet(db, sheet_id, user)
    return FileResponse(s.thumb_path, media_type="image/png", headers=IMAGE_HEADERS)


def _comparison(db: Session, old_id: str, new_id: str, user: User) -> tuple[Sheet, dict, str]:
    """Old vs new version of a drawing, cached next to the old sheet's image (sheet images never change)."""
    old, new = get_sheet(db, old_id, user), get_sheet(db, new_id, user)
    if old.project_id != new.project_id or old.id == new.id:
        raise HTTPException(400, "Pick two different sheets from the same project")
    base = os.path.splitext(old.image_path)[0] + f"_vs_{new.id}"
    if not os.path.exists(base + ".json"):
        a, b = cv2.imread(old.image_path, cv2.IMREAD_GRAYSCALE), cv2.imread(new.image_path, cv2.IMREAD_GRAYSCALE)
        if a is None or b is None:
            raise HTTPException(409, "A sheet image is missing")
        ppf = old.pixels_per_foot or old.dpi / 8  # merge changes within about a foot
        try:
            res = compare(a, b, merge_px=max(8, int(ppf)))
        except ValueError as e:
            raise HTTPException(422, str(e))
        with open(base + ".png", "wb") as fh:
            fh.write(res.pop("png"))
        with open(base + ".json.tmp", "w") as fh:
            json.dump(res, fh)
        os.replace(base + ".json.tmp", base + ".json")
    with open(base + ".json") as fh:
        return old, json.load(fh), base + ".png"


@router.get("/sheets/{old_id}/compare/{new_id}")
def compare_sheets(old_id: str, new_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """What changed from the old sheet to the new one, in old-sheet pixels, and which takeoff on the old
    sheet sits in a changed area."""
    old, res, _ = _comparison(db, old_id, new_id, user)
    items = db.query(TakeoffItem).filter(TakeoffItem.sheet_id == old.id, TakeoffItem.deleted_at.is_(None)).all()
    hit = set(affected_items(items, res["regions"], (old.pixels_per_foot or old.dpi / 8) * 0.5))
    res["affected"] = [{"id": i.id, "classification_id": i.classification_id, "kind": i.kind,
                        "quantity": i.quantity, "at": i.points[0]} for i in items if i.id in hit]
    return res


@router.get("/sheets/{old_id}/compare/{new_id}/image")
def compare_image(old_id: str, new_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _, _, png = _comparison(db, old_id, new_id, user)
    return FileResponse(png, media_type="image/png", headers=IMAGE_HEADERS)
