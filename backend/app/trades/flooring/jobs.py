"""Run Takeoff as a background job. Reading a sheet with OCR and the zoomed check takes minutes, longer than a browser
request should wait, so the screen starts a job and asks how far it is. One ai_runs row per job (trade "flooring")."""

import logging
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.orm import Session

from app.models import AiRun, Sheet

log = logging.getLogger(__name__)

KIND = "flooring_takeoff"  # AiRun.kind is at most 20 characters
ACTIVE = ("queued", "running")
STALE = timedelta(minutes=30)  # the same age at which the reaper fails an unfinished run
FAILED = "The takeoff could not be finished. Please run it again."


def _stale(run: AiRun) -> bool:
    updated = run.updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - updated > STALE


def start(db: Session, sheet: Sheet, user_id: str, use_ai: bool, refresh: bool) -> str:
    """Queue a takeoff of this sheet and return its id. A takeoff of the sheet already under way is handed back."""
    from app.worker import trade_job_task

    if not (sheet.scale_verified and sheet.pixels_per_foot):
        raise HTTPException(409, "Verify this sheet's scale first: every area and length depends on it.")
    for run in db.query(AiRun).filter(AiRun.sheet_id == sheet.id, AiRun.kind == KIND, AiRun.status.in_(ACTIVE)):
        if not _stale(run):
            return run.id
    run = AiRun(project_id=sheet.project_id, sheet_id=sheet.id, file_id=sheet.file_id, kind=KIND, trade="flooring",
                status="queued", created_by=user_id, cost_usd=0.0,
                result={"use_ai": use_ai, "refresh": refresh, "step": "Waiting to start", "done": 0, "total": 0})
    db.add(run)
    db.commit()
    try:
        trade_job_task.delay("flooring", run.id)
    except (BrokerError, OSError) as exc:
        run.status, run.error = "failed", "The worker could not be reached."
        db.commit()
        raise HTTPException(503, "The takeoff could not be started. Please retry shortly.") from exc
    return run.id


def run_takeoff(run_id: str) -> None:
    """The worker's side. Claims the queued run, so a message delivered twice does the work once."""
    from app.core.db import SessionLocal
    from app.models import PlanFile, Project
    from app.trades.flooring.analyze import analyze

    with SessionLocal() as db:
        claimed = db.query(AiRun).filter(AiRun.id == run_id, AiRun.status == "queued").update(
            {"status": "running"}, synchronize_session=False)
        db.commit()
        if not claimed:
            return
        run = db.get(AiRun, run_id)
        asked = dict(run.result or {})

        def progress(done: int, total: int, step: str) -> None:
            with SessionLocal() as side:  # its own session: the analysis holds the other one
                row = side.get(AiRun, run_id)
                if row and row.status == "running":
                    row.result = {**asked, "step": step, "done": done, "total": total}
                    side.commit()

        try:
            sheet = db.get(Sheet, run.sheet_id)
            plan = db.get(PlanFile, sheet.file_id) if sheet else None
            project = db.get(Project, run.project_id)
            if sheet is None or plan is None or project is None:
                raise HTTPException(409, "This sheet is no longer available.")
            result = analyze(db, project.org_id, sheet, run.created_by, asked.get("use_ai", True),
                             asked.get("refresh", False), progress=progress)
            db.rollback()
            db.query(AiRun).filter(AiRun.id == run_id, AiRun.status == "running").update(
                {"status": "done", "result": result}, synchronize_session=False)
            db.commit()
        except HTTPException as exc:
            _fail(db, run_id, str(exc.detail))
        except BaseException:  # the time limit too: the screen must never wait for a job that has stopped
            _fail(db, run_id, FAILED)
            log.exception("Flooring takeoff %s failed", run_id)
            raise


def _fail(db: Session, run_id: str, why: str) -> None:
    db.rollback()
    db.query(AiRun).filter(AiRun.id == run_id, AiRun.status == "running").update(
        {"status": "failed", "error": why}, synchronize_session=False)
    db.commit()


def view(run: AiRun) -> dict:
    """What the screen is told: running (with the step), done (with the rooms) or failed (with why)."""
    kept = run.result or {}
    lost = run.status in ACTIVE and _stale(run)
    status = "failed" if lost or run.status not in (*ACTIVE, "done") else "done" if run.status == "done" else "running"
    return {"status": status, "step": "" if status != "running" else kept.get("step", ""),
            "done": kept.get("done", 0) if status == "running" else 0,
            "total": kept.get("total", 0) if status == "running" else 0,
            "result": kept if status == "done" else None,
            "error": (run.error or FAILED) if status == "failed" else ""}
