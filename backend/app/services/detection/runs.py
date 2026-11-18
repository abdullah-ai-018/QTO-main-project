"""Walls, rooms and doors detection for one sheet, filled into an AiRun.

The same code runs two ways: right away inside a request (the Walls / Rooms / Doors buttons on a sheet),
or in the Celery worker for "Find on many sheets" (detect_job), so a big set runs with the browser closed.
"""

import re

import cv2
import fitz
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.models import AiRun, Classification, PlanFile, Sheet
from app.schemas import DetectWallsIn
from app.services.detection.doors import detect_doors
from app.services.detection.raster_walls import detect_raster
from app.services.detection.rooms import detect_rooms
from app.services.detection.wall_detect import detect, page_words, tag_result_walls
from app.services.documents.ocr import as_points, sheet_ocr

KINDS = {"walls": "wall_detect", "rooms": "room_detect", "doors": "door_detect"}
TAG_LIKE = re.compile(r"^[A-Z]{1,2}-?\d{1,2}[a-z]?$")


def find_walls(db: Session, s: Sheet, body: DetectWallsIn, tag_map: dict[str, str] | None = None) -> dict:
    """Vector lines if the page has them, else the scanned image (or what body.mode forces)."""
    f = db.get(PlanFile, s.file_id)
    opts = dict(min_thk_in=body.min_thickness_in, max_thk_in=body.max_thickness_in, min_len_ft=body.min_length_ft)
    result = None
    if body.mode != "raster":
        with fitz.open(f.path) as doc:
            result = detect(doc[s.page_index], s.dpi, s.pixels_per_foot, body.rect, tag_map, **opts)
    if body.mode == "raster" or (body.mode == "auto" and result["stats"]["lines"] == 0):
        gray = cv2.imread(s.image_path, cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raise RuntimeError("sheet image is missing")
        result = detect_raster(gray, s.pixels_per_foot, body.rect, **opts)
        # Scans have no text layer; OCR words (read at upload) give the wall tags.
        words = as_points(sheet_ocr(s.image_path, run=False))
        result["stats"]["ocr_words"] = len(words)
        if tag_map and words:
            result["stats"]["tagged"] = tag_result_walls(result["walls"], words, tag_map, s.pixels_per_foot)
    return result


def _walls(db: Session, run: AiRun, s: Sheet, body: DetectWallsIn) -> None:
    tag_map = {c.tag.strip().lower(): c.id
               for c in db.query(Classification).filter(Classification.project_id == s.project_id,
                                                        Classification.kind == "linear")
               if c.tag and c.tag.strip()}
    result = find_walls(db, s, body, tag_map)
    run.model, run.result = result["stats"].get("source", "vector"), result
    if not result["walls"]:
        result["notes"] = "No wall-like shapes found in this area."
    elif result["stats"].get("source") == "raster":
        tags = "Wall tags read by OCR." if result["stats"].get("ocr_words") else "No OCR text yet, so no wall tags."
        result["notes"] = ("Scanned sheet: walls were read from the image (straightened first if the scan was "
                           f"tilted). Diagonal and curved walls are not found. {tags} Run the AI check, then review.")


def _rooms(db: Session, run: AiRun, s: Sheet, body: DetectWallsIn) -> None:
    walls = find_walls(db, s, body)
    source = walls["stats"].get("source", "vector")
    tags = {c.tag.strip().lower() for c in db.query(Classification).filter(Classification.project_id == s.project_id)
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


def _doors(db: Session, run: AiRun, s: Sheet, body: DetectWallsIn) -> None:
    with fitz.open(db.get(PlanFile, s.file_id).path) as doc:
        page = doc[s.page_index]
        result = detect_doors(page, s.dpi, s.pixels_per_foot, body.rect)
        vector = bool(page.get_drawings())
    if not result["doors"]:
        result["notes"] = ("No door swings found." if vector else
                           "Scanned sheet: doors can only be counted on vector PDFs. Use the Count tool.")
    # Suggest an existing door condition per width (opening width within 2").
    doors_cls = [c for c in db.query(Classification).filter(Classification.project_id == s.project_id,
                                                            Classification.kind == "count")
                 if c.opening_width_ft]
    for d in result["doors"]:
        best = min(doors_cls, key=lambda c: abs(c.opening_width_ft * 12 - d["width_in"]), default=None)
        d["classification_id"] = best.id if best and abs(best.opening_width_ft * 12 - d["width_in"]) <= 2 else None
    run.model, run.result = "vector", result


RUNNERS = {"wall_detect": (_walls, "Detection failed"), "room_detect": (_rooms, "Room detection failed"),
           "door_detect": (_doors, "Door detection failed")}


def run_detection(db: Session, run: AiRun, s: Sheet, body: DetectWallsIn | None = None) -> AiRun:
    """Fill run.result (status done) or run.error (status failed); the caller commits."""
    fn, what = RUNNERS[run.kind]
    try:
        fn(db, run, s, body or DetectWallsIn(rect=run.rect))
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
