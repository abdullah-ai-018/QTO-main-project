"""Shared orchestrator for independent, persisted trade-specific plan processing pipelines.

Strictly respects module boundaries: communicates with trades only via `app.trades.registry` and `TradeModule`.
Shared PDF processing (render, page text, title block, OCR) runs ONCE per uploaded PDF; each selected trade then
executes its own persisted pipeline stages with isolated status, warnings, error recovery, and retry support.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import db as db_module
from app.core.db import SessionLocal

_ORIG_SESSION_LOCAL = SessionLocal


def _session_factory():
    return SessionLocal if SessionLocal is not _ORIG_SESSION_LOCAL else db_module.SessionLocal
from app.core.limits import release_task_lock, task_lock
from app.models import PlanFile, Project, TradeProcessingJob

log = logging.getLogger(__name__)

VALID_STATES = ("queued", "running", "completed", "warning", "failed")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def default_stages(module, *, initial_state: str = "queued", message: str = "Waiting for shared document processing") -> list[dict[str, Any]]:
    return [
        {
            "key": key,
            "label": label,
            "state": initial_state,
            "message": message,
            "error": None,
            "updated_at": None,
        }
        for key, label in (getattr(module, "trade_pipeline_stages", ()) or ())
    ]


class StageRunner:
    """Tracks real per-stage progress, identified sheets, and warnings in `TradeProcessingJob`."""

    def __init__(self, db: Session, job: TradeProcessingJob, *, retry_failed_only: bool = False):
        self.db = db
        self.job = job
        self.retry_failed_only = retry_failed_only
        self._stages: list[dict[str, Any]] = [dict(s) for s in (job.stages or [])]
        self._idx: dict[str, int] = {s["key"]: i for i, s in enumerate(self._stages)}
        self.identified_sheets: list[dict[str, Any]] = list(job.identified_sheets or [])
        self.warnings: list[str] = list(job.warnings or [])

    def should_skip(self, key: str) -> bool:
        if not self.retry_failed_only:
            return False
        i = self._idx.get(key)
        if i is None:
            return False
        return self._stages[i].get("state") == "completed"

    def _sync(self) -> None:
        self.job.stages = [dict(s) for s in self._stages]
        self.job.identified_sheets = list(self.identified_sheets)
        # Preserve insertion order without duplicates
        seen: set[str] = set()
        deduped: list[str] = []
        for w in self.warnings:
            if w and w not in seen:
                seen.add(w)
                deduped.append(w)
        self.job.warnings = deduped
        self.db.add(self.job)
        self.db.commit()

    def start(self, key: str, message: str = "") -> None:
        i = self._idx.get(key)
        if i is not None:
            self._stages[i]["state"] = "running"
            self._stages[i]["message"] = message or f"{self._stages[i]['label']}…"
            self._stages[i]["error"] = None
            self._stages[i]["updated_at"] = _now_iso()
        self.job.current_stage = key
        self.job.status = "running"
        self.job.error = None
        self._sync()

    def complete(self, key: str, message: str = "", *, state: str = "completed") -> None:
        st = state if state in ("completed", "warning") else "completed"
        i = self._idx.get(key)
        if i is not None:
            self._stages[i]["state"] = st
            self._stages[i]["message"] = message or "Completed"
            self._stages[i]["error"] = None
            self._stages[i]["updated_at"] = _now_iso()
        if st == "warning" and message:
            self.warnings.append(message)
        self._sync()

    def fail(self, key: str, error: str) -> None:
        err = (error or "Stage failed")[:1000]
        i = self._idx.get(key)
        if i is not None:
            self._stages[i]["state"] = "failed"
            self._stages[i]["message"] = err
            self._stages[i]["error"] = err
            self._stages[i]["updated_at"] = _now_iso()
        self.job.error = err
        self._sync()

    def set_identified_sheets(self, sheets: list[dict[str, Any]]) -> None:
        self.identified_sheets = list(sheets)

    def add_warning(self, warning: str) -> None:
        if warning:
            self.warnings.append(warning)


def ensure_jobs_for_file(db: Session, plan: PlanFile, project: Project | None = None) -> list[TradeProcessingJob]:
    """Idempotently ensure one `TradeProcessingJob` row exists per selected trade for `plan`."""
    from app.trades import registry

    proj = project or db.get(Project, plan.project_id)
    if proj is None:
        return []
    modules = registry.of_project(proj)
    existing = {
        row.trade: row
        for row in db.query(TradeProcessingJob).filter(TradeProcessingJob.file_id == plan.id).all()
    }
    created: list[TradeProcessingJob] = []
    for mod in modules:
        if not getattr(mod, "trade_pipeline_stages", ()):
            continue
        if mod.key in existing:
            created.append(existing[mod.key])
            continue
        row = TradeProcessingJob(
            project_id=proj.id,
            file_id=plan.id,
            trade=mod.key,
            status="queued",
            current_stage=mod.trade_pipeline_stages[0][0],
            stages=default_stages(mod),
            identified_sheets=[],
            warnings=[],
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
            existing[mod.key] = row
            created.append(row)
        except IntegrityError:
            again = (
                db.query(TradeProcessingJob)
                .filter(TradeProcessingJob.file_id == plan.id, TradeProcessingJob.trade == mod.key)
                .one()
            )
            created.append(again)
    db.commit()
    return created


def _ocr_waiting_count(db: Session, file_id: str) -> int:
    from app.services.documents.ocr_fallback import waiting_counts

    return waiting_counts(db, [file_id]).get(file_id, 0)


def dispatch_trades_after_ocr(db: Session, file_id: str) -> list[str]:
    """Dispatch any queued trade jobs (such as Roofing) once shared scanned OCR for `file_id` has settled."""
    if _ocr_waiting_count(db, file_id) > 0:
        return []
    plan = db.get(PlanFile, file_id)
    if not plan or plan.archived_at is not None or plan.status != "ready":
        return []
    queued_trades = {
        row.trade
        for row in db.query(TradeProcessingJob)
        .filter(TradeProcessingJob.file_id == file_id, TradeProcessingJob.status == "queued")
        .all()
    }
    if not queued_trades:
        return []
    return dispatch_trade_processing(file_id, getattr(plan, "uploaded_by", None), only_trades=queued_trades)


def dispatch_trade_processing(file_id: str, created_by: str | None = None, *, only_trades: set[str] | None = None) -> list[str]:
    """Create persisted jobs for selected trades and enqueue one independent Celery task per trade."""
    from app.worker import process_file_task, process_trade_file_task

    dispatched: list[str] = []
    ocr_waiting = 0
    with _session_factory()() as db:
        plan = db.get(PlanFile, file_id)
        if not plan or plan.archived_at is not None or plan.status != "ready":
            return []
        project = db.get(Project, plan.project_id)
        if not project:
            return []
        jobs = ensure_jobs_for_file(db, plan, project)
        ocr_waiting = _ocr_waiting_count(db, plan.id)
        if ocr_waiting > 0:
            changed = False
            for job in jobs:
                if job.trade == "roofing" and job.status == "queued" and job.stages:
                    stages = [dict(s) for s in job.stages]
                    stages[0]["message"] = f"Waiting for shared OCR to finish ({ocr_waiting} page(s) remaining)…"
                    job.stages = stages
                    changed = True
            if changed:
                db.commit()

    in_celery_worker = bool(getattr(process_file_task.request, "id", None))
    delay_is_patched = getattr(process_trade_file_task.delay, "__qualname__", "") != "Task.delay"
    for job in jobs:
        if only_trades is not None and job.trade not in only_trades:
            continue
        if job.trade == "roofing" and ocr_waiting > 0:
            # Shared scanned-page OCR must complete before Roofing sheet classification finalizes.
            continue
        if not in_celery_worker and not delay_is_patched:
            execute_trade_job(file_id, job.trade, created_by, retry_failed_only=False)
            dispatched.append(job.trade)
            continue
        try:
            process_trade_file_task.delay(file_id, job.trade, created_by, False)
            dispatched.append(job.trade)
        except (BrokerError, OSError) as exc:
            log.warning("Could not dispatch trade %s processing for PDF %s: %s", job.trade, file_id, exc)
            with _session_factory()() as db:
                row = (
                    db.query(TradeProcessingJob)
                    .filter(TradeProcessingJob.file_id == file_id, TradeProcessingJob.trade == job.trade)
                    .first()
                )
                if row and row.status in ("queued", "running"):
                    row.status = "failed"
                    row.error = "Trade worker could not be reached. Click Retry to run again."
                    stages = [dict(s) for s in (row.stages or [])]
                    if stages:
                        stages[0]["state"] = "failed"
                        stages[0]["message"] = row.error
                        stages[0]["error"] = row.error
                    row.stages = stages
                    db.commit()
    return dispatched


def execute_trade_job(file_id: str, trade: str, created_by: str | None = None, *, retry_failed_only: bool = False) -> dict[str, Any]:
    """Execute one trade's persisted pipeline stages inside a Redis lock (idempotent & isolated per trade)."""
    from app.trades import registry

    lock_key = f"trade_process:{file_id}:{trade}"
    token = task_lock(lock_key, 1800)
    if token is None:
        log.info("Trade %s processing already running for PDF %s; skipping duplicate", trade, file_id)
        return {"status": "duplicate_skipped", "trade": trade}

    try:
        with _session_factory()() as db:
            plan = db.get(PlanFile, file_id)
            if not plan or plan.archived_at is not None:
                return {"status": "skipped", "trade": trade}
            project = db.get(Project, plan.project_id)
            if not project:
                return {"status": "skipped", "trade": trade}
            mod = registry.get(trade)
            if mod is None or mod not in registry.of_project(project) or mod.run_trade_pipeline is None:
                return {"status": "unselected", "trade": trade}

            ensure_jobs_for_file(db, plan, project)
            job = (
                db.query(TradeProcessingJob)
                .filter(TradeProcessingJob.file_id == file_id, TradeProcessingJob.trade == trade)
                .one()
            )
            if not retry_failed_only and job.status in ("completed", "warning"):
                return {"status": job.status, "trade": trade, "already_done": True}
            if trade == "roofing" and not retry_failed_only:
                waiting_ocr = _ocr_waiting_count(db, file_id)
                if waiting_ocr > 0:
                    job.status = "queued"
                    if job.stages:
                        stages = [dict(s) for s in job.stages]
                        stages[0]["message"] = f"Waiting for shared OCR to finish ({waiting_ocr} page(s) remaining)…"
                        job.stages = stages
                    db.commit()
                    return {"status": "waiting_for_ocr", "trade": trade, "waiting": waiting_ocr}

            if not job.stages:
                job.stages = default_stages(mod)
            elif retry_failed_only:
                # Reset failed/queued/running stages back to queued while preserving already completed ones
                reset_stages = []
                for s in job.stages:
                    sd = dict(s)
                    if sd.get("state") != "completed":
                        sd["state"] = "queued"
                        sd["error"] = None
                        sd["message"] = "Queued for retry"
                    reset_stages.append(sd)
                job.stages = reset_stages
            else:
                job.stages = default_stages(mod)
                job.warnings = []

            job.status = "running"
            job.error = None
            job.attempts = (job.attempts or 0) + 1
            job.started_at = _now()
            job.completed_at = None
            db.commit()

            runner = StageRunner(db, job, retry_failed_only=retry_failed_only)
            try:
                mod.run_trade_pipeline(db, plan, project, created_by, runner)
            except Exception as exc:  # noqa: BLE001 - isolate failure to this trade ONLY
                db.rollback()
                log.exception("Trade %s processing failed on PDF %s", trade, file_id)
                job = (
                    db.query(TradeProcessingJob)
                    .filter(TradeProcessingJob.file_id == file_id, TradeProcessingJob.trade == trade)
                    .one()
                )
                err_msg = str(exc)[:1000] or type(exc).__name__
                stages = [dict(s) for s in (job.stages or [])]
                failed_key = job.current_stage
                hit = False
                for s in stages:
                    if failed_key and s["key"] == failed_key:
                        s["state"] = "failed"
                        s["message"] = err_msg
                        s["error"] = err_msg
                        s["updated_at"] = _now_iso()
                        hit = True
                        break
                if not hit and stages:
                    for s in stages:
                        if s.get("state") in ("running", "queued"):
                            s["state"] = "failed"
                            s["message"] = err_msg
                            s["error"] = err_msg
                            s["updated_at"] = _now_iso()
                            break
                job.stages = stages
                job.status = "failed"
                job.error = err_msg
                job.completed_at = _now()
                db.commit()
                return {"status": "failed", "trade": trade, "error": err_msg}

            # Recompute final job status cleanly from stage outcomes
            db.refresh(job)
            stages = list(job.stages or [])
            if any(s.get("state") == "failed" for s in stages):
                job.status = "failed"
                if not job.error:
                    first_err = next((s.get("error") or s.get("message") for s in stages if s.get("state") == "failed"), "Stage failed")
                    job.error = str(first_err)[:1000]
            elif any(s.get("state") == "warning" for s in stages) or job.warnings:
                job.status = "warning"
            else:
                job.status = "completed"
            job.current_stage = None
            job.completed_at = _now()
            db.commit()
            return {"status": job.status, "trade": trade, "identified_sheets": len(job.identified_sheets or [])}
    finally:
        release_task_lock(lock_key, token)


