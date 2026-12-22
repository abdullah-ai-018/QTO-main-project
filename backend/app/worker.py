import logging

from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import ai_mode, ocr_task_limits, settings

celery_app = Celery("drywall", broker=settings.redis_url)
celery_app.conf.broker_connection_retry_on_startup = True
celery_app.conf.task_acks_late = True
celery_app.conf.worker_prefetch_multiplier = 1
# Reading a PDF's text for the assistant can OCR pages for many minutes. It has its own queue, served by its own
# worker (see docker-compose.yml), so it never holds a slot that page rendering or wall analysis is waiting for.
INDEXING_QUEUE = "indexing"
INDEXING_TASKS = ("index_document_context", "embed_document_context", "purge_document_context", "retry_page_ocr",
                  "read_title_corner", "roofing.extract_roofing_context", "roofing.index_documents")
# Reading an uploaded PDF (rendering its pages) has its own queue and worker (the renderer service). A busy wall analysis
# for another project, which waits on model answers, never holds up a new upload.
RENDER_QUEUE = "render"
RENDER_TASKS = ("process_file", "roofing.process_document")
celery_app.conf.task_routes = {
    **{name: {"queue": INDEXING_QUEUE} for name in INDEXING_TASKS},
    **{name: {"queue": RENDER_QUEUE} for name in RENDER_TASKS},
}
log = logging.getLogger(__name__)
log.info("AI mode: %s", ai_mode(settings))


# Every task has a soft limit (SoftTimeLimitExceeded is raised in it, logged, and the task ends) and a hard limit (the
# worker kills it). Values come from config.py; the hard limit is above the soft one.
@celery_app.task(name="process_file", time_limit=settings.render_task_hard_limit_s,
                 soft_time_limit=settings.render_task_soft_limit_s)
def process_file_task(file_id: str, created_by: str | None = None) -> None:
    from app.services.documents.pdf_processing import process_file

    try:
        process_file(file_id)
    except SoftTimeLimitExceeded:
        log.error("Rendering PDF %s stopped at its soft time limit", file_id)
        raise
    _queue_scanned_ocr(file_id)
    try:
        if created_by is not None:
            _start_uploaded_wall_catalog(file_id, created_by)
    finally:
        if settings.context_database_url:
            try:
                index_document_context_task.delay(file_id)
            except (BrokerError, OSError):
                log.warning("Could not dispatch follow-up context indexing for PDF %s", file_id)


def _queue_scanned_ocr(file_id: str) -> None:
    """After a PDF has rendered, queue one OCR task per page that needs it on the indexing queue (in page order, one at a
    time). The upload is already ready; a page that cannot be queued is marked could not read; the upload never fails."""
    from app.core.db import SessionLocal
    from app.services.documents.ocr_fallback import fail_queued_page, queue_scanned_pages, refresh_context

    try:
        with SessionLocal() as db:
            queued, skipped = queue_scanned_pages(db, file_id)
            for sheet_id in skipped:  # over the cap: the context row stops saying it waits for OCR
                refresh_context(db, sheet_id)
    except Exception:  # noqa: BLE001 - the upload stays ready; the pages keep their state
        log.exception("Could not plan the OCR of the scanned pages of PDF %s", file_id)
        return
    for sheet_id, time_limit_s, kind in queued:
        try:
            if kind == "corner":
                read_title_corner_task.delay(sheet_id, time_limit_s)
            else:
                retry_page_ocr_task.delay(sheet_id, time_limit_s)
        except Exception:  # noqa: BLE001 - any failure to hand a page to the worker: the page says so, the others go on
            log.warning("Could not queue OCR for sheet %s of PDF %s", sheet_id, file_id)
            with SessionLocal() as db:
                fail_queued_page(db, sheet_id, "could not reach the worker to read this page")
                refresh_context(db, sheet_id)


def _start_uploaded_wall_catalog(file_id: str, created_by: str) -> None:
    from fastapi import HTTPException

    from app.core.db import SessionLocal
    from app.models import AiRun, PlanFile, Project, User
    from app.routers.walls import start_catalog
    from app.services.ai.wall_workflow import CATALOG, configured, latest_run, now

    if not configured("jev"):
        return
    with SessionLocal() as db:
        plan = db.get(PlanFile, file_id)
        user = db.get(User, created_by)
        project = db.get(Project, plan.project_id) if plan else None
        if not project or not user or user.org_id != project.org_id:
            return
        try:
            start_catalog(db, plan, user)
        except HTTPException as error:
            # A rendered upload stays usable and the estimator can start analysis later. The reason is saved as a failed
            # analysis, so the processing gate settles at once and offers "Retry analysis".
            log.warning("Could not auto-queue wall analysis for PDF %s (%s)", file_id, error.status_code)
            db.rollback()
            if plan.status == "ready" and latest_run(db, file_id=file_id) is None:
                db.add(AiRun(project_id=plan.project_id, file_id=file_id, kind=CATALOG, status="failed",
                             error=str(error.detail)[:1000], created_by=user.id, created_at=now()))
                db.commit()


