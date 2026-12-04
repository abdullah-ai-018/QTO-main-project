"""Retry document indexing and reconcile deletions across the two databases."""

import logging

import fitz
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import text

from app.core.config import settings
from app.core.context_db import ContextSessionLocal, init_context_database
from app.core.db import SessionLocal
from app.models import ContextDeletion, PlanFile, Sheet, WallPage
from app.services.context.store import PAGE_FINAL, PAGE_NEEDS_OCR, PAGE_NO_TEXT, PAGE_OK

log = logging.getLogger(__name__)


def _source_exists(db, file_id: str) -> bool:
    # Hold a shared source lock through the independent context commit.
    return db.query(PlanFile.id).filter_by(id=file_id).with_for_update(read=True).scalar() is not None


def index_saved_pdf(file_id: str, retry_incomplete: bool = True) -> None:
    """Index an existing upload one page at a time and reuse its original sheet IDs."""
    if not init_context_database():
        return
    with SessionLocal() as source, ContextSessionLocal() as context:
        plan = source.get(PlanFile, file_id)
        if plan is None or plan.status != "ready":
            return
        if context.bind.dialect.name == "postgresql":
            # Use a connection held across per-page commits, so another retry cannot process the same PDF.
            with context.bind.connect() as connection:
                locked = connection.execute(text("SELECT pg_try_advisory_lock(hashtext(:file_id), 6650214)"),
                                            {"file_id": file_id}).scalar_one()
                if not locked:
                    return
                connection.commit()
                try:
                    with ContextSessionLocal(bind=connection) as locked_session:
                        _index_pages(source, locked_session, plan, retry_incomplete)
                finally:
                    connection.rollback()
                    connection.execute(text("SELECT pg_advisory_unlock(hashtext(:file_id), 6650214)"),
                                       {"file_id": file_id})
                    connection.commit()
            return
        _index_pages(source, context, plan, retry_incomplete)


def _index_pages(source, context, plan, retry_incomplete: bool) -> None:
    from app.services.context import store
    from app.services.context.extract import EXTRACTOR_VERSION

    if not _source_exists(source, plan.id):
        return
    file_id = plan.id
    statuses = store.page_statuses(context, file_id)
    stale = store.stale_pages(context, file_id, EXTRACTOR_VERSION) if retry_incomplete else set()
    if (len(statuses) >= plan.page_count and not stale
            and (not retry_incomplete or all(value in (PAGE_OK, PAGE_NO_TEXT) for value in statuses.values()))):
        return
    sheets = {}
    for sheet in source.query(Sheet).filter_by(file_id=file_id).order_by(Sheet.page_index, Sheet.created_at, Sheet.id):
        sheets.setdefault(sheet.page_index, sheet)

    with fitz.open(plan.path) as pdf:
        store.ensure_document(context, document_id=file_id, project_id=plan.project_id, filename=plan.filename,
                              page_count=plan.page_count, original_path=plan.path,
                              metadata={"size_bytes": plan.size_bytes, "pdf": pdf.metadata or {}})
        context.commit()
        source.commit()
        for page_index, sheet in sheets.items():
            if sheet.id not in statuses:
                status = _index_sheet(source, context, file_id, pdf[page_index], sheet, allow_ocr=False)
                if status is None:
                    return
                statuses[sheet.id] = status
        if retry_incomplete:
            # Pages saved by an older extractor are read again; OCR text already cached is reused, not paid for twice.
            for page_index, sheet in sheets.items():
                if sheet.id in stale:
                    status = _index_sheet(source, context, file_id, pdf[page_index], sheet, allow_ocr=False)
                    if status is None:
                        return
                    statuses[sheet.id] = status
            # A page whose OCR is already planned or was tried (a scanned page) is never read again here: that read has its
            # own time limit and saves the page's context itself. Other pages keep the fallback read.
            ocr_planned = {row.sheet_id for row in source.query(WallPage).join(Sheet, Sheet.id == WallPage.sheet_id)
                           .filter(Sheet.file_id == file_id) if row.ocr}
            for page_index, sheet in sheets.items():
                waiting_ocr = statuses[sheet.id] == PAGE_NEEDS_OCR and sheet.id in ocr_planned
                if statuses[sheet.id] not in PAGE_FINAL or (statuses[sheet.id] == PAGE_NEEDS_OCR and not waiting_ocr):
                    # a page waiting for its queued OCR keeps that state; any other page not final is read again here
                    if _index_sheet(source, context, file_id, pdf[page_index], sheet,
                                    allow_ocr=sheet.id not in ocr_planned) is None:
                        return


def _index_sheet(source, context, file_id: str, page: fitz.Page, sheet: Sheet, *, allow_ocr: bool) -> str | None:
    from app.services.context import store
    from app.services.context.extract import extract_page_context, page_context_metadata

    try:
        payload = extract_page_context(page, sheet, allow_ocr=allow_ocr)
    except Exception:
        log.exception("Could not extract document context for sheet %s", sheet.id)
        payload = {**page_context_metadata(sheet), "status": "failed",
                   "error": "Document context extraction failed for this page."}
    if not _source_exists(source, file_id):
        return None
    store.save_page_context(context, document_id=file_id, **payload)
    context.commit()
    source.commit()
    return payload["status"]


def remember_context_deletion(db, scope: str, target_id: str) -> None:
    if settings.context_database_url:
        db.add(ContextDeletion(scope=scope, target_id=target_id))


def request_context_cleanup() -> None:
    if not settings.context_database_url:
        return
    from app.worker import purge_document_context_task

    try:
        purge_document_context_task.delay()
    except (BrokerError, OSError):
        log.warning("Could not dispatch document context cleanup. The deletion is queued in PostgreSQL.")


def purge_deleted_context() -> None:
    if not init_context_database():
        return
    from app.services.context import store

    with SessionLocal() as source, ContextSessionLocal() as context:
        while True:
            deletions = (source.query(ContextDeletion).order_by(ContextDeletion.created_at)
                         .with_for_update(skip_locked=True).limit(50).all())
            if not deletions:
                return
            for deletion in deletions:
                delete = store.delete_project if deletion.scope == "project" else store.delete_document
                delete(context, deletion.target_id)
            context.commit()
            for deletion in deletions:
                source.delete(deletion)
            source.commit()
