from celery import Celery

from app.core.config import settings

celery_app = Celery("drywall", broker=settings.redis_url)
celery_app.conf.task_acks_late = True
celery_app.conf.worker_prefetch_multiplier = 1


@celery_app.task(name="process_file")
def process_file_task(file_id: str) -> None:
    from app.services.documents.pdf_processing import process_file

    process_file(file_id)


@celery_app.task(name="detect")
def detect_task(run_id: str) -> None:
    from app.services.detection.runs import detect_job

    detect_job(run_id)


@celery_app.task(name="run_ai_job")
def run_ai_job_task(run_id: str) -> None:
    from app.services.ai.ai_tasks import run_ai_job

    run_ai_job(run_id)
