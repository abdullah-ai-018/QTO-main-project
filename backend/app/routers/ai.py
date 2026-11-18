from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_project, get_sheet
from app.models import AiRun, Classification, Project, Sheet, TakeoffItem, User
from app.schemas import (
    AiRunOut,
    DetectBatchIn,
    ApplyClassificationsIn,
    ApplySheetInfoIn,
    ClassificationOut,
    DrywallTypesOut,
    ExtractIn,
    SheetInfoRunIn,
    SheetOut,
)
from app.services.takeoff.geometry import compute_quantity
from app.services.ai.drywall_types import decide as decide_drywall
from app.services.ai.llm import AIError, ai_enabled
from app.worker import detect_task, run_ai_job_task

router = APIRouter(tags=["ai"])
ACTIVE = ("queued", "running")
# A job "running" this long without an update lost its worker (crash, restart, out of memory). One still
# "queued" this long never reached one (worker down, queue cleared). A 500-sheet batch finishes well inside.
STUCK_RUNNING = timedelta(minutes=30)
STUCK_QUEUED = timedelta(hours=6)


def clear_stuck(db: Session, project_id: str) -> int:
    """Mark this project's stuck jobs failed, so they stop blocking a fresh run of the same task and stop
    showing as in progress. Done on demand, where a stuck job would get in the way: no scheduler needed."""
    now = datetime.now(timezone.utc)
    n = (db.query(AiRun).filter(AiRun.project_id == project_id, or_(
        and_(AiRun.status == "running", AiRun.updated_at < now - STUCK_RUNNING),
        and_(AiRun.status == "queued", AiRun.created_at < now - STUCK_QUEUED)))
        .update({AiRun.status: "failed",
                 AiRun.error: "Stopped: the worker never finished this job (restarted or crashed). Run it again."},
                synchronize_session=False))
    if n:
        db.commit()
    return n


def _require_ai():
    if not ai_enabled():
        raise HTTPException(503, "AI is not set up. Add ANTHROPIC_API_KEY to the .env file and restart.")


def _get_run(db: Session, run_id: str, user: User) -> AiRun:
    run = db.get(AiRun, run_id)
    if not run:
        raise HTTPException(404, "AI run not found")
    get_project(db, run.project_id, user)
    return run


def spent_today(db: Session, org_id: str) -> float:
    """USD this company's AI runs cost since 00:00 UTC (runs with an unknown cost count as 0)."""
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    total = (db.query(func.coalesce(func.sum(AiRun.cost_usd), 0.0)).join(Project, Project.id == AiRun.project_id)
             .filter(Project.org_id == org_id, AiRun.created_at >= start).scalar())
    return float(total or 0.0)


def enqueue(db: Session, runs: list[AiRun], user: User):
    """Queue AI jobs for the worker, unless that would pass the daily budget or repeat a job in progress."""
    budget = settings.ai_daily_budget_usd
    if budget > 0:
        spent = spent_today(db, user.org_id)
        if spent >= budget:
            raise HTTPException(402, f"Today's AI budget of ${budget:,.2f} is used up (${spent:,.2f} spent). "
                                     "It resets at 00:00 UTC, or raise AI_DAILY_BUDGET_USD.")
    for pid in {r.project_id for r in runs}:
        clear_stuck(db, pid)
    busy = {(sid, kind) for sid, kind in db.query(AiRun.sheet_id, AiRun.kind).filter(
        AiRun.sheet_id.in_([r.sheet_id for r in runs]), AiRun.status.in_(ACTIVE))}
    repeats = [r for r in runs if (r.sheet_id, r.kind) in busy]
    if repeats:
        raise HTTPException(409, f"This task is already running on {len(repeats)} of the chosen sheet"
                                 f"{'s' if len(repeats) > 1 else ''}. Wait for it to finish.")
    db.add_all(runs)
    db.commit()
    for r in runs:
        run_ai_job_task.delay(r.id)


@router.get("/ai/status")
def ai_status(user: User = Depends(get_current_user)):
    from app.services.ai.wall_ai import escalation_model, providers

    return {"enabled": ai_enabled(), "model": "mock" if settings.ai_mock else settings.claude_model,
            "effort": settings.claude_effort, "wall_check": providers(), "wall_check_escalation": escalation_model(),
            "gemini_model": settings.gemini_model if "gemini" in providers() else None}


