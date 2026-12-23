"""Drywall's trade-aware processing steps and real 6-stage pipeline execution.

Shared PDF work (rendering, page text, title blocks, OCR) runs once in `services/documents/pdf_processing.py`.
This module executes Drywall's own independent stages:
1. Identifying architectural and floor plan sheets
2. Identifying wall types and partitions
3. Extracting wall heights and dimensions
4. Identifying doors, windows and openings
5. Preparing Drywall measurement context
6. Preparing Drywall workspace data
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from sqlalchemy.orm import Session

from app.models import Classification, PlanFile, Project, SectionHeightResult, Sheet, WallPage
from app.trades.base import SharedProcessing

log = logging.getLogger(__name__)

LABELS = {"classify": "Classifying pages", "wall_tags": "Finding wall tags"}

DRYWALL_PIPELINE_STAGES: tuple[tuple[str, str], ...] = (
    ("dw_sheets", "Identifying architectural and floor plan sheets"),
    ("dw_wall_types", "Identifying wall types and partitions"),
    ("dw_heights", "Extracting wall heights and dimensions"),
    ("dw_openings", "Identifying doors, windows and openings"),
    ("dw_context", "Preparing Drywall measurement context"),
    ("dw_workspace", "Preparing Drywall workspace data"),
)

_HEIGHT_RE = re.compile(
    r"(?:WALL\s*HT|CEILING\s*HT|CLG\.?\s*HT|B\.?O\.?\s*SLAB|T\.?O\.?\s*WALL|DECK\s*HT)\s*[:=@-]?\s*(\d{1,2}\s*'[\s-]*(?:\d{1,2}\s*\")?|\d{1,2}(?:\.\d+)?\s*(?:FT|'))",
    re.I,
)
_OPENING_RE = re.compile(
    r"\b(?:DOOR\s+SCHEDULE|WINDOW\s+SCHEDULE|OPENING\s+SCHEDULE|FRAME\s+SCHEDULE|HOLLOW\s+METAL|ALUMINUM\s+FRAME|ACCESS\s+PANEL)\b",
    re.I,
)
_WALL_TYPE_RE = re.compile(
    r"\b(?:PARTITION\s+TYPES?|WALL\s+TYPES?|PARTITION\s+SCHEDULE|WALL\s+LEGEND|FIRE[\s-]RATED|UL\s+[A-Z]\d{3}|STC[\s-]?\d{2})\b",
    re.I,
)


def _step(key: str, state: str, message: str) -> dict:
    return {"key": key, "label": LABELS[key], "state": state, "message": message}


def steps(db: Session, plan: PlanFile, shared: SharedProcessing) -> list[dict]:
    """Legacy gate steps preserved for Drywall (`test_processing_gate.py`, `test_processing_settled.py`)."""
    from app.trades.drywall.ai.wall_workflow import classification_stopped, tag_search_state

    out: list[dict] = []
    count = shared.count

    if not shared.rendered:
        out.append(shared.waiting("classify", LABELS["classify"]))
    else:
        done = sum(
            classification is not None
            for (classification,) in db.query(WallPage.classification).filter(WallPage.sheet_id.in_(shared.pages))
        )
        reason = classification_stopped(db, plan) if done < count else None
        if done >= count:
            out.append(_step("classify", "done", f"{count} pages classified"))
        elif reason:
            out.append(_step("classify", "failed", f"{count - done} of {count} pages were not classified: {reason[:300]} "
                                                   "They are treated as other pages and can be opened. Retry the analysis "
                                                   "on the project page."))
        else:
            out.append(_step("classify", "running", f"Classifying pages: {done} of {count}"))

    if not shared.rendered:
        out.append(shared.waiting("wall_tags", LABELS["wall_tags"]))
    else:
        out.append(_step("wall_tags", *tag_search_state(db, plan)))

    return out


def run_pipeline(db: Session, plan: PlanFile, project: Project, created_by: str | None, runner) -> None:
    """Execute Drywall's 6 persisted, trade-specific stages over already-rendered shared sheets."""
    import fitz

    from app.services.ai.local_page_kind import WALL_TABLE, classify_page_from_text, plan_title
    from app.services.documents.scale_verification import verify_sheet_from_pdf
    from app.services.documents.search import page_lines, sheet_lines
    from app.services.facts import questions
    from app.services.facts import store as facts
    from app.trades.drywall.hooks import start_uploaded_wall_catalog

    sheets = (
        db.query(Sheet)
        .filter(Sheet.file_id == plan.id, Sheet.archived_at.is_(None))
        .order_by(Sheet.page_index)
        .all()
    )
    if not sheets:
        runner.fail("dw_sheets", "No rendered sheets are available for Drywall.")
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

        # 1. Identifying architectural and floor plan sheets
        dw_sheets: list[dict[str, Any]] = []
        if not runner.should_skip("dw_sheets"):
            runner.start("dw_sheets", f"Scanning {len(sheets)} sheet(s) for architectural and floor plans…")
            for s in sheets:
                lines = _get_lines(s)
                wp = db.get(WallPage, s.id)
                cls = wp.classification if wp and wp.classification else None
                if cls is None:
                    found = classify_page_from_text(lines, s.number, s.title)
                    if not found and plan_title(s.title or ""):
                        found = {"kind": "floor_plan", "confidence": 0.8, "source": "title_block"}
                    if found:
                        cls = found
                        if wp is None:
                            wp = WallPage(sheet_id=s.id, classification=found)
                            db.add(wp)
                        else:
                            wp.classification = found
                kind = (cls or {}).get("kind") or s.sheet_type or "other"
                if kind in ("floor_plan", "reflected_ceiling_plan", "wall_schedule"):
                    if not s.sheet_type:
                        s.sheet_type = kind
                    if kind == "floor_plan" and pdf_doc is not None and s.page_index < pdf_doc.page_count:
                        verify_sheet_from_pdf(db, s, pdf_doc[s.page_index])
                    dw_sheets.append({
                        "sheet_id": s.id,
                        "sheet_number": s.number or f"P-{s.page_index + 1}",
                        "title": s.title or "",
                        "page_number": s.page_index + 1,
                        "category": kind,
                        "confidence": (cls or {}).get("confidence") or 0.85,
                    })
            runner.set_identified_sheets(dw_sheets)
            if dw_sheets:
                runner.complete("dw_sheets", f"Identified {len(dw_sheets)} Drywall architectural/plan sheet(s).")
            else:
                runner.complete(
                    "dw_sheets",
                    "No Drywall architectural floor plans, ceiling plans, or wall schedules were identified in this PDF.",
                    state="warning",
                )
        else:
            dw_sheets = list(runner.identified_sheets)

        # 2. Identifying wall types and partitions
        if not runner.should_skip("dw_wall_types"):
            runner.start("dw_wall_types", "Scanning partition legends and wall type schedules…")
            wall_type_tags: set[str] = set()
            legend_pages = 0
            for s in sheets:
                wp = db.get(WallPage, s.id)
                if wp and wp.wall_types:
                    for wt in wp.wall_types:
                        if isinstance(wt, dict) and wt.get("tag"):
                            wall_type_tags.add(str(wt["tag"]).strip())
                lines = _get_lines(s)
                if any(_WALL_TYPE_RE.search(str(ln.get("text") or "")) or WALL_TABLE.search(str(ln.get("text") or "")) for ln in lines[:120]):
                    legend_pages += 1
            if created_by:
                try:
                    start_uploaded_wall_catalog(plan.id, created_by)
                except Exception as exc:  # noqa: BLE001 - AI catalog error must not break Flooring/Roofing
                    log.warning("Drywall catalog dispatch note on %s: %s", plan.id, exc)
            if wall_type_tags or legend_pages:
                runner.complete(
                    "dw_wall_types",
                    f"Found {len(wall_type_tags)} wall type(s) across {max(legend_pages, 1 if wall_type_tags else 0)} legend/schedule page(s).",
                )
            else:
                runner.complete(
                    "dw_wall_types",
                    "No wall type schedule or partition tags found yet; estimator can define or run AI wall takeoff.",
                    state="warning" if not dw_sheets else "completed",
                )

        # 3. Extracting wall heights and dimensions
        if not runner.should_skip("dw_heights"):
            runner.start("dw_heights", "Checking floor plans and sections for wall heights and dimensions…")
            height_hits = 0
            for s in sheets:
                if s.wall_height_ft:
                    height_hits += 1
                lines = _get_lines(s)
                for ln in lines:
                    m = _HEIGHT_RE.search(str(ln.get("text") or ""))
                    if m:
                        height_hits += 1
                        f = facts.record(
                            db,
                            project.id,
                            "sheet",
                            s.number or s.id,
                            "height.proposed",
                            {"raw": m.group(1), "source_text": str(ln.get("text") or "")[:160]},
                            source="pdf_text",
                            status="proposed",
                            evidence={"sheet_id": s.id, "page_number": s.page_index + 1},
                        )
                        f.trade = "drywall"
                        break
            sec_hits = db.query(SectionHeightResult).filter(SectionHeightResult.sheet_id.in_([s.id for s in sheets])).count()
            total_h = height_hits + sec_hits
            runner.complete(
                "dw_heights",
                f"Detected {total_h} wall height/dimension reference(s) (proposed for estimator confirmation)."
                if total_h else "No explicit wall height callouts found; set floor/wall height in Drywall studio.",
            )

        # 4. Identifying doors, windows and openings
        if not runner.should_skip("dw_openings"):
            runner.start("dw_openings", "Checking schedules and plans for doors, windows, and openings…")
            opening_refs = 0
            for s in sheets:
                lines = _get_lines(s)
                if any(_OPENING_RE.search(str(ln.get("text") or "")) for ln in lines[:120]):
                    opening_refs += 1
            opening_conds = (
                db.query(Classification)
                .filter(Classification.project_id == project.id, Classification.trade == "drywall", Classification.opening_width_ft.isnot(None))
                .count()
            )
            runner.complete(
                "dw_openings",
                f"Found {opening_refs} schedule reference(s) and {opening_conds} opening condition(s).",
            )

        # 5. Preparing Drywall measurement context
        if not runner.should_skip("dw_context"):
            runner.start("dw_context", "Preparing Drywall measurement context and estimator questions…")
            qs = questions.refresh(db, project)
            runner.complete("dw_context", f"Prepared Drywall measurement context ({len(qs)} open question(s)).")

        # 6. Preparing Drywall workspace data
        if not runner.should_skip("dw_workspace"):
            runner.start("dw_workspace", "Preparing Drywall Takeoff Studio workspace data…")
            msg = (
                f"Drywall workspace ready with {len(dw_sheets)} relevant sheet(s) (unverified detections require estimator review)."
                if dw_sheets else
                "Drywall workspace ready (no architectural floor/ceiling plans auto-detected; manual takeoff available)."
            )
            runner.complete("dw_workspace", msg, state="completed" if dw_sheets else "warning")
    finally:
        if pdf_doc is not None:
            pdf_doc.close()
        for d in doc_cache.values():
            try:
                d.close()
            except Exception:
                pass
