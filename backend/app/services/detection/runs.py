"""Independent geometry-based room detection for the room API."""

import re

import cv2
import fitz
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.models import AiRun, Classification, PlanFile, Sheet
from app.schemas import DetectRoomsIn
from app.services.detection.raster_walls import detect_raster
from app.services.detection.rooms import detect_rooms
from app.services.detection.wall_detect import detect, page_words
from app.services.documents.ocr import as_points, sheet_ocr

TAG_LIKE = re.compile(r"^[A-Z]{1,2}-?\d{1,2}[a-z]?$")


def find_walls(db: Session, s: Sheet, body: DetectRoomsIn) -> dict:
    """Read partition boundaries for room outlines."""
    f = db.get(PlanFile, s.file_id)
    opts = dict(min_thk_in=body.min_thickness_in, max_thk_in=body.max_thickness_in, min_len_ft=body.min_length_ft)
    result = None
    if body.mode != "raster":
        with fitz.open(f.path) as doc:
            result = detect(doc[s.page_index], s.dpi, s.pixels_per_foot, body.rect, **opts)
    if body.mode == "raster" or (body.mode == "auto" and result["stats"]["lines"] == 0):
        gray = cv2.imread(s.image_path, cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raise RuntimeError("sheet image is missing")
        result = detect_raster(gray, s.pixels_per_foot, body.rect, **opts)
    return result


def _rooms(db: Session, run: AiRun, s: Sheet, body: DetectRoomsIn) -> None:
    walls = find_walls(db, s, body)
    source = walls["stats"].get("source", "vector")
    tags = {c.tag.strip().lower() for c in db.query(Classification).filter(Classification.project_id == s.project_id,
                                                         Classification.trade == "drywall")
            if c.tag}
    if source == "vector":
        with fitz.open(db.get(PlanFile, s.file_id).path) as doc:
            words = page_words(doc[s.page_index], s.dpi / 72)
    else:
        words = as_points(sheet_ocr(s.image_path, run=False))  # scanned: OCR read at upload
    # Wall tags (A1, B12...) sit inside rooms but are not part of the room name.
    words = [w for w in words if w[2].strip("()<>[]").lower() not in tags and not TAG_LIKE.match(w[2].strip("()<>[]"))]
    result = detect_rooms(walls["walls"], (s.width, s.height), s.pixels_per_foot, body.rect, words)
    for r in result["rooms"]:
        r["source"] = source
    result["stats"]["source"] = source
    if not result["rooms"]:
        result["notes"] = ("No closed rooms found. Rooms need walls on every side; box one floor plan "
                           "and check that its walls are detected.")
    run.model, run.result = source, result


RUNNERS = {"room_detect": (_rooms, "Room detection failed")}


def run_detection(db: Session, run: AiRun, s: Sheet, body: DetectRoomsIn | None = None) -> AiRun:
    """Fill run.result (status done) or run.error (status failed); the caller commits."""
    fn, what = RUNNERS[run.kind]
    try:
        fn(db, run, s, body or DetectRoomsIn(rect=run.rect))
        run.status, run.error = "done", None
    except Exception as e:  # noqa: BLE001 - show the failure on the run instead of losing it
        run.status, run.error = "failed", f"{what}: {e}"[:1000]
    return run


def detect_job(run_id: str) -> None:
    """Celery entry point: one queued detection run."""
    db = SessionLocal()
    try:
        run = db.get(AiRun, run_id)
        if not run or run.kind not in RUNNERS or run.status != "queued":
            return  # already done, discarded, or picked up twice
        run.status = "running"
        db.commit()
        run_detection(db, run, db.get(Sheet, run.sheet_id))
        db.commit()
    finally:
        db.close()
