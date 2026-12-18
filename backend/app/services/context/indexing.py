"""Retry document indexing and reconcile deletions across the two databases.

Indexing never runs OCR. A page whose text needs OCR is saved as "needs_ocr" and its OCR is queued on the OCR queue
(retry_page_ocr); this run goes on with the other pages. The run has a soft and a hard time limit (worker.py). At the
soft limit the pages finished so far stay saved, the pages not saved yet are saved as "pending" and the run returns. A
run killed at the hard limit cannot save anything, so it leaves `context_index_started_at` set: the processing gate
reports that step as failed once the limit has passed.
"""

import logging
import time
from contextlib import contextmanager
from datetime import datetime, timezone

import fitz
from celery.exceptions import SoftTimeLimitExceeded
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import text

from app.core.config import settings
from app.core.context_db import ContextSessionLocal, init_context_database
from app.core.db import SessionLocal
from app.models import ContextDeletion, PlanFile, Sheet, WallPage
from app.services.context.store import PAGE_FINAL, PAGE_NEEDS_OCR, PAGE_NO_TEXT, PAGE_OK, PAGE_PENDING

log = logging.getLogger(__name__)

STOPPED_NOTE = "Page text indexing stopped at its time limit."
FAILED_NOTE = "Page text indexing failed."
PENDING_NOTE = "Not indexed yet: indexing stopped at its time limit. Retry indexing."


def _source_exists(db, file_id: str) -> bool:
    # Hold a shared source lock through the independent context commit.
    return db.query(PlanFile.id).filter_by(id=file_id).with_for_update(read=True).scalar() is not None


@contextmanager
def _context_session(file_id: str):
    """The context session for one indexing run, or None when another run holds this PDF. On PostgreSQL the run holds an
    advisory lock for its whole length (across its per-page commits), so two runs never index the same PDF."""
    with ContextSessionLocal() as probe:
        dialect = probe.bind.dialect.name
        engine = probe.bind
    if dialect != "postgresql":
        with ContextSessionLocal() as context:
            yield context
        return
    with engine.connect() as connection:
        locked = connection.execute(text("SELECT pg_try_advisory_lock(hashtext(:file_id), 6650214)"),
                                    {"file_id": file_id}).scalar_one()
        if not locked:
            yield None
            return
        connection.commit()
        try:
            with ContextSessionLocal(bind=connection) as context:
                yield context
        finally:
            connection.rollback()
            connection.execute(text("SELECT pg_advisory_unlock(hashtext(:file_id), 6650214)"), {"file_id": file_id})
            connection.commit()


def index_saved_pdf(file_id: str, retry_incomplete: bool = True, *, force: bool = False,
                    page_ids: list[str] | None = None) -> bool:
    """Index an existing upload one page at a time and reuse its original sheet IDs."""
    if not init_context_database():
        return False
    started = time.monotonic()
    try:
        with _context_session(file_id) as context:
            if context is None:
                log.info("Context indexing skipped for PDF %s: another run is indexing it", file_id)
                return False
            with SessionLocal() as source:
                plan = source.get(PlanFile, file_id)
                if plan is None or plan.status != "ready":
                    return False
                plan.context_index_started_at = datetime.now(timezone.utc)
                plan.context_index_error = None
                source.commit()
                log.info("Context indexing started for PDF %s (%d pages)", file_id, plan.page_count)
                if force or page_ids is not None:
                    _index_pages(source, context, plan, retry_incomplete, force=force, page_ids=page_ids)
                else:
                    _index_pages(source, context, plan, retry_incomplete)
    except SoftTimeLimitExceeded:
        log.warning("Context indexing for PDF %s stopped at its soft time limit after %.0f s; the pages not saved are "
                    "pending", file_id, time.monotonic() - started)
        _mark_pending_pages(file_id)
        _finish(file_id, STOPPED_NOTE)
        return False
    except Exception:
        log.exception("Context indexing failed for PDF %s after %.0f s", file_id, time.monotonic() - started)
        _finish(file_id, FAILED_NOTE)
        raise
    _finish(file_id, None)
    log.info("Context indexing finished for PDF %s in %.0f s", file_id, time.monotonic() - started)
    return True


def _finish(file_id: str, error: str | None) -> None:
    """Record that the run ended (its start marker is cleared), with the reason it stopped early, if it did."""
    try:
        with SessionLocal() as db:
            plan = db.get(PlanFile, file_id)
            if plan is not None:
                plan.context_index_started_at = None
                plan.context_index_error = error
                db.commit()
    except Exception:  # noqa: BLE001 - the run's result is already saved page by page; the gate still times out
        log.exception("Could not record the end of context indexing for PDF %s", file_id)


def _first_sheets(source, file_id: str) -> dict[int, Sheet]:
    sheets: dict[int, Sheet] = {}
    for sheet in source.query(Sheet).filter_by(file_id=file_id).order_by(Sheet.page_index, Sheet.created_at, Sheet.id):
        sheets.setdefault(sheet.page_index, sheet)
    return sheets


