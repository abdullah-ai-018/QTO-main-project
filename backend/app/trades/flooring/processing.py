"""Flooring's own independent PDF analysis and 6-stage trade processing pipeline.

Reuses shared `Sheet` rows and extracted PDF text/OCR lines without duplicating rendering or OCR, and never
modifies Drywall or Roofing records.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import fitz
from sqlalchemy.orm import Session

from app.models import OpenQuestion, PlanFile, Project, Sheet

log = logging.getLogger(__name__)

FLOORING_PIPELINE_STAGES: tuple[tuple[str, str], ...] = (
    ("fl_sheets", "Identifying floor plans and finish schedules"),
    ("fl_materials", "Identifying flooring types and materials"),
    ("fl_rooms", "Extracting room names and areas"),
    ("fl_transitions", "Identifying floor transitions and finish boundaries"),
    ("fl_context", "Preparing Flooring measurement context"),
    ("fl_workspace", "Preparing Flooring workspace data"),
)

_FINISH_SHEET_RE = re.compile(
    r"\b(?:FINISH(?:ES)?\s+(?:SCHEDULE|PLAN|LEGEND|NOTES)|ROOM\s+FINISH|FLOOR(?:ING)?\s+(?:PLAN|FINISH|SCHEDULE)|CARPET\s+PLAN|TILE\s+PLAN)\b",
    re.I,
)
_FLOOR_MATERIAL_RE = re.compile(
    r"\b(?:CPT[-\s]?\d*|LVT[-\s]?\d*|VCT[-\s]?\d*|LVP[-\s]?\d*|CT[-\s]?\d*|PT[-\s]?\d*|RB[-\s]?\d*|"
    r"CARPET(?:\s+TILE)?|LUXURY\s+VINYL|PORCELAIN\s+TILE|CERAMIC\s+TILE|QUARRY\s+TILE|"
    r"RUBBER\s+BASE|COVE\s+BASE|HARDWOOD|TERRAZZO|EPOXY\s+FLOOR|SEALED\s+CONCRETE)\b",
    re.I,
)
_ROOM_LINE_RE = re.compile(
    r"\b(?:LOBBY|CORRIDOR|OFFICE|CONFERENCE|RESTROOM|BATH(?:ROOM)?|KITCHEN|BEDROOM|LIVING|DINING|"
    r"ENTRY|FOYER|HALL(?:WAY)?|STORAGE|CLOSET|MECH|UTILITY|LAUNDRY|VESTIBULE|STAIR|CLASSROOM)\b",
    re.I,
)
_AREA_RE = re.compile(r"\b(\d{2,5}(?:\.\d+)?)\s*(?:SF|SQ\.?\s*FT\.?)\b", re.I)
_TRANSITION_RE = re.compile(
    r"\b(?:TRANSITION(?:\s+STRIP)?|THRESHOLD|SADDLE|REDUCER|SCHLUTER|METAL\s+EDGE|FINISH\s+BOUNDARY|WALL\s+BASE|COVE\s+BASE|BASEBOARD)\b",
    re.I,
)


def _record_flooring_fact(db: Session, project_id: str, subject_type: str, subject_key: str, key: str, value: Any, evidence: dict | None = None) -> None:
    from app.services.facts import store as facts

    full_key = key if key.startswith("flooring.") else f"flooring.{key}"
    fact = facts.record(
        db,
        project_id,
        subject_type[:20],
        subject_key[:100],
        full_key[:60],
        value,
        source="flooring_pdf",
        status="proposed",
        evidence=evidence,
    )
    fact.trade = "flooring"


def check_pages(file_id: str, created_by: str) -> None:
    """Backward-compatible single-call helper (skips Sheet mutation when Drywall is also selected)."""
    from app.core.db import SessionLocal
    from app.services.ai.local_page_kind import classify_page_from_text, plan_title
    from app.services.documents.scale_verification import verify_sheet_from_pdf
    from app.services.documents.search import page_lines
    from app.trades import registry

    with SessionLocal() as db:
        plan = db.get(PlanFile, file_id)
        project = db.get(Project, plan.project_id) if plan else None
        if project is None or any(m.key == "drywall" for m in registry.of_project(project)):
            return
        sheets = db.query(Sheet).filter(Sheet.file_id == plan.id, Sheet.archived_at.is_(None)).order_by(Sheet.page_index).all()
        if not plan.path or not os.path.exists(plan.path):
            return
        with fitz.open(plan.path) as document:
            for sheet in sheets:
                try:
                    page = document[sheet.page_index]
                    found = classify_page_from_text(page_lines(page, sheet.dpi), sheet.number, sheet.title)
                    kind = found["kind"] if found else ("floor_plan" if plan_title(sheet.title or "") else None)
                    if kind and not sheet.sheet_type:
                        sheet.sheet_type = kind
                    if kind == "floor_plan":
                        verify_sheet_from_pdf(db, sheet, page)
                    db.commit()
                except Exception:  # noqa: BLE001 - one unreadable page must not leave others unchecked
                    db.rollback()
                    log.exception("Flooring could not check page %s of PDF %s", sheet.page_index + 1, file_id)


def run_pipeline(db: Session, plan: PlanFile, project: Project, created_by: str | None, runner) -> None:
    """Execute Flooring's 6 independent stages on shared rendered sheets."""
    from app.services.ai.local_page_kind import FINISH_PAGE, classify_page_from_text, plan_title
    from app.services.documents.scale_verification import verify_sheet_from_pdf
    from app.services.documents.search import page_lines, sheet_lines

    sheets = (
        db.query(Sheet)
        .filter(Sheet.file_id == plan.id, Sheet.archived_at.is_(None))
        .order_by(Sheet.page_index)
        .all()
    )
    if not sheets:
        runner.fail("fl_sheets", "No rendered sheets are available for Flooring.")
        return

    doc_cache: dict[str, Any] = {}
    pdf_doc = fitz.open(plan.path) if plan.path and os.path.exists(plan.path) else None
    lines_by_sheet: dict[str, list[dict]] = {}
    try:
        def _get_lines(s: Sheet) -> list[dict]:
            if s.id not in lines_by_sheet:
                if pdf_doc is not None and s.page_index < pdf_doc.page_count:
                    lines_by_sheet[s.id] = page_lines(pdf_doc[s.page_index], s.dpi)
                elif plan.path and os.path.exists(plan.path):
                    lines_by_sheet[s.id] = sheet_lines(s, plan.path, doc_cache)
                else:
                    lines_by_sheet[s.id] = []
            return lines_by_sheet[s.id]

        # 1. Identifying floor plans and finish schedules
        fl_sheets: list[dict[str, Any]] = []
        floor_sheet_objs: list[Sheet] = []
        if not runner.should_skip("fl_sheets"):
            runner.start("fl_sheets", f"Scanning {len(sheets)} sheet(s) for floor plans and finish schedules…")
            for s in sheets:
                lines = _get_lines(s)
                found = classify_page_from_text(lines, s.number, s.title)
                kind = found["kind"] if found else ("floor_plan" if plan_title(s.title or "") else None)
                is_finish = bool(
                    _FINISH_SHEET_RE.search(s.title or "")
                    or any(_FINISH_SHEET_RE.search(str(ln.get("text") or "")) or FINISH_PAGE.search(str(ln.get("text") or "")) for ln in lines[:120])
                )
                if kind == "floor_plan" or is_finish or (s.sheet_type in ("floor_plan", "finish_schedule")):
                    cat = "finish_schedule" if is_finish and kind != "floor_plan" else "floor_plan"
                    has_drywall = "drywall" in (project.trades or [])
                    if not has_drywall:
                        if not s.sheet_type:
                            s.sheet_type = cat
                        if cat == "floor_plan" and pdf_doc is not None and s.page_index < pdf_doc.page_count:
                            verify_sheet_from_pdf(db, s, pdf_doc[s.page_index])
                    floor_sheet_objs.append(s)
                    fl_sheets.append({
                        "sheet_id": s.id,
                        "sheet_number": s.number or f"P-{s.page_index + 1}",
                        "title": s.title or "",
                        "page_number": s.page_index + 1,
                        "category": cat,
                        "confidence": (found or {}).get("confidence") or 0.85,
                    })
            runner.set_identified_sheets(fl_sheets)
            if fl_sheets:
                runner.complete("fl_sheets", f"Identified {len(fl_sheets)} floor plan/finish schedule sheet(s).")
            else:
                runner.complete(
                    "fl_sheets",
                    "No floor plans or finish schedules were identified for Flooring in this PDF.",
                    state="warning",
                )
        else:
            fl_sheets = list(runner.identified_sheets)
            ids = {sh["sheet_id"] for sh in fl_sheets}
            floor_sheet_objs = [s for s in sheets if s.id in ids]

        target_sheets = floor_sheet_objs or sheets

        # 2. Identifying flooring types and materials
        if not runner.should_skip("fl_materials"):
            runner.start("fl_materials", "Scanning finish schedules and notes for flooring materials…")
            found_materials: list[str] = []
            seen_m: set[str] = set()
            for s in target_sheets:
                for ln in _get_lines(s):
                    for m in _FLOOR_MATERIAL_RE.finditer(str(ln.get("text") or "")):
                        tok = m.group(0).strip().upper()
                        if tok not in seen_m:
                            seen_m.add(tok)
                            found_materials.append(tok)
            if found_materials:
                _record_flooring_fact(db, project.id, "project", project.id, "flooring.materials", {"candidates": found_materials[:30]})
                runner.complete("fl_materials", f"Found {len(found_materials)} flooring material reference(s) (proposed).")
            else:
                runner.complete(
                    "fl_materials",
                    "No finish schedule material codes found; estimator can assign Flooring conditions manually.",
                    state="warning" if not fl_sheets else "completed",
                )

        # 3. Extracting room names and areas
        if not runner.should_skip("fl_rooms"):
            runner.start("fl_rooms", "Extracting room labels and area annotations from plans…")
            rooms: list[str] = []
            areas: list[str] = []
            for s in floor_sheet_objs:
                for ln in _get_lines(s):
                    txt = str(ln.get("text") or "").strip()
                    if _ROOM_LINE_RE.search(txt) and len(txt) <= 60:
                        rooms.append(txt)
                    for am in _AREA_RE.finditer(txt):
                        areas.append(am.group(0))
            if rooms or areas:
                _record_flooring_fact(db, project.id, "project", project.id, "flooring.rooms", {"rooms": rooms[:40], "area_notes": areas[:30]})
                runner.complete("fl_rooms", f"Extracted {len(rooms)} room label(s) and {len(areas)} area note(s) (unverified).")
            else:
                runner.complete("fl_rooms", "No room name or SF labels extracted from PDF text.")

        # 4. Identifying floor transitions and finish boundaries
        if not runner.should_skip("fl_transitions"):
            runner.start("fl_transitions", "Scanning for floor transitions, thresholds, and wall base…")
            trans_hits: list[str] = []
            for s in target_sheets:
                for ln in _get_lines(s):
                    txt = str(ln.get("text") or "").strip()
                    if _TRANSITION_RE.search(txt) and len(txt) <= 100:
                        trans_hits.append(txt)
            if trans_hits:
                _record_flooring_fact(db, project.id, "project", project.id, "flooring.transitions", {"notes": trans_hits[:20]})
                runner.complete("fl_transitions", f"Found {len(trans_hits)} transition/base reference(s).")
            else:
                runner.complete("fl_transitions", "No explicit transition strip or threshold notes detected.")

        # 5. Preparing Flooring measurement context
        if not runner.should_skip("fl_context"):
            runner.start("fl_context", "Preparing Flooring scale and measurement context…")
            scaled = 0
            for s in floor_sheet_objs:
                if s.pixels_per_foot:
                    scaled += 1
                    _record_flooring_fact(
                        db,
                        project.id,
                        "sheet",
                        s.id,
                        "flooring.scale",
                        {"scale_text": s.scale_text or "custom", "pixels_per_foot": round(s.pixels_per_foot, 4)},
                        evidence={"sheet_id": s.id, "sheet_number": s.number},
                    )
            if floor_sheet_objs and scaled < len(floor_sheet_objs):
                qkey = f"flooring.scale_missing.{plan.id}"
                q = db.query(OpenQuestion).filter(OpenQuestion.project_id == project.id, OpenQuestion.dedupe_key == qkey).first()
                if not q:
                    db.add(OpenQuestion(
                        project_id=project.id,
                        kind="scale_unverified",
                        trade="flooring",
                        subject_type="project",
                        subject_key=project.id,
                        sheet_id=floor_sheet_objs[0].id,
                        prompt=f"Verify drawing scale on {len(floor_sheet_objs) - scaled} Flooring sheet(s) before takeoff.",
                        dedupe_key=qkey,
                    ))
            runner.complete("fl_context", f"Flooring measurement context ready ({scaled}/{len(floor_sheet_objs)} floor plan(s) scaled).")

        # 6. Preparing Flooring workspace data
        if not runner.should_skip("fl_workspace"):
            runner.start("fl_workspace", "Preparing Flooring Takeoff Studio workspace data…")
            msg = (
                f"Flooring workspace ready with {len(fl_sheets)} sheet(s) (finish items remain unverified until reviewed)."
                if fl_sheets else
                "Flooring workspace ready with warning: no floor plans or finish schedules found in this PDF."
            )
            runner.complete("fl_workspace", msg, state="completed" if fl_sheets else "warning")
    finally:
        if pdf_doc is not None:
            pdf_doc.close()
        for d in doc_cache.values():
            try:
                d.close()
            except Exception:
                pass
