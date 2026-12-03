import logging

from celery import Celery
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings

celery_app = Celery("drywall", broker=settings.redis_url)
celery_app.conf.task_acks_late = True
celery_app.conf.worker_prefetch_multiplier = 1
# Reading a PDF's text for the assistant can OCR pages for many minutes. It has its own queue, served by its own
# worker (see docker-compose.yml), so it never holds a slot that page rendering or wall analysis is waiting for.
INDEXING_QUEUE = "indexing"
INDEXING_TASKS = ("index_document_context", "embed_document_context", "purge_document_context", "retry_page_ocr")
# Reading an uploaded PDF (rendering its pages) has its own queue and worker (the renderer service). A busy wall analysis
# for another project, which waits on model answers, never holds up a new upload.
RENDER_QUEUE = "render"
RENDER_TASKS = ("process_file",)
celery_app.conf.task_routes = {
    **{name: {"queue": INDEXING_QUEUE} for name in INDEXING_TASKS},
    **{name: {"queue": RENDER_QUEUE} for name in RENDER_TASKS},
}
log = logging.getLogger(__name__)


@celery_app.task(name="process_file")
def process_file_task(file_id: str, created_by: str | None = None) -> None:
    from app.services.documents.pdf_processing import process_file

    process_file(file_id)
    try:
        if created_by is not None:
            _start_uploaded_wall_catalog(file_id, created_by)
    finally:
        if settings.context_database_url:
            try:
                index_document_context_task.delay(file_id)
            except (BrokerError, OSError):
                log.warning("Could not dispatch follow-up context indexing for PDF %s", file_id)


def _start_uploaded_wall_catalog(file_id: str, created_by: str) -> None:
    from fastapi import HTTPException

    from app.core.db import SessionLocal
    from app.models import PlanFile, Project, User
    from app.routers.walls import start_catalog
    from app.services.ai.wall_workflow import configured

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
            # A rendered upload stays usable and the estimator can start analysis later.
            log.warning("Could not auto-queue wall analysis for PDF %s (%s)", file_id, error.status_code)


@celery_app.task(name="run_ai_job")
def run_ai_job_task(run_id: str) -> None:
    from app.services.ai.ai_tasks import run_ai_job

    run_ai_job(run_id)


@celery_app.task(name="index_document_context", autoretry_for=(SQLAlchemyError,), retry_backoff=10,
                 retry_backoff_max=120, max_retries=5)
def index_document_context_task(file_id: str, retry_incomplete: bool = True) -> None:
    from app.services.context.indexing import index_saved_pdf, purge_deleted_context

    index_saved_pdf(file_id, retry_incomplete)
    purge_deleted_context()
    embed_document_task.delay(file_id)  # meaning search for the chatbot, once the page text is saved


@celery_app.task(name="embed_document_context")
def embed_document_task(file_id: str) -> None:
    from app.services.context.semantic import embed_saved_pdf

    embed_saved_pdf(file_id)


@celery_app.task(name="purge_document_context", autoretry_for=(SQLAlchemyError,), retry_backoff=10,
                 retry_backoff_max=120, max_retries=5)
def purge_document_context_task() -> None:
    from app.services.context.indexing import purge_deleted_context

    purge_deleted_context()


@celery_app.task(name="retry_page_ocr")
def retry_page_ocr_task(sheet_id: str) -> None:
    """Read one page again with OCR (asked for by the estimator from the page list). Never runs in a web request."""
    from app.core.db import SessionLocal
    from app.models import Sheet
    from app.services.documents.ocr_fallback import retry_page

    with SessionLocal() as db:
        sheet = db.get(Sheet, sheet_id)
        if sheet is not None:
            retry_page(db, sheet)
