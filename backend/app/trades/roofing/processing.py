"""Roofing PDF post-processing hook (`check_pages`) on top of shared PlanFile & Sheet infrastructure.

Does NOT duplicate PDF rendering or OCR pipelines: reads shared `Sheet` rows and cached/saved PDF text,
classifies each page into the 11 Roofing categories, persists `RoofingSheetMeta`, shared `Classification`
rows with `trade="roofing"`, extracted roofing entities and cross-sheet references, resolves revisions, and
records `roofing.*` facts for scale/pitch discovery.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.models import PlanFile, Project, Sheet
from app.services.documents.pdf_processing import printed_scales
from app.services.documents.search import sheet_lines
from app.trades.roofing.ai import (
    apply_revision_precedence,
    classify_roof_page_deterministic,
    extract_revision_identifier,
    extract_roofing_entities_and_refs,
    resolve_project_references,
    sync_project_intelligence_issues,
    upsert_sheet_entities_and_refs,
)
from app.trades.roofing.models import RoofingSheetMeta
from app.trades.roofing.questions import record_roofing_fact, sync_open_questions

log = logging.getLogger(__name__)


def _detect_ocr_scale(lines: list[dict]) -> tuple[str, float] | None:
    """Detect plotted architectural scale from OCR/PDF text lines, tolerating common OCR formatting noise."""
    for ln in lines:
        txt = str(ln.get("text") or "")
        scales = printed_scales(txt)
        if scales:
            return scales[0]
    for ln in lines:
        txt = str(ln.get("text") or "").strip()
        if "SCALE" not in txt.upper():
            continue
        cleaned = txt.replace("1/B", "1/8").replace("º", "\"").replace("°", "\"").replace("⁵", "\"").replace("²", "\"")
        scales = printed_scales(cleaned)
        if scales:
            return scales[0]
        m = re.search(
            r"SCALE\s*[:=]?\s*(1/16|3/32|1/8|3/16|1/4|3/8|1/2|3/4|1)\s*[\"']?\s*(?:=\s*1['\"°-]?\s*-?\s*0[\"']?)?",
            cleaned,
            re.I,
        )
        if m:
            norm = f'{m.group(1)}" = 1\'-0"'
            scales = printed_scales(norm)
            if scales:
                return scales[0]
    return None


def _detect_sheet_default_pitch(entities: list[dict], lines: list[dict]) -> str | None:
    for e in entities:
        if e.get("entity_type") in ("rise_run", "roof_slope"):
            txt = str(e.get("normalized_value") or e.get("raw_text") or "")
            m = re.search(r"\b(\d{1,2}(?:\.\d+)?)\s*[:/]\s*12\b", txt)
            if m:
                return f"{m.group(1)}:12"
    for line in lines[:180]:
        txt = str(line.get("text") or "")
        m = re.search(r"\bSLOPE\s*[:=]?\s*(\d{1,2}(?:\.\d+)?)\s*[:/]\s*12\b", txt, re.I)
        if m:
            return f"{m.group(1)}:12"
    return None


def _detect_sheet_roof_system(entities: list[dict]) -> str | None:
    for e in entities:
        if e.get("entity_type") == "roof_system":
            rs = (e.get("details") or {}).get("roof_system")
            if rs in ("pitched", "flat", "mixed"):
                return rs
    return None


def process_project_sheets(db: Session, project_id: str, file_id: str | None = None, *, actor_email: str | None = None) -> list[RoofingSheetMeta]:
    """Classify and extract Roofing intelligence for all shared `Sheet` rows in a project (or specific file)."""
    q = db.query(Sheet).filter(Sheet.project_id == project_id)
    if file_id:
        q = q.filter(Sheet.file_id == file_id)
    sheets = q.order_by(Sheet.page_index).all()
    if not sheets:
        return []

    files_by_id = {
        pf.id: pf
        for pf in db.query(PlanFile).filter(PlanFile.id.in_({s.file_id for s in sheets if s.file_id})).all()
    }
    doc_cache: dict[str, Any] = {}
    metas: list[RoofingSheetMeta] = []

    try:
        for s in sheets:
            pf = files_by_id.get(s.file_id) if s.file_id else None
            lines: list[dict] = []
            if pf and pf.path and os.path.exists(pf.path):
                try:
                    lines = sheet_lines(s, pf.path, doc_cache)
                except Exception as exc:
                    log.warning("Could not read PDF lines for sheet %s: %s", s.id, exc)

            dnum = (s.number or f"P-{s.page_index + 1}").strip()
            title = (s.title or "").strip()
            rev_id = extract_revision_identifier(lines)
            cls_info = classify_roof_page_deterministic(lines, drawing_number=dnum, extracted_title=title)

            ents, refs = extract_roofing_entities_and_refs(
                lines,
                source_type="pdf_text" if lines else "ocr",
                page_category=cls_info["detected_page_type"],
            )
            roof_sys = _detect_sheet_roof_system(ents)
            default_pitch = _detect_sheet_default_pitch(ents, lines)

            if not s.pixels_per_foot and lines:
                found_scale = _detect_ocr_scale(lines)
                if found_scale:
                    label, inches_per_ft = found_scale
                    dpi = float(s.dpi or 150.0)
                    s.scale_text = label
                    s.pixels_per_foot = round(inches_per_ft * dpi, 4)
                    s.scale_source = s.scale_source or "detected"

            meta = db.get(RoofingSheetMeta, s.id)
            if not meta:
                meta = RoofingSheetMeta(sheet_id=s.id, project_id=project_id)
                db.add(meta)
            if meta.review_status != "corrected":
                meta.detected_page_type = cls_info["detected_page_type"]
                meta.classification_confidence = cls_info["classification_confidence"]
                meta.detection_source = cls_info["detection_source"]
                meta.review_status = cls_info["review_status"]
                meta.roof_system = roof_sys
                meta.default_pitch = default_pitch
            else:
                if roof_sys and not meta.roof_system:
                    meta.roof_system = roof_sys
                if default_pitch and not meta.default_pitch:
                    meta.default_pitch = default_pitch
            meta.drawing_number = dnum[:64]
            meta.extracted_title = title[:255]
            if rev_id and not meta.revision_identifier:
                meta.revision_identifier = rev_id
            metas.append(meta)

            # Update shared Sheet classification tag when unset or auto-classified
            if meta.review_status != "corrected" or not s.sheet_type:
                s.sheet_type = meta.detected_page_type
                s.discipline = "roofing" if meta.detected_page_type in (
                    "Roof Plan", "Roof Framing Plan", "Roof Demolition Plan", "Roof Assembly Schedule", "Roof Drainage Plan", "Roofing Specification"
                ) else s.discipline

            upsert_sheet_entities_and_refs(db, sheet=s, entities=ents, references=refs)

            if meta.detected_page_type in ("Roof Plan", "Roof Framing Plan", "Roof Demolition Plan", "Roof Drainage Plan"):
                if s.pixels_per_foot:
                    record_roofing_fact(
                        db,
                        project_id,
                        "sheet",
                        s.id,
                        "roofing.scale",
                        {"scale_text": s.scale_text or "custom", "pixels_per_foot": round(s.pixels_per_foot, 4)},
                        source="roofing_pdf",
                        status="confirmed" if s.scale_verified else "proposed",
                        evidence={"sheet_id": s.id, "sheet_number": meta.drawing_number or dnum},
                    )
                if meta.default_pitch:
                    record_roofing_fact(
                        db,
                        project_id,
                        "sheet",
                        s.id,
                        "roofing.pitch",
                        {"pitch": meta.default_pitch},
                        source="roofing_pdf",
                        status="proposed",
                        evidence={"sheet_id": s.id, "sheet_number": meta.drawing_number or dnum},
                    )

        apply_revision_precedence(db, project_id)
        resolve_project_references(db, project_id)
        sync_project_intelligence_issues(db, project_id)
        sync_open_questions(db, project_id)
        db.flush()
    finally:
        for d in doc_cache.values():
            try:
                d.close()
            except Exception:
                pass
    return metas


ROOFING_PIPELINE_STAGES: tuple[tuple[str, str], ...] = (
    ("rf_plans", "Identify roof plans"),
    ("rf_details", "Identify roof details"),
    ("rf_levels", "Extract roof levels"),
    ("rf_areas", "Extract roof areas"),
    ("rf_pitch_slope", "Extract pitch and slope information"),
    ("rf_edges", "Identify ridges, hips, valleys, eaves and rakes"),
    ("rf_parapets_penetrations", "Identify parapets and penetrations"),
    ("rf_drainage_accessories", "Identify drainage and accessories"),
    ("rf_assemblies", "Identify assemblies and material references"),
    ("rf_context", "Prepare Roofing measurement context"),
)

_ROOF_PLAN_TYPES = {
    "Roof Plan",
    "Roof Framing Plan",
    "Roof Demolition Plan",
    "Roof Drainage Plan",
}
_ROOF_DETAIL_TYPES = {
    "Roof Detail",
    "Roof Assembly Schedule",
    "Building Section",
    "Building Elevation",
    "Roofing Specification",
}
_ROOF_SHEET_RELEVANT_TYPES = _ROOF_PLAN_TYPES | _ROOF_DETAIL_TYPES


def run_pipeline(db: Session, plan: PlanFile, project: Project, created_by: str | None, runner) -> None:
    """Execute Roofing's 10 independent persisted stages reusing shared sheets & Roofing intelligence."""
    from app.services.documents.scale_verification import verify_sheet_from_pdf
    from app.trades.roofing.rules import get_effective_project_rule_profile
    import fitz

    sheets = (
        db.query(Sheet)
        .filter(Sheet.file_id == plan.id, Sheet.archived_at.is_(None))
        .order_by(Sheet.page_index)
        .all()
    )
    if not sheets:
        runner.fail("rf_plans", "No rendered sheets are available for Roofing.")
        return

    doc_cache: dict[str, Any] = {}
    pdf_doc = fitz.open(plan.path) if plan.path and os.path.exists(plan.path) else None
    sheet_lines_map: dict[str, list[dict]] = {}
    parsed_by_sheet: dict[str, tuple[dict, list[dict], list[dict], str | None]] = {}

    try:
        def _lines_for(s: Sheet) -> list[dict]:
            if s.id not in sheet_lines_map:
                if plan.path and os.path.exists(plan.path):
                    try:
                        sheet_lines_map[s.id] = sheet_lines(s, plan.path, doc_cache)
                    except Exception as exc:
                        log.warning("Could not read PDF lines for sheet %s: %s", s.id, exc)
                        sheet_lines_map[s.id] = []
                else:
                    sheet_lines_map[s.id] = []
            return sheet_lines_map[s.id]

        def _parsed_for(s: Sheet) -> tuple[dict, list[dict], list[dict], str | None]:
            if s.id not in parsed_by_sheet:
                lines = _lines_for(s)
                dnum = (s.number or f"P-{s.page_index + 1}").strip()
                title = (s.title or "").strip()
                rev_id = extract_revision_identifier(lines)
                cls_info = classify_roof_page_deterministic(lines, drawing_number=dnum, extracted_title=title)
                ents, refs = extract_roofing_entities_and_refs(
                    lines,
                    source_type="pdf_text" if lines else "ocr",
                    page_category=cls_info["detected_page_type"],
                )
                parsed_by_sheet[s.id] = (cls_info, ents, refs, rev_id)
            return parsed_by_sheet[s.id]

        rf_sheets: list[dict[str, Any]] = []
        roof_plan_count = 0
        roof_detail_count = 0

        # 1. Identify roof plans
        if not runner.should_skip("rf_plans"):
            runner.start("rf_plans", f"Scanning {len(sheets)} sheet(s) for roof plans…")
            for s in sheets:
                cls_info, _, _, rev_id = _parsed_for(s)
                dnum = (s.number or f"P-{s.page_index + 1}").strip()
                title = (s.title or "").strip()
                meta = db.get(RoofingSheetMeta, s.id)
                if not meta:
                    meta = RoofingSheetMeta(sheet_id=s.id, project_id=project.id)
                    db.add(meta)
                if meta.review_status != "corrected":
                    meta.detected_page_type = cls_info["detected_page_type"]
                    meta.classification_confidence = cls_info["classification_confidence"]
                    meta.detection_source = cls_info["detection_source"]
                    meta.review_status = cls_info["review_status"]
                meta.drawing_number = dnum[:64]
                meta.extracted_title = title[:255]
                if rev_id and not meta.revision_identifier:
                    meta.revision_identifier = rev_id
                if meta.review_status != "corrected" or not s.sheet_type:
                    s.sheet_type = meta.detected_page_type
                if meta.detected_page_type in _ROOF_PLAN_TYPES:
                    roof_plan_count += 1
                    s.discipline = "roofing"
                if meta.detected_page_type in _ROOF_SHEET_RELEVANT_TYPES:
                    rf_sheets.append({
                        "sheet_id": s.id,
                        "sheet_number": meta.drawing_number or dnum,
                        "title": title,
                        "page_number": s.page_index + 1,
                        "category": meta.detected_page_type,
                        "confidence": meta.classification_confidence,
                    })
            apply_revision_precedence(db, project.id)
            runner.set_identified_sheets(rf_sheets)
            if roof_plan_count:
                runner.complete("rf_plans", f"Identified {roof_plan_count} roof plan sheet(s).")
            else:
                runner.complete(
                    "rf_plans",
                    "No primary Roof Plan sheets were detected in this PDF.",
                    state="warning",
                )
        else:
            rf_sheets = list(runner.identified_sheets)

        # 2. Identify roof details
        if not runner.should_skip("rf_details"):
            runner.start("rf_details", "Identifying roof details, sections, elevations, and schedules…")
            for s in sheets:
                meta = db.get(RoofingSheetMeta, s.id)
                if meta and meta.detected_page_type in _ROOF_DETAIL_TYPES:
                    roof_detail_count += 1
                    if meta.detected_page_type in ("Roof Assembly Schedule", "Roofing Specification"):
                        s.discipline = "roofing"
            if roof_detail_count:
                runner.complete("rf_details", f"Identified {roof_detail_count} detail/section/schedule sheet(s).")
            elif rf_sheets:
                runner.complete("rf_details", "No separate roof detail or section sheets found.")
            else:
                runner.complete("rf_details", "No Roofing plans, details, or schedules found in this PDF.", state="warning")

        # 3. Extract roof levels
        if not runner.should_skip("rf_levels"):
            runner.start("rf_levels", "Extracting roof levels and roof systems…")
            levels_found = 0
            for s in sheets:
                _, ents, _, _ = _parsed_for(s)
                roof_sys = _detect_sheet_roof_system(ents)
                meta = db.get(RoofingSheetMeta, s.id)
                if meta and roof_sys and not meta.roof_system:
                    meta.roof_system = roof_sys
                levels_found += sum(1 for e in ents if e.get("entity_type") in ("roof_level", "roof_elevation", "roof_system"))
            runner.complete("rf_levels", f"Extracted {levels_found} roof level/system annotation(s) (unverified).")

        # 4. Extract roof areas
        if not runner.should_skip("rf_areas"):
            runner.start("rf_areas", "Verifying architectural scale and checking roof area references…")
            scaled_plans = 0
            verified_scales = 0
            area_hits = 0
            for s in sheets:
                _, ents, _, _ = _parsed_for(s)
                lines = _lines_for(s)
                if pdf_doc is not None and s.page_index < pdf_doc.page_count:
                    verify_sheet_from_pdf(db, s, pdf_doc[s.page_index])
                if not s.pixels_per_foot and lines:
                    found_scale = _detect_ocr_scale(lines)
                    if found_scale:
                        label, inches_per_ft = found_scale
                        dpi = float(s.dpi or 150.0)
                        s.scale_text = label
                        s.pixels_per_foot = round(inches_per_ft * dpi, 4)
                        s.scale_source = s.scale_source or "detected"
                if s.scale_verified and s.pixels_per_foot:
                    verified_scales += 1
                meta = db.get(RoofingSheetMeta, s.id)
                if meta and meta.detected_page_type in _ROOF_PLAN_TYPES and s.pixels_per_foot:
                    scaled_plans += 1
                    record_roofing_fact(
                        db, project.id, "sheet", s.id, "roofing.scale",
                        {"scale_text": s.scale_text or "custom", "pixels_per_foot": round(s.pixels_per_foot, 4)},
                        source="roofing_pdf",
                        status="confirmed" if s.scale_verified else "proposed",
                        evidence={"sheet_id": s.id, "sheet_number": meta.drawing_number},
                    )
                area_hits += sum(1 for e in ents if e.get("entity_type") in ("roof_dimension", "roof_area", "tear_off_scope"))
            runner.complete("rf_areas", f"{verified_scales} verified scale(s); {scaled_plans} scaled roof plan(s); {area_hits} area clue(s).")

        # 5. Extract pitch and slope information
        if not runner.should_skip("rf_pitch_slope"):
            runner.start("rf_pitch_slope", "Extracting pitch and slope callouts…")
            pitch_count = 0
            for s in sheets:
                _, ents, _, _ = _parsed_for(s)
                lines = _lines_for(s)
                p = _detect_sheet_default_pitch(ents, lines)
                meta = db.get(RoofingSheetMeta, s.id)
                if meta and p and not meta.default_pitch:
                    meta.default_pitch = p
                if meta and p:
                    pitch_count += 1
                    record_roofing_fact(
                        db, project.id, "sheet", s.id, "roofing.pitch",
                        {"pitch": p}, source="roofing_pdf", status="proposed",
                        evidence={"sheet_id": s.id, "sheet_number": meta.drawing_number},
                    )
            runner.complete("rf_pitch_slope", f"Extracted {pitch_count} sheet pitch/slope callout(s) (proposed).")

        # 6. Identify ridges, hips, valleys, eaves and rakes
        if not runner.should_skip("rf_edges"):
            runner.start("rf_edges", "Scanning plans for ridge, hip, valley, eave, and rake references…")
            edge_hits = 0
            for s in sheets:
                _, ents, _, _ = _parsed_for(s)
                edge_hits += sum(1 for e in ents if e.get("entity_type") in ("roof_edge", "flashing_edge", "overhang", "slope_edge"))
            runner.complete("rf_edges", f"Identified {edge_hits} ridge/hip/valley/eave/rake annotation(s).")

        # 7. Identify parapets and penetrations
        if not runner.should_skip("rf_parapets_penetrations"):
            runner.start("rf_parapets_penetrations", "Extracting parapet heights, curbs, skylights, and penetrations…")
            pp_hits = 0
            for s in sheets:
                _, ents, _, _ = _parsed_for(s)
                pp_hits += sum(1 for e in ents if e.get("entity_type") in ("parapet_height", "penetration", "flashing_height"))
            runner.complete("rf_parapets_penetrations", f"Extracted {pp_hits} parapet and penetration entity(s).")

        # 8. Identify drainage and accessories
        if not runner.should_skip("rf_drainage_accessories"):
            runner.start("rf_drainage_accessories", "Extracting roof drains, overflow drains, scuppers, and accessories…")
            da_hits = 0
            for s in sheets:
                _, ents, _, _ = _parsed_for(s)
                da_hits += sum(1 for e in ents if e.get("entity_type") in ("drainage", "accessory", "demolition_scope"))
            runner.complete("rf_drainage_accessories", f"Extracted {da_hits} drainage and accessory reference(s).")

        # 9. Identify assemblies and material references
        if not runner.should_skip("rf_assemblies"):
            runner.start("rf_assemblies", "Extracting roofing assemblies, membranes, insulation, and references…")
            total_ents = 0
            for s in sheets:
                _, ents, refs, _ = _parsed_for(s)
                upsert_sheet_entities_and_refs(db, sheet=s, entities=ents, references=refs)
                total_ents += len(ents)
            runner.complete("rf_assemblies", f"Persisted {total_ents} extracted Roofing entity(s) and assembly clues (unverified).")

        # 10. Prepare Roofing measurement context
        if not runner.should_skip("rf_context"):
            runner.start("rf_context", "Resolving cross-sheet references, rules profile, and Roofing context…")
            refs_resolved = resolve_project_references(db, project.id)
            sync_project_intelligence_issues(db, project.id)
            qs = sync_open_questions(db, project.id)
            get_effective_project_rule_profile(db, org_id=project.org_id, project_id=project.id, actor_email=created_by or "system")
            msg = (
                f"Prepared Roofing context: {len(rf_sheets)} sheet(s), {refs_resolved} cross-sheet ref(s), {len(qs)} question(s)."
                if rf_sheets else
                "Prepared Roofing context with warning: no Roofing plans/details found in this PDF."
            )
            runner.complete("rf_context", msg, state="completed" if rf_sheets else "warning")
    finally:
        if pdf_doc is not None:
            try:
                pdf_doc.close()
            except Exception:
                pass
        for d in doc_cache.values():
            try:
                d.close()
            except Exception:
                pass


def check_pages(file_id: str, created_by: str | None = None) -> None:
    """TradeModule `on_pdf_ready` hook called after shared PDF upload/rendering finishes."""
    with SessionLocal() as db:
        pf = db.get(PlanFile, file_id)
        if not pf:
            return
        project = db.get(Project, pf.project_id)
        if not project or "roofing" not in (project.trades or []):
            return
        process_project_sheets(db, project.id, file_id=file_id, actor_email=created_by)
        db.commit()