def retry_trade_job(db: Session, plan: PlanFile, trade: str, user_id: str | None) -> TradeProcessingJob:
    """Queue a retry for a single failed/incomplete trade without re-running shared PDF render or other trades."""
    from fastapi import HTTPException

    from app.trades import registry
    from app.worker import process_trade_file_task

    if plan.status != "ready":
        raise HTTPException(409, "Wait for shared PDF rendering to finish before retrying a trade.")
    project = db.get(Project, plan.project_id)
    mod = registry.get(trade)
    if not project or not mod or mod not in registry.of_project(project):
        raise HTTPException(404, f"Trade '{trade}' is not enabled on this project.")

    ensure_jobs_for_file(db, plan, project)
    job = (
        db.query(TradeProcessingJob)
        .filter(TradeProcessingJob.file_id == plan.id, TradeProcessingJob.trade == trade)
        .one()
    )
    was_failed = job.status == "failed" and any(s.get("state") == "failed" for s in (job.stages or []))
    reset_stages = []
    for s in (job.stages or default_stages(mod)):
        sd = dict(s)
        if not was_failed or sd.get("state") != "completed":
            sd["state"] = "queued"
            sd["error"] = None
            sd["message"] = "Queued for retry"
        reset_stages.append(sd)
    job.stages = reset_stages
    job.status = "queued"
    job.error = None
    job.warnings = []
    job.completed_at = None
    db.commit()

    try:
        process_trade_file_task.delay(plan.id, trade, user_id, was_failed)
    except (BrokerError, OSError) as exc:
        job.status = "failed"
        job.error = "Trade worker could not be reached. Please try again."
        db.commit()
        raise HTTPException(503, job.error) from exc
    return job