@router.post("/projects/{project_id}/ai/sheet-info", response_model=list[AiRunOut], status_code=201)
def read_title_blocks(project_id: str, body: SheetInfoRunIn, db: Session = Depends(get_db),
                      user: User = Depends(require_editor)):
    _require_ai()
    get_project(db, project_id, user)
    q = db.query(Sheet).filter(Sheet.project_id == project_id)
    if body.sheet_ids is not None:
        q = q.filter(Sheet.id.in_(body.sheet_ids))
    sheets = q.order_by(Sheet.sort_order).all()
    if body.only_new:
        done = {r.sheet_id for r in db.query(AiRun.sheet_id).filter(
            AiRun.project_id == project_id, AiRun.kind == "sheet_info",
            AiRun.status.in_(["queued", "running", "done", "applied"]))}
        sheets = [s for s in sheets if s.id not in done]
    if len(sheets) > settings.ai_max_sheets_per_request:
        raise HTTPException(400, f"Pick at most {settings.ai_max_sheets_per_request} sheets at a time")
    runs = [AiRun(project_id=project_id, sheet_id=s.id, kind="sheet_info", created_by=user.id) for s in sheets]
    enqueue(db, runs, user)
    return runs


@router.post("/sheets/{sheet_id}/ai/extract", response_model=AiRunOut, status_code=201)
def extract_region(sheet_id: str, body: ExtractIn, db: Session = Depends(get_db),
                   user: User = Depends(require_editor)):
    _require_ai()
    s = get_sheet(db, sheet_id, user)
    run = AiRun(project_id=s.project_id, sheet_id=s.id, kind=body.kind, rect=body.rect, created_by=user.id)
    enqueue(db, [run], user)
    return run