@celery_app.task(name="run_ai_job", time_limit=settings.ai_job_task_hard_limit_s,
                 soft_time_limit=settings.ai_job_task_soft_limit_s)
def run_ai_job_task(run_id: str) -> None:
    from app.services.ai.ai_tasks import RESUME, run_ai_job

    try:
        if run_ai_job(run_id) == RESUME:
            log.warning("AI job %s continues in a new task (its time limit was reached)", run_id)
            run_ai_job_task.delay(run_id)
    except SoftTimeLimitExceeded:
        log.error("AI job %s stopped at its soft time limit", run_id)
        raise


# The document context tasks: a soft limit (the task saves what it finished and returns, so the queue moves on) and a hard
# limit (the worker kills it; nothing runs after that, so the gate reports the step as failed). Both come from settings.
@celery_app.task(name="index_document_context", autoretry_for=(SQLAlchemyError,), retry_backoff=10,
                 retry_backoff_max=120, max_retries=5, time_limit=settings.context_task_hard_limit_s,
                 soft_time_limit=settings.context_task_soft_limit_s)
def index_document_context_task(file_id: str, retry_incomplete: bool = True) -> None:
    """Index the saved pages of one PDF (no OCR here: pages that need it are queued on the OCR queue). Logs its start,
    each page's result and its finish, in indexing.index_saved_pdf."""
    from app.services.context.indexing import index_saved_pdf, purge_deleted_context

    try:
        index_saved_pdf(file_id, retry_incomplete)
        purge_deleted_context()
    except SoftTimeLimitExceeded:  # the pages saved so far are kept; the rest are pending (see index_saved_pdf)
        log.warning("Document context task for PDF %s stopped at its soft time limit", file_id)
    embed_document_task.delay(file_id)  # meaning search for the chatbot, once the page text is saved


@celery_app.task(name="embed_document_context", time_limit=settings.context_task_hard_limit_s,
                 soft_time_limit=settings.context_task_soft_limit_s)
def embed_document_task(file_id: str) -> None:
    from app.services.context.semantic import embed_saved_pdf

    log.info("Meaning search embedding started for PDF %s", file_id)
    try:
        embed_saved_pdf(file_id)
    except SoftTimeLimitExceeded:  # nothing was saved by this run; the next one embeds what is missing
        log.warning("Meaning search embedding for PDF %s stopped at its soft time limit", file_id)
        return
    except Exception:
        log.exception("Meaning search embedding failed for PDF %s", file_id)
        raise
    log.info("Meaning search embedding finished for PDF %s", file_id)


@celery_app.task(name="purge_document_context", autoretry_for=(SQLAlchemyError,), retry_backoff=10,
                 retry_backoff_max=120, max_retries=5, time_limit=settings.context_task_hard_limit_s,
                 soft_time_limit=settings.context_task_soft_limit_s)
def purge_document_context_task() -> None:
    from app.services.context.indexing import purge_deleted_context

    purge_deleted_context()


# Each OCR task has a soft limit (the page is saved as timed out and the task returns, so the queue moves on) and a hard
# limit (the worker kills the task; only if the soft limit could not be acted on). Both come from settings and cover both
# OCR engines. A worker process killed while reading (a native crash, out of memory) hands the task back to the queue
# (reject_on_worker_lost): the next process skips the engine that crashed, and gives up after a few deaths (ocr_attempts).
OCR_SOFT_LIMIT_S, OCR_HARD_LIMIT_S = ocr_task_limits(settings)


@celery_app.task(name="read_title_corner", time_limit=OCR_HARD_LIMIT_S, soft_time_limit=OCR_SOFT_LIMIT_S,
                 reject_on_worker_lost=True)
def read_title_corner_task(sheet_id: str, time_limit_s: float | None = None) -> None:
    """Read the title block corner of an outlined drawing (queued after its PDF rendered). Never runs in a web request."""
    from app.core.db import SessionLocal
    from app.models import Sheet
    from app.services.documents.ocr_fallback import read_corner_page, save_timed_out

    with SessionLocal() as db:
        sheet = db.get(Sheet, sheet_id)
        if sheet is not None:
            try:
                read_corner_page(db, sheet, time_limit_s)
            except SoftTimeLimitExceeded:  # hit outside the OCR step: the page is still saved as timed out
                db.rollback()
                save_timed_out(db, sheet_id)


@celery_app.task(name="retry_page_ocr", time_limit=OCR_HARD_LIMIT_S, soft_time_limit=OCR_SOFT_LIMIT_S,
                 reject_on_worker_lost=True)