def _index_pages(source, context, plan, retry_incomplete: bool, *, force: bool = False,
                 page_ids: list[str] | None = None) -> None:
    from app.services.context import store
    from app.services.context.extract import EXTRACTOR_VERSION

    if not _source_exists(source, plan.id):
        return
    file_id = plan.id
    statuses = store.page_statuses(context, file_id)
    stale = store.stale_pages(context, file_id, EXTRACTOR_VERSION) if retry_incomplete else set()
    if (not force and len(statuses) >= plan.page_count and not stale
            and (not retry_incomplete or all(value in (PAGE_OK, PAGE_NO_TEXT) for value in statuses.values()))):
        return
    sheets = _first_sheets(source, file_id)
    if page_ids is not None:
        sheets = {index: sheet for index, sheet in sheets.items() if sheet.id in page_ids}

    with fitz.open(plan.path) as pdf:
        store.ensure_document(context, document_id=file_id, project_id=plan.project_id, filename=plan.filename,
                              page_count=plan.page_count, original_path=plan.path,
                              metadata={"size_bytes": plan.size_bytes, "pdf": pdf.metadata or {}})
        context.commit()
        source.commit()
        if force:
            _index_each(source, context, file_id, pdf, list(sheets.items()), statuses)
            return
        missing = [(index, sheet) for index, sheet in sheets.items() if sheet.id not in statuses]
        if not _index_each(source, context, file_id, pdf, missing, statuses):
            return
        if retry_incomplete:
            # Pages saved by an older extractor are read again, and so is a page not final yet. A page whose OCR is
            # already queued or was tried is not read again here: its OCR saves its own context.
            queued = _queued_ocr_pages(source, file_id)
            again = [(index, sheet) for index, sheet in sheets.items()
                     if sheet.id in stale or statuses[sheet.id] not in PAGE_FINAL
                     or (statuses[sheet.id] == PAGE_NEEDS_OCR and sheet.id not in queued)]
            _index_each(source, context, file_id, pdf, again, statuses)


def _index_each(source, context, file_id: str, pdf, items: list, statuses: dict) -> bool:
    """Index these (page index, sheet) pairs in order, one page at a time, logging each. False when the PDF is gone."""
    for done, (page_index, sheet) in enumerate(items, 1):
        status = _index_sheet(source, context, file_id, pdf[page_index], sheet)
        if status is None:
            return False
        statuses[sheet.id] = status
        log.info("Context indexing PDF %s: page %d (sheet %s) saved as %s, %d of %d pages in this run",
                 file_id, sheet.page_index + 1, sheet.number, status, done, len(items))
    return True


def _index_sheet(source, context, file_id: str, page, sheet: Sheet) -> str | None:
    from app.services.context import store
    from app.services.context.extract import extract_page_context, page_context_metadata

    try:
        # allow_ocr=False: a page with no cached OCR is saved as needs_ocr here, never read by this task.
        payload = extract_page_context(page, sheet, allow_ocr=False)
    except SoftTimeLimitExceeded:  # the run stops (index_saved_pdf); this page is not saved as failed
        raise
    except Exception:
        log.exception("Could not extract document context for sheet %s", sheet.id)
        payload = {**page_context_metadata(sheet), "status": "failed",
                   "error": "Document context extraction failed for this page."}
    if not _source_exists(source, file_id):
        return None
    store.save_page_context(context, document_id=file_id, **payload)
    context.commit()
    source.commit()
    if payload["status"] == PAGE_NEEDS_OCR:
        _queue_page_ocr(source, sheet)
    return payload["status"]


def _queued_ocr_pages(source, file_id: str) -> set[str]:
    """The pages of this PDF that have an OCR state (queued, read, timed out or failed)."""
    rows = (source.query(WallPage.sheet_id, WallPage.ocr).join(Sheet, Sheet.id == WallPage.sheet_id)
            .filter(Sheet.file_id == file_id).all())
    return {sheet_id for sheet_id, ocr_state in rows if ocr_state}


def _queue_page_ocr(source, sheet: Sheet) -> None:
    """A page that needs OCR and has no OCR state yet: its OCR is queued (retry_page_ocr, its own time limit). It is
    never run here. Its state says so, so the gate's OCR step and the page list show it."""
    from app.services.documents import ocr_fallback
    from app.services.documents.ocr import ocr_enabled

    page = source.get(WallPage, sheet.id)
    if page is not None and page.ocr:
        return
    if page is None:
        page = WallPage(sheet_id=sheet.id)
        source.add(page)
    if not ocr_enabled():
        page.ocr = ocr_fallback.failed_state("OCR is turned off on this server")
        source.commit()
        return
    limit = settings.ocr_page_timeout_s
    page.ocr = ocr_fallback.read_state(ocr_fallback.SCANNED_PENDING, ocr_fallback.SCANNED_REASON)
    ocr_fallback.mark_pending(page, limit)
    source.commit()
    try:
        from app.worker import retry_page_ocr_task

        retry_page_ocr_task.delay(sheet.id, limit)
        log.info("OCR queued for sheet %s (needs OCR, indexing continues)", sheet.id)
    except Exception:  # noqa: BLE001 - the page says it could not be read; the other pages go on
        log.warning("Could not queue OCR for sheet %s", sheet.id)
        ocr_fallback.fail_queued_page(source, sheet.id, "could not reach the worker to read this page")


def _mark_pending_pages(file_id: str) -> None:
    """After the soft limit: every page not saved yet is saved as pending (pages already saved keep their result)."""
    from app.services.context import store
    from app.services.context.extract import page_context_metadata

    try:
        with SessionLocal() as source, _context_session(file_id) as context:
            if context is None:
                return
            statuses = store.page_statuses(context, file_id)
            marked = 0
            for sheet in _first_sheets(source, file_id).values():
                status = statuses.get(sheet.id)
                if status in PAGE_FINAL or status == PAGE_PENDING:
                    continue
                try:
                    store.save_page_context(context, document_id=file_id, status=PAGE_PENDING, error=PENDING_NOTE,
                                            **page_context_metadata(sheet))
                    context.commit()
                    marked += 1
                except Exception:  # noqa: BLE001 - one page that cannot be marked never stops the others
                    context.rollback()
                    log.exception("Could not mark sheet %s as pending", sheet.id)
            log.info("Context indexing PDF %s: %d pages marked pending", file_id, marked)
    except Exception:  # noqa: BLE001 - the run's end is still recorded; the gate reports the stop
        log.exception("Could not mark the pending pages of PDF %s", file_id)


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
