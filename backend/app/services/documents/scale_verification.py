"""Verify the plotted scale of a classified floor plan from its original PDF."""

import re
from datetime import datetime, timezone
from math import isfinite

import fitz
from sqlalchemy.orm import Session

from app.models import Sheet, TakeoffItem
from app.services.documents.pdf_processing import printed_scales
from app.services.documents.search import page_lines
from app.services.takeoff.geometry import compute_quantity

PLAN_LABEL = re.compile(r"\b(?:floor|cellar|basement|ground level|level \d+)\s+plan\b", re.I)
DETAIL_LABEL = re.compile(r"\b(?:detail|elevation|section)\b", re.I)
PLAN_MAX_INCHES_PER_FOOT = 1.0  # 1" = 1'-0" (1:12); anything larger is a detail scale
UNSPECIFIED = re.compile(r"\b(?:not to scale|n\.?\s*t\.?\s*s\.?|scale\s*[:=]?\s*as (?:indicated|shown))\b", re.I)


def is_verified(sheet: Sheet) -> bool:
    scale = sheet.pixels_per_foot
    return bool(sheet.scale_verified and scale and isfinite(scale) and scale > 0)


def describe(sheet: Sheet) -> dict | None:
    if sheet.scale_verification is not None:
        return sheet.scale_verification
    if is_verified(sheet):
        method = sheet.scale_source if sheet.scale_source in ("preset", "calibrated") else "manual"
        return {"method": method, "label": sheet.scale_text}
    return None


def recalculate_quantities(db: Session, sheet: Sheet) -> None:
    for item in db.query(TakeoffItem).filter_by(sheet_id=sheet.id):
        item.quantity = compute_quantity(item.kind, item.points, sheet.pixels_per_foot, item.holes)


def _caption_kind(text: str) -> str | None:
    from app.services.ai.local_page_kind import plan_title

    if plan_title(text):  # "ENLARGED RESTROOM PLAN", "PROPOSED FLOOR PLAN": a plan, whatever its size
        return "plan"
    if DETAIL_LABEL.search(text):
        return "detail"
    return "plan" if PLAN_LABEL.search(text) else None


def _scale_context(line: dict, captions: list[tuple[str, list[float]]]) -> str | None:
    explicit = _caption_kind(line["text"])
    if explicit:
        return explicit
    x0, y0, x1, y1 = line["box"]
    nearby = []
    for kind, (left, top, right, bottom) in captions:
        height = max(y1 - y0, bottom - top, 1)
        gap = y0 - bottom
        overlap = min(x1, right) - max(x0, left)
        # A view title with its large bubble number has a tall box that overlaps the scale printed under it, so
        # "under" means: the scale's middle is below the title's middle.
        under = y0 + y1 > top + bottom and gap >= y0 - y1
        if under and gap <= 1.4 * height and overlap >= 0.5 * min(x1 - x0, right - left):
            nearby.append((abs(gap), kind))
    return min(nearby)[1] if nearby else None


def printed_plan_scale(page: fitz.Page, dpi: float) -> dict:
    # A full-page raster may have been resized. Its PDF physical dimensions alone cannot verify a printed scale.
    if any((fitz.Rect(image["bbox"]) & page.rect).get_area() >= 0.65 * page.rect.get_area()
           for image in page.get_image_info()):
        return {"method": "unresolved", "reason": "This page is a scan. Calibrate it using a known printed distance."}
    if not isfinite(dpi) or dpi <= 0:
        return {"method": "unresolved", "reason": "The rendering scale is unavailable. Calibrate this page manually."}

    lines = page_lines(page, dpi)
    captions = [(kind, line["box"]) for line in lines if (kind := _caption_kind(line["text"]))]
    notes = []
    for line in lines:
        text = line["text"]
        for label, ratio in printed_scales(text):
            notes.append({"label": label, "ratio": ratio, "evidence": text[:400], "box": line["box"],
                          "context": _scale_context(line, captions)})
    # A floor plan is drawn at 1" = 1'-0" or smaller. Larger scales on the sheet belong to details (or are misread
    # text such as 11" = 1'-0"), so they never make the plan's scale ambiguous.
    notes = [note for note in notes if note["ratio"] <= PLAN_MAX_INCHES_PER_FOOT]
    named_plan = [note for note in notes if note["context"] == "plan"]
    conflicting_note = any(
        _scale_context(line, captions) in ({"plan"} if named_plan else {"plan", None})
        for line in lines if UNSPECIFIED.search(line["text"])
    )
    chosen = named_plan or [note for note in notes if note["context"] != "detail"]
    if not chosen or conflicting_note or len({round(note["ratio"], 10) for note in chosen}) > 1:
        return {"method": "unresolved", "labels": sorted({note["label"] for note in notes}),
                "reason": "The page does not identify one reliable floor-plan scale. Verify or calibrate it manually."}
    evidence = chosen[0]
    return {"method": "automatic", "source": "pdf_text", "label": evidence["label"],
            "evidence": evidence["evidence"], "box": evidence["box"],
            "pixels_per_foot": evidence["ratio"] * dpi,
            "reason": "Read from the plotted scale on this PDF page."}


def verify_sheet_from_pdf(db: Session, sheet: Sheet, page: fitz.Page) -> None:
    earlier = sheet.scale_verification if isinstance(sheet.scale_verification, dict) else None
    if is_verified(sheet) or (sheet.scale_verification is not None and (earlier or {}).get("method") != "unresolved"):
        return  # a scale already settled (by the PDF or the estimator) is never read again; an unresolved one is
    old_scale = sheet.pixels_per_foot
    if sheet.scale_source in ("preset", "calibrated") and old_scale and isfinite(old_scale) and old_scale > 0:
        proof = {"method": sheet.scale_source, "label": sheet.scale_text, "pixels_per_foot": old_scale}
    else:
        proof = printed_plan_scale(page, sheet.dpi)
    sheet.scale_verification = {**proof, "page_number": sheet.page_index + 1}
    if "pixels_per_foot" in proof:
        sheet.scale_verified = True
        sheet.scale_verified_by = None
        sheet.scale_verified_at = datetime.now(timezone.utc)
        sheet.scale_text = proof["label"]
        sheet.pixels_per_foot = proof["pixels_per_foot"]
        if proof["method"] == "automatic":
            sheet.scale_source = "detected"
        if old_scale != sheet.pixels_per_foot:
            recalculate_quantities(db, sheet)
