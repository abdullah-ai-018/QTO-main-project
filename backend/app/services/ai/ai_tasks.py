"""Execute queued AI jobs without repeating paid work on message redelivery."""

import logging

from celery.exceptions import SoftTimeLimitExceeded

from app.core.db import SessionLocal
from app.models import AiRun
from app.services.ai import llm, wall_workflow

logger = logging.getLogger(__name__)


def run_ai_job(run_id: str) -> None:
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
        except SoftTimeLimitExceeded:  # what was saved is kept; a new run does only what is missing
            db.rollback()
            logger.warning("Wall AI run %s stopped at its time limit", run_id)
            run.status, run.error = "failed", "This job took longer than its time limit and was stopped. Run it again."
        except Exception as exc:
            db.rollback()
            logger.error("Wall AI run %s failed (%s)", run_id, type(exc).__name__)
            run.status, run.error = "failed", "The worker could not complete this wall workflow. Try again."
        db.commit()
