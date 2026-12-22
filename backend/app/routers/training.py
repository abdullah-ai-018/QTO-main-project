from app.services.takeoff.markup_pdf import DEFAULT_THICKNESS_IN  # walls drawn by hand have no measured thickness
"""Phase 4 training data: review decisions saved during wall detection, exported as image + mask pairs."""

import io
import json
import os
import re
import tempfile
import zipfile
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from PIL import Image, ImageDraw
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.core.auth import get_current_user
from app.core.db import get_db
from app.core.deps import get_project
from app.models import Classification, Sheet, TakeoffItem, User, WallLabel
from app.schemas import TrainingStatsOut

router = APIRouter(tags=["training"])


README = """Wall training data (Phase 4)

One folder per sheet:
  image.png    the sheet as rendered in the app
  mask.png     8-bit, 255 = wall, 0 = background. Drawn from the sheet's current linear takeoff items,
               at the detected wall thickness (hand-drawn walls use {default}" thick).
  labels.json  scale, every wall with points (image px), thickness, source and wall type,
               plus "not_walls": detections the user skipped (stairs, fixtures, ...): good hard negatives.

Use only sheets with "walls_complete": true for full masks. On other sheets the mask can be missing walls
that were never taken off, so use them only for crops around labeled walls.
"""


def _labeled_sheets(db: Session, project_id: str) -> list[Sheet]:
    labeled = {sid for (sid,) in db.query(WallLabel.sheet_id).filter(WallLabel.project_id == project_id).distinct()}
    sheets = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).order_by(Sheet.sort_order).all()
    return [s for s in sheets if s.id in labeled or s.walls_complete]


@router.get("/projects/{project_id}/training/stats", response_model=TrainingStatsOut)
def training_stats(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = get_project(db, project_id, user, expected_trade="drywall")
    sheets = _labeled_sheets(db, p.id)
    labels = db.query(WallLabel).filter(WallLabel.project_id == p.id).all()
    labeled_items = {lb.item_id for lb in labels if lb.item_id}
    complete = [s.id for s in sheets if s.walls_complete]
    manual = (db.query(TakeoffItem).filter(TakeoffItem.sheet_id.in_(complete), TakeoffItem.kind == "linear",
                                         TakeoffItem.deleted_at.is_(None)).all()
              if complete else [])
    return TrainingStatsOut(
        sheets_labeled=len(sheets),
        sheets_complete=len(complete),
        walls=sum(lb.label == "wall" for lb in labels),
        not_walls=sum(lb.label == "not_wall" for lb in labels),
        manual_walls=sum(it.id not in labeled_items for it in manual),
    )


def _sheet_files(db: Session, s: Sheet, tags: dict[str, str]) -> tuple[bytes, dict]:
    labels = db.query(WallLabel).filter(WallLabel.sheet_id == s.id).all()
    by_item = {lb.item_id: lb for lb in labels if lb.item_id}
    items = (db.query(TakeoffItem).filter(TakeoffItem.sheet_id == s.id, TakeoffItem.kind == "linear",
                                         TakeoffItem.deleted_at.is_(None))
             .order_by(TakeoffItem.created_at).all())
    ppf = s.pixels_per_foot or 0

    mask = Image.new("L", (s.width, s.height), 0)
    draw = ImageDraw.Draw(mask)
    walls = []
    for it in items:
        lb = by_item.get(it.id)
        thk_in = lb.thickness_in if lb and lb.thickness_in else DEFAULT_THICKNESS_IN
        width = max(1, round(thk_in / 12 * ppf)) if ppf else 3
        pts = [tuple(p) for p in it.points]
        for a, b in zip(pts, pts[1:]):
            draw.line([a, b], fill=255, width=width)
        walls.append({"points": it.points, "thickness_in": thk_in, "length_ft": it.quantity,
                      "source": "detected" if lb else "manual", "wall_type": tags.get(it.classification_id, "")})
    not_walls = [{"points": lb.points, "thickness_in": lb.thickness_in, "length_ft": lb.length_ft}
                 for lb in labels if lb.label == "not_wall"]

    buf = io.BytesIO()
    mask.save(buf, format="PNG", optimize=True)
    png = buf.getvalue()
    meta = {"sheet_id": s.id, "number": s.number, "title": s.title, "width": s.width, "height": s.height,
            "dpi": s.dpi, "pixels_per_foot": s.pixels_per_foot, "walls_complete": s.walls_complete,
            "walls": walls, "not_walls": not_walls}
    return png, meta


@router.get("/projects/{project_id}/training/export.zip")
def export_training(project_id: str, complete_only: bool = False, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    p = get_project(db, project_id, user, expected_trade="drywall")
    sheets = [s for s in _labeled_sheets(db, p.id) if s.walls_complete or not complete_only]
    tags = {c.id: (c.tag or c.name) for c in db.query(Classification).filter(Classification.project_id == p.id)}

    fd, zpath = tempfile.mkstemp(suffix=".zip")
    os.close(fd)
    manifest = []
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", README.format(default=DEFAULT_THICKNESS_IN))
        for s in sheets:
            folder = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{s.number}_{s.id[:8]}")
            png, meta = _sheet_files(db, s, tags)
            z.write(s.image_path, f"{folder}/image.png", compress_type=zipfile.ZIP_STORED)
            z.writestr(f"{folder}/mask.png", png, compress_type=zipfile.ZIP_STORED)
            z.writestr(f"{folder}/labels.json", json.dumps(meta, indent=1))
            manifest.append({"folder": folder, "walls_complete": s.walls_complete,
                             "walls": len(meta["walls"]), "not_walls": len(meta["not_walls"])})
        z.writestr("manifest.json", json.dumps({
            "project_id": p.id, "exported_at": datetime.now(timezone.utc).isoformat(), "sheets": manifest,
        }, indent=1))

    name = re.sub(r"[^A-Za-z0-9._-]+", "_", p.name) or "project"
    return FileResponse(zpath, media_type="application/zip", filename=f"{name}_training.zip",
                        background=BackgroundTask(os.remove, zpath))
