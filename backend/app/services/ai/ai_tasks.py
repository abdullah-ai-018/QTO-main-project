"""Execute queued AI jobs without repeating paid work on message redelivery."""

import logging

from celery.exceptions import SoftTimeLimitExceeded

from app.core.db import SessionLocal
from app.models import AiRun
from app.services.ai import llm, wall_workflow

logger = logging.getLogger(__name__)

RESUME = "resume"  # returned when the job ran out of its soft time limit and must be queued again
MAX_RESUMES = 4  # each resume gets a fresh time limit; a job that still does not finish is marked failed


def run_ai_job(run_id: str) -> str | None:
    """Run one wall job. Returns RESUME when the job hit its soft time limit and should continue in a new task: what was
    saved is kept, and the next task does only what is missing (see wall_workflow)."""
    with SessionLocal() as db:
        claimed = db.query(AiRun).filter(AiRun.id == run_id, AiRun.status == "queued").update(
            {AiRun.status: "running", AiRun.error: None}, synchronize_session=False,
        )
        if not claimed:
            return
        db.commit()

        run = db.get(AiRun, run_id)
        if run is None:
            return
        if run.kind not in wall_workflow.KINDS:
            run.status, run.error = "failed", "This workflow has been retired. Use the wall workflow instead."
            db.commit()
            return
        try:
            wall_workflow.execute(run, db)
            if run.status == "running":
                run.status = "done"
        except llm.AIError as exc:
            logger.warning("Wall AI run %s failed", run_id)
            run.status, run.error = "failed", str(exc)[:1000]
        except SoftTimeLimitExceeded:  # what was saved is kept; the job continues in a new task
            db.rollback()
            run = db.get(AiRun, run_id)
            resumes = int((run.result or {}).get("resumes", 0))
            logger.warning("Wall AI run %s reached its soft time limit (resume %s)", run_id, resumes + 1)
            if resumes < MAX_RESUMES:
                run.status, run.error = "queued", None
                run.result = {**(run.result or {}), "resumes": resumes + 1}
                db.commit()
                return RESUME
            run.status, run.error = "failed", "This job took longer than its time limit and was stopped. Run it again."
        except Exception as exc:
            db.rollback()
            logger.error("Wall AI run %s failed (%s)", run_id, type(exc).__name__)
            run.status, run.error = "failed", "The worker could not complete this wall workflow. Try again."
        db.commit()
    return None
