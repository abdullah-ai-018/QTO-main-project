"""Flooring's own work on a PDF once it has been read: each page's kind, and a verified scale on every floor plan.

Titles, sheet numbers and the first reading of a scale are shared by every trade. Checking a floor plan's plotted scale
against the PDF used to happen only inside drywall's analysis, so a job without drywall never had a verified scale.
This does that check with the same functions drywall uses. It reads the PDF's own text: no AI, so it costs nothing.

It runs only on a job that is NOT bid on drywall. Where drywall is bid on, drywall's analysis already does this, and
flooring must not touch what drywall works from."""

import logging

import fitz

log = logging.getLogger(__name__)


def check_pages(file_id: str, created_by: str) -> None:
    from app.core.db import SessionLocal
    from app.models import PlanFile, Project, Sheet
    from app.services.ai.local_page_kind import classify_page_from_text, plan_title
    from app.services.documents.scale_verification import verify_sheet_from_pdf
    from app.services.documents.search import page_lines
    from app.trades import registry

    with SessionLocal() as db:
        plan = db.get(PlanFile, file_id)
        project = db.get(Project, plan.project_id) if plan else None
        if project is None or any(m.key == "drywall" for m in registry.of_project(project)):
            return
        sheets = db.query(Sheet).filter(Sheet.file_id == plan.id).order_by(Sheet.page_index).all()
        with fitz.open(plan.path) as document:
            for sheet in sheets:
                try:
                    page = document[sheet.page_index]
                    found = classify_page_from_text(page_lines(page, sheet.dpi), sheet.number, sheet.title)
                    kind = found["kind"] if found else ("floor_plan" if plan_title(sheet.title or "") else None)
                    if kind and not sheet.sheet_type:
                        sheet.sheet_type = kind
                    if kind == "floor_plan":
                        # Verified only when the page names one reliable scale; otherwise it stays for the estimator.
                        verify_sheet_from_pdf(db, sheet, page)
                    db.commit()
                except Exception:  # noqa: BLE001 - one unreadable page must not leave the others unchecked
                    db.rollback()
                    log.exception("Flooring could not check page %s of PDF %s", sheet.page_index + 1, file_id)
