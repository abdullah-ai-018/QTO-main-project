"""Shared queue, spending, and read-only AI run history."""
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_project
from app.models import AiRun, Project, User
from app.schemas import AiRunOut
from app.services.ai import spend_guard
from app.worker import run_ai_job_task

router = APIRouter(tags=["ai"])
logger = logging.getLogger(__name__)
ACTIVE = ("queued", "running")
STUCK_RUNNING = timedelta(minutes=30)
STUCK_QUEUED = timedelta(hours=6)


def clear_stuck(db: Session, project_id: str) -> int:
    """Release jobs that lost their worker or never reached one."""
    now = datetime.now(timezone.utc)
    return (db.query(AiRun).filter(AiRun.project_id == project_id, or_(
        and_(AiRun.status == "running", AiRun.updated_at < now - STUCK_RUNNING),
        and_(AiRun.status == "queued", AiRun.updated_at < now - STUCK_QUEUED)))
        .update({AiRun.status: "failed",
                 AiRun.error: "The worker did not finish this job. Run it again."},
                synchronize_session=False))


def spent_today(db: Session, org_id: str) -> float:
    """USD this company's AI runs cost since 00:00 UTC."""
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    total = (db.query(func.coalesce(func.sum(AiRun.cost_usd), 0.0)).join(Project, Project.id == AiRun.project_id)
             .filter(Project.org_id == org_id, AiRun.created_at >= start).scalar())
    return float(total or 0.0)


def enqueue(db: Session, runs: list[AiRun], user: User) -> None:
    """Persist AI jobs and reject concurrent jobs of the same kind for a sheet or PDF."""
    if not runs:
        return
    project_ids = {run.project_id for run in runs}
    for project_id in project_ids:
        get_project(db, project_id, user)

    db.query(Project.id).filter(Project.id.in_(project_ids)).order_by(Project.id).with_for_update().all()
    for project_id in project_ids:
        clear_stuck(db, project_id)
    budget = settings.ai_daily_budget_usd
    if budget > 0:
        spent = spent_today(db, user.org_id)
        if spent >= budget:
            raise HTTPException(402, f"Today's AI budget of ${budget:,.2f} is used up (${spent:,.2f} spent). "
                                     "It resets at 00:00 UTC.")
    spend_guard.check_http(db, user.org_id)  # the softer daily cap (never slows work that is already running)

    def scope(run: AiRun) -> tuple[str, str | None, str | None, str]:
        return run.project_id, run.sheet_id, None if run.sheet_id else run.file_id, run.kind

    scopes = {scope(run) for run in runs}
    active = db.query(AiRun).filter(AiRun.project_id.in_(project_ids),
                                    AiRun.kind.in_({run.kind for run in runs}), AiRun.status.in_(ACTIVE))
    if len(scopes) < len(runs) or any(scope(run) in scopes for run in active):
        raise HTTPException(409, "This task is already running on the selected sheet or PDF.")

    for run in runs:
        run.status = "queued"
        run.error = None
        run.updated_at = datetime.now(timezone.utc)
    db.add_all(runs)
    db.commit()
    for run in runs:
        try:
            run_ai_job_task.delay(run.id)
        except (BrokerError, OSError) as exc:
            logger.error("Could not dispatch AI run %s (%s)", run.id, type(exc).__name__)
            db.query(AiRun).filter(AiRun.id == run.id, AiRun.status == "queued").update(
                {AiRun.status: "failed", AiRun.error: "Could not reach the AI worker. Try again."},
                synchronize_session=False,
            )
            db.commit()
            db.refresh(run)


@router.get("/projects/{project_id}/ai/runs", response_model=list[AiRunOut])
def list_runs(project_id: str, kind: str | None = None, sheet_id: str | None = None,
              db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_project(db, project_id, user)
    if clear_stuck(db, project_id):
        db.commit()
    query = db.query(AiRun).filter(AiRun.project_id == project_id)
    if kind:
        query = query.filter(AiRun.kind == kind)
    if sheet_id:
        query = query.filter(AiRun.sheet_id == sheet_id)
    return query.order_by(AiRun.created_at.desc()).limit(500).all()


@router.get("/ai/runs/{run_id}", response_model=AiRunOut)
def read_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    run = db.get(AiRun, run_id)
    if not run:
        raise HTTPException(404, "AI run not found")
    get_project(db, run.project_id, user)
    if run.status in ACTIVE and clear_stuck(db, run.project_id):
        db.commit()
        db.refresh(run)
    return run