@router.get("/projects/{project_id}/ai/runs", response_model=list[AiRunOut])
def list_runs(project_id: str, kind: str | None = None, sheet_id: str | None = None,
              db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_project(db, project_id, user)
    clear_stuck(db, project_id)
    q = db.query(AiRun).filter(AiRun.project_id == project_id)
    if kind:
        q = q.filter(AiRun.kind == kind)
    if sheet_id:
        q = q.filter(AiRun.sheet_id == sheet_id)
    return q.order_by(AiRun.created_at.desc()).limit(500).all()


@router.get("/ai/runs/{run_id}", response_model=AiRunOut)
def read_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    run = _get_run(db, run_id, user)
    if run.status in ACTIVE and clear_stuck(db, run.project_id):
        db.refresh(run)
    return run


@router.post("/ai/runs/{run_id}/dismiss", response_model=AiRunOut)
def dismiss_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """The reviewer discarded these results: stop offering them for review."""
    run = _get_run(db, run_id, user)
    if run.status != "done":
        raise HTTPException(400, "Only finished, unapplied results can be discarded")
    run.status = "dismissed"
    db.commit()
    return run


@router.post("/ai/runs/{run_id}/retry", response_model=AiRunOut)
def retry_run(run_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    _require_ai()
    run = _get_run(db, run_id, user)
    if run.status != "failed":
        raise HTTPException(400, "Only failed runs can be retried")
    run.status = "queued"
    db.commit()
    run_ai_job_task.delay(run.id)
    return run


@router.post("/ai/runs/{run_id}/apply-sheet-info", response_model=SheetOut)
def apply_sheet_info(run_id: str, body: ApplySheetInfoIn, db: Session = Depends(get_db),
                     user: User = Depends(require_editor)):
    run = _get_run(db, run_id, user)
    if run.kind != "sheet_info" or run.status not in ("done", "applied"):
        raise HTTPException(400, "This run has no sheet info to apply")
    s = db.get(Sheet, run.sheet_id)
    p = (run.result or {}).get("proposal", {})
    if "number" in body.fields and p.get("number"):
        s.number = p["number"]
    if "title" in body.fields and p.get("title"):
        s.title = p["title"]
    if "type" in body.fields:
        s.discipline, s.sheet_type = p.get("discipline"), p.get("sheet_type")
    # Never overwrite a scale the user calibrated or picked by hand.
    if "scale" in body.fields and p.get("pixels_per_foot") and s.scale_source not in ("calibrated", "preset"):
        if s.pixels_per_foot != p["pixels_per_foot"]:
            s.pixels_per_foot = p["pixels_per_foot"]
            for it in db.query(TakeoffItem).filter(TakeoffItem.sheet_id == s.id):
                it.quantity = compute_quantity(it.kind, it.points, s.pixels_per_foot, it.holes)
        s.scale_text, s.scale_source = p.get("scale_text"), "ai"
    run.status = "applied"
    db.commit()
    return s


@router.post("/ai/runs/{run_id}/apply-classifications", response_model=list[ClassificationOut], status_code=201)
def apply_classifications(run_id: str, body: ApplyClassificationsIn, db: Session = Depends(get_db),
                          user: User = Depends(require_editor)):
    """Create the conditions the user kept (and possibly edited) from an AI proposal."""
    run = _get_run(db, run_id, user)
    if run.kind not in ("wall_types", "door_schedule") or run.status not in ("done", "applied"):
        raise HTTPException(400, "This run has nothing to apply")
    project_classes = {c.id for c in db.query(Classification.id).filter(Classification.project_id == run.project_id)}
    order = len(project_classes)
    created = []
    for i, item in enumerate(body.items):
        data = item.model_dump()
        if data.get("deduct_from_id") and data["deduct_from_id"] not in project_classes:
            data["deduct_from_id"] = None
        c = Classification(project_id=run.project_id, sort_order=order + i, **data)
        db.add(c)
        created.append(c)
    run.status = "applied"
    db.commit()
    if run.kind == "wall_types" and drywall_decider_ready():
        # New legend types: decide their drywall scope now. A failure here must not undo the apply;
        # the estimator can run the decision again from the wall type table.
        try:
            decide_drywall(db.query(Classification).filter(Classification.project_id == run.project_id).all(),
                           user.email)
            db.commit()
        except AIError:
            db.rollback()
    return created


def drywall_decider_ready() -> bool:
    return settings.ai_mock or bool(settings.typesafe_api_key)


@router.post("/projects/{project_id}/ai/drywall-types", response_model=DrywallTypesOut)
def drywall_types(project_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    """Jev reads each wall type's legend line and decides if it is drywall (probability above 85%).
    Types decided by hand are left alone."""
    get_project(db, project_id, user)
    if not drywall_decider_ready():
        raise HTTPException(503, "Jev is not set up. Add TYPESAFE_API_KEY to .env.")
    types = (db.query(Classification).filter(Classification.project_id == project_id)
             .order_by(Classification.sort_order, Classification.created_at).all())
    if not any(c.kind == "linear" for c in types):
        raise HTTPException(400, "Add wall types first (read the legend, or add them by hand).")
    try:
        summary = decide_drywall(types, user.email)
    except AIError as e:
        db.rollback()
        raise HTTPException(502, str(e))
    db.commit()
    return {**summary, "classifications": types}


@router.post("/projects/{project_id}/detect-batch", response_model=list[AiRunOut], status_code=201)
def detect_batch(project_id: str, body: DetectBatchIn, db: Session = Depends(get_db),
                 user: User = Depends(require_editor)):
    """Queue walls / rooms / doors detection on many sheets for the worker. Returns at once; poll the runs.
    No AI is called, so the daily budget does not apply. A task already queued or running on a sheet is
    skipped rather than queued twice."""
    from app.services.detection.runs import KINDS

    get_project(db, project_id, user)
    sheets = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.id.in_(body.sheet_ids)).all()
    if len(sheets) != len(set(body.sheet_ids)):
        raise HTTPException(404, "Some of these sheets are not in this project")
    if any(not s.pixels_per_foot for s in sheets):
        raise HTTPException(400, "Every sheet needs a scale first")
    kinds = [KINDS[k] for k in dict.fromkeys(body.kinds)]
    clear_stuck(db, project_id)
    busy = {(sid, kind) for sid, kind in db.query(AiRun.sheet_id, AiRun.kind).filter(
        AiRun.sheet_id.in_(body.sheet_ids), AiRun.kind.in_(kinds), AiRun.status.in_(ACTIVE))}
    runs = [AiRun(project_id=project_id, sheet_id=s.id, kind=k, created_by=user.id)
            for s in sheets for k in kinds if (s.id, k) not in busy]
    db.add_all(runs)
    db.commit()
    for r in runs:
        detect_task.delay(r.id)
    return runs


@router.get("/projects/{project_id}/detect-status")
def detect_status(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The newest walls / rooms / doors run per sheet, small enough to poll: status, how much was found."""
    from app.services.detection.runs import KINDS

    get_project(db, project_id, user)
    clear_stuck(db, project_id)
    runs = (db.query(AiRun).filter(AiRun.project_id == project_id, AiRun.kind.in_(KINDS.values()))
            .order_by(AiRun.created_at.desc()).limit(2000).all())
    out, seen = [], set()
    for r in runs:
        if (r.sheet_id, r.kind) in seen:
            continue
        seen.add((r.sheet_id, r.kind))
        res = r.result or {}
        found = res.get("walls") or res.get("rooms") or res.get("doors") or []
        out.append({"sheet_id": r.sheet_id, "kind": r.kind, "run_id": r.id, "status": r.status, "error": r.error,
                    "count": len(found), "lf": round(sum(w.get("length_ft", 0) for w in res.get("walls") or []), 1),
                    "created_at": r.created_at})
    return out