def build_file_trade_pipelines(
    db: Session,
    project: Project | None,
    plan: PlanFile,
    *,
    shared_done: bool,
    render_failed: bool,
    overdue: bool,
) -> list[dict[str, Any]]:
    """Return structured per-trade pipeline state for one PDF, using persisted `TradeProcessingJob` rows."""
    from app.trades import registry

    if project is None:
        return []
    modules = registry.of_project(project)
    jobs_by_trade = {
        row.trade: row
        for row in db.query(TradeProcessingJob).filter(TradeProcessingJob.file_id == plan.id).all()
    }

    pipelines: list[dict[str, Any]] = []
    ocr_waiting = _ocr_waiting_count(db, plan.id)
    for mod in modules:
        if not getattr(mod, "trade_pipeline_stages", ()):
            continue
        job = jobs_by_trade.get(mod.key)
        if render_failed:
            stages = default_stages(mod, initial_state="failed", message="Not run: the PDF could not be read.")
            pipelines.append({
                "trade": mod.key,
                "label": mod.label,
                "status": "failed",
                "ready_to_open": False,
                "can_retry": False,
                "attempts": job.attempts if job else 0,
                "error": "Shared PDF rendering failed.",
                "warnings": [],
                "identified_sheets": [],
                "stages": stages,
            })
            continue

        if job is None:
            # Shared processing still running, or a legacy/seeded DB test where jobs were not created via worker
            if shared_done and overdue:
                stages = default_stages(mod, initial_state="failed", message=f"{mod.label} processing did not start.")
                status = "failed"
                err = f"{mod.label} processing did not start. Click Retry to run it."
                can_retry = True
            else:
                stages = default_stages(mod, initial_state="queued", message="Waiting for shared document processing")
                status = "queued"
                err = None
                can_retry = False
            pipelines.append({
                "trade": mod.key,
                "label": mod.label,
                "status": status,
                "ready_to_open": False,
                "can_retry": can_retry,
                "attempts": 0,
                "error": err,
                "warnings": [],
                "identified_sheets": [],
                "stages": stages,
            })
            continue

        stages = list(job.stages or default_stages(mod))
        st = job.status if job.status in VALID_STATES else "queued"
        waiting_ocr_here = bool(mod.key == "roofing" and st == "queued" and ocr_waiting > 0)
        # Detect stale worker lock/overdue queued job (do not mark failed while shared OCR is actively running)
        if st in ("queued", "running") and shared_done and overdue and not job.started_at and not waiting_ocr_here:
            st = "failed"
            err = f"{mod.label} processing stalled before starting. Click Retry."
        else:
            err = job.error
        ready = bool(shared_done and st in ("completed", "warning"))
        pipelines.append({
            "trade": mod.key,
            "label": mod.label,
            "status": st,
            "ready_to_open": ready,
            "can_retry": st in ("failed", "warning") or (st == "queued" and shared_done and overdue and not waiting_ocr_here),
            "attempts": job.attempts or 0,
            "error": err,
            "warnings": list(job.warnings or []),
            "identified_sheets": list(job.identified_sheets or []),
            "stages": stages,
        })
    return pipelines