def retry_page_ocr_task(sheet_id: str, time_limit_s: float | None = None) -> None:
    """Read one page with OCR: a scanned page queued after its PDF rendered (time_limit_s = ocr_page_timeout_s), or a page
    the estimator asked to read again (no limit given: ocr_retry_timeout_s). Never runs in a web request."""
    from app.core.db import SessionLocal
    from app.models import Sheet
    from app.services.documents.ocr_fallback import retry_page, save_timed_out

    with SessionLocal() as db:
        sheet = db.get(Sheet, sheet_id)
        if sheet is not None:
            try:
                retry_page(db, sheet, time_limit_s)
            except SoftTimeLimitExceeded:  # hit outside the OCR step: the page is still saved as timed out
                db.rollback()
                save_timed_out(db, sheet_id)


# ---------------------------------------------------------------------------
# Roofing Document Intelligence Tasks (namespaced roofing.*, routed to shared queues)
# ---------------------------------------------------------------------------

def _safe_send(task_name: str, document_id: str, **kwargs) -> None:
    try:
        celery_app.send_task(task_name, args=[document_id], kwargs=kwargs)
    except BrokerError as exc:
        log.warning("Could not enqueue %s for roofing document %s (%s)", task_name, document_id, exc)


@celery_app.task(
    name="roofing.process_document",
    bind=True,
    autoretry_for=(SQLAlchemyError, OSError),
    retry_backoff=10,
    retry_backoff_max=120,
    max_retries=3,
    time_limit=settings.render_task_hard_limit_s,
    soft_time_limit=settings.render_task_soft_limit_s,
)
def roofing_process_document_task(self, document_id: str) -> None:
    """Render pages for a Roofing PDF on the render queue and trigger context extraction."""
    from app.services.roofing.ingestion import process_roof_document

    task_id = getattr(self.request, "id", None)
    if process_roof_document(document_id, celery_task_id=task_id):
        _safe_send("roofing.extract_roofing_context", document_id)


@celery_app.task(
    name="roofing.extract_roofing_context",
    bind=True,
    autoretry_for=(SQLAlchemyError,),
    retry_backoff=15,
    retry_backoff_max=180,
    max_retries=3,
    time_limit=max(settings.context_task_hard_limit_s, OCR_HARD_LIMIT_S),
    soft_time_limit=max(settings.context_task_soft_limit_s, OCR_SOFT_LIMIT_S),
    reject_on_worker_lost=True,
)
def roofing_extract_context_task(self, document_id: str, page_id: str | None = None, run_ocr: bool = True,
                                 chain: bool = True) -> None:
    """Extract Roofing OCR, geometry/terminology/assembly entities, and callouts on the indexing queue."""
    from app.services.roofing.ingestion import extract_roof_document_context

    task_id = getattr(self.request, "id", None)
    ok = extract_roof_document_context(document_id, page_id=page_id, run_ocr=run_ocr, celery_task_id=task_id)
    if ok and chain:
        _safe_send("roofing.classify_pages", document_id)


@celery_app.task(
    name="roofing.classify_pages",
    bind=True,
    autoretry_for=(SQLAlchemyError,),
    retry_backoff=10,
    retry_backoff_max=120,
    max_retries=3,
    time_limit=settings.ai_job_task_hard_limit_s,
    soft_time_limit=settings.ai_job_task_soft_limit_s,
)
def roofing_classify_pages_task(self, document_id: str, allow_ai: bool = True, chain: bool = True) -> None:
    """Classify Roofing PDF pages into the 11 Roofing categories on the default celery queue."""
    from app.services.roofing.ingestion import classify_roof_document_pages

    task_id = getattr(self.request, "id", None)
    ok = classify_roof_document_pages(document_id, allow_ai=allow_ai, celery_task_id=task_id)
    if ok and chain:
        _safe_send("roofing.extract_assembly_references", document_id)


@celery_app.task(
    name="roofing.extract_assembly_references",
    bind=True,
    autoretry_for=(SQLAlchemyError,),
    retry_backoff=10,
    retry_backoff_max=120,
    max_retries=3,
    time_limit=settings.context_task_hard_limit_s,
    soft_time_limit=settings.context_task_soft_limit_s,
)
def roofing_extract_assembly_references_task(self, document_id: str, chain: bool = True) -> None:
    """Resolve Roofing cross-sheet and assembly-schedule references, then index into Context DB."""
    from app.services.roofing.ingestion import extract_roof_assembly_references

    task_id = getattr(self.request, "id", None)
    ok = extract_roof_assembly_references(document_id, celery_task_id=task_id)
    if ok and chain:
        _safe_send("roofing.index_documents", document_id)


@celery_app.task(
    name="roofing.index_documents",
    bind=True,
    autoretry_for=(SQLAlchemyError,),
    retry_backoff=15,
    retry_backoff_max=180,
    max_retries=3,
    time_limit=settings.context_task_hard_limit_s,
    soft_time_limit=settings.context_task_soft_limit_s,
)
def roofing_index_documents_task(self, document_id: str) -> None:
    """Persist Roofing document pages, entities, and cross-sheet references in Context DB."""
    from app.services.roofing.ingestion import index_roof_document_context

    task_id = getattr(self.request, "id", None)
    index_roof_document_context(document_id, celery_task_id=task_id)