def aggregate_project_trades(project: Project | None, file_states: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Roll up per-file trade pipeline states into one project-level summary per selected trade."""
    from app.trades import registry

    if project is None:
        return []
    modules = registry.of_project(project)
    out: list[dict[str, Any]] = []
    for mod in modules:
        if not getattr(mod, "trade_pipeline_stages", ()):
            continue
        per_file = [
            (fs["file_id"], fs["filename"], tp)
            for fs in file_states
            for tp in fs.get("trade_pipelines", [])
            if tp["trade"] == mod.key
        ]
        if not per_file:
            out.append({
                "trade": mod.key,
                "label": mod.label,
                "status": "completed",
                "ready_to_open": True,
                "can_retry": False,
                "error": None,
                "warnings": [],
                "identified_sheets": [],
                "stages": default_stages(mod, initial_state="completed", message="No PDF uploaded yet."),
            })
            continue

        statuses = [tp["status"] for _, _, tp in per_file]
        if any(s == "running" for s in statuses):
            agg_status = "running"
        elif any(s == "queued" for s in statuses):
            agg_status = "queued"
        elif all(s == "failed" for s in statuses):
            agg_status = "failed"
        elif any(s == "failed" for s in statuses):
            agg_status = "failed"
        elif any(s == "warning" for s in statuses):
            agg_status = "warning"
        else:
            agg_status = "completed"

        all_sheets: list[dict[str, Any]] = []
        seen_sids: set[str] = set()
        for _, _, tp in per_file:
            for sh in tp.get("identified_sheets", []):
                sid = sh.get("sheet_id")
                if sid and sid not in seen_sids:
                    seen_sids.add(sid)
                    all_sheets.append(sh)

        warnings: list[str] = []
        for _, _, tp in per_file:
            for w in tp.get("warnings", []):
                if w not in warnings:
                    warnings.append(w)

        errors = [tp["error"] for _, _, tp in per_file if tp.get("error")]
        # Use latest file's stage list for project-level summary when 1 file, else merged status per stage key
        latest_tp = per_file[-1][2]
        out.append({
            "trade": mod.key,
            "label": mod.label,
            "status": agg_status,
            "ready_to_open": any(tp["ready_to_open"] for _, _, tp in per_file),
            "can_retry": any(tp["can_retry"] for _, _, tp in per_file),
            "error": errors[0] if errors else None,
            "warnings": warnings,
            "identified_sheets": all_sheets,
            "stages": latest_tp["stages"],
        })
    return out
