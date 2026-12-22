"""Organization-scoped endpoints for the AI wall workflow and estimator decisions."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.db import get_db
from app.core.deps import get_file, get_project, get_sheet
from app.core.limits import rate_limit
from app.models import AiRun, PlanFile, Project, Sheet, User, WallInstance, WallPage
from app.routers.ai import clear_stuck, enqueue
from app.schemas import WallReviewIn
from app.trades.drywall.bid import require_drywall
from app.services.ai import wall_workflow as workflow
from app.services.documents.pdf_processing import require_processed

router = APIRouter(tags=["walls"])


def _lock_project(db: Session, project_id: str) -> None:
    db.query(Project.id).filter_by(id=project_id).with_for_update().one()


def _lock_sheet(db: Session, sheet: Sheet) -> Sheet:
    _lock_project(db, sheet.project_id)
    return db.query(Sheet).filter_by(id=sheet.id).populate_existing().with_for_update().one()


def _refresh_stalled(db: Session, project_id: str) -> None:
    if clear_stuck(db, project_id):
        db.commit()
        db.expire_all()


def _catalog_ready(db: Session, sheet: Sheet, *, marked_is_enough: bool = False) -> None:
    source = workflow.latest_run(db, file_id=sheet.file_id)
    page = db.get(WallPage, sheet.id)
    # An analysis that failed on other pages still leaves this page's marks open to the estimator's decisions.
    marked = bool(marked_is_enough and source and source.status == "failed" and page and page.detected_at)
    if not marked and (not source or source.status != "done"):
        raise HTTPException(409, "Finish wall information analysis on the project page first.")
    if not page or (page.classification or {}).get("kind") != workflow.FLOOR_PLAN:
        raise HTTPException(409, "Wall annotations are available on classified floor plans only.")
    if not workflow.catalog(db, sheet) and not page.detected_at:
        rows = workflow._sheet_rows(db, project_id=sheet.project_id, file_id=sheet.file_id).all()
        unreadable = next((page.catalog_warning for _, page in rows if page and page.catalog_warning
                           and "No wall tag rows could be read" in page.catalog_warning), None)
        if unreadable:
            raise HTTPException(409, f"Wall type information could not be read. Retry wall analysis first. {unreadable}")
        raise HTTPException(409, "No wall type definitions are available yet. Analyze the PDF's wall schedules before running takeoff.")


@router.get("/projects/{project_id}/wall-workflow")
def project_workflow(project_id: str, db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)):
    get_project(db, project_id, user)
    _refresh_stalled(db, project_id)
    plans = db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None)).order_by(PlanFile.created_at).all()
    return {"files": [workflow.file_state(db, plan) for plan in plans]}


def start_catalog(db: Session, plan: PlanFile, user: User) -> dict:
    require_drywall(db, plan.project_id)
    _refresh_stalled(db, plan.project_id)
    _lock_project(db, plan.project_id)
    prior = workflow.latest_run(db, file_id=plan.id)
    # A finished analysis runs again only for floor plans its tag search missed (nothing already read is paid again).
    if prior and (prior.status in workflow.ACTIVE
                  or prior.status == "done" and not workflow.unsearched_plans(db, plan)
                  and not workflow.unclassified_pages(db, plan)
                  and not workflow.catalog_retry_pages(db, plan)):
        return workflow.file_state(db, plan)
    if not workflow.configured("jev"):
        raise HTTPException(503, "Set TYPESAFE_API_KEY and turn off AI mock mode to analyze wall information.")
    if plan.status in workflow.RENDERING_FILE_STATUSES:
        # Not refused: the analysis of this PDF starts by itself as soon as its pages are read (see
        # worker._start_uploaded_wall_catalog). The state returned says what it is waiting for.
        return workflow.file_state(db, plan)
    if plan.status != "ready":
        raise HTTPException(409, plan.error or "This PDF could not be read, so it cannot be analyzed. Upload it again.")
    enqueue(db, [AiRun(project_id=plan.project_id, file_id=plan.id, kind=workflow.CATALOG,
                       result={"stage": (prior.result or {}).get("stage", "page_classification")
                               if prior else "page_classification"},
                       created_by=user.id, created_at=workflow.now())], user)
    db.expire_all()
    return workflow.file_state(db, plan)


@router.post("/files/{file_id}/wall-workflow", dependencies=[Depends(rate_limit("ai", "rate_ai_start_per_min"))])
def analyze_file(file_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    return start_catalog(db, get_file(db, file_id, user), user)


@router.get("/sheets/{sheet_id}/wall-workflow")
def read_workflow(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    sheet = get_sheet(db, sheet_id, user)
    _refresh_stalled(db, sheet.project_id)
    return workflow.sheet_state(db, sheet)


@router.post("/sheets/{sheet_id}/wall-workflow", dependencies=[Depends(rate_limit("ai", "rate_ai_start_per_min"))])
def run_workflow(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    sheet = get_sheet(db, sheet_id, user)
    require_drywall(db, sheet.project_id)
    require_processed(db, sheet)  # the floor-plan marking step starts only once the PDF's processing is done
    _refresh_stalled(db, sheet.project_id)
    sheet = _lock_sheet(db, sheet)
    _catalog_ready(db, sheet)
    prior = workflow.latest_run(db, sheet_id=sheet.id)
    if prior and prior.status in (*workflow.ACTIVE, "done"):
        return workflow.sheet_state(db, sheet)
    if prior and prior.status == "paused" and not workflow.scale_verified(sheet):
        workflow.check_saved_pdf_scale(db, sheet)
        if not workflow.scale_verified(sheet):
            db.commit()
            return workflow.sheet_state(db, sheet)
    if not workflow.configured("jev") and not db.get(WallPage, sheet.id).detected_at:
        raise HTTPException(503, "Set TYPESAFE_API_KEY and turn off AI mock mode to identify walls.")
    checkpoint = prior.result or {} if prior else {}
    kind = workflow.REVERIFY if prior and prior.kind == workflow.REVERIFY else workflow.WORKFLOW
    result = {"stage": checkpoint.get("stage", "wall_identification")}
    if checkpoint.get("rescan"):
        result.update(rescan=True, rescan_complete=bool(checkpoint.get("rescan_complete")))
    if kind == workflow.REVERIFY:
        result["wall_id"] = checkpoint["wall_id"]
    enqueue(db, [AiRun(project_id=sheet.project_id, file_id=sheet.file_id, sheet_id=sheet.id, kind=kind,
                       result=result, created_by=user.id, created_at=workflow.now())], user)
    db.expire_all()
    return workflow.sheet_state(db, sheet)


@router.post("/sheets/{sheet_id}/wall-workflow/rescan", dependencies=[Depends(rate_limit("ai", "rate_ai_start_per_min"))])
def rescan_workflow(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    sheet = get_sheet(db, sheet_id, user)
    require_drywall(db, sheet.project_id)
    _refresh_stalled(db, sheet.project_id)
    sheet = _lock_sheet(db, sheet)
    page = db.get(WallPage, sheet.id)
    if not page or (page.classification or {}).get("kind") != workflow.FLOOR_PLAN:
        if not workflow.scale_verified(sheet):
            raise HTTPException(409, "Verify this page's scale before running takeoff.")
        source = workflow.latest_run(db, file_id=sheet.file_id)
        if source and source.status in workflow.ACTIVE:
            return workflow.sheet_state(db, sheet)
        if not workflow.configured("jev"):
            raise HTTPException(503, "Configure Jev before rechecking this page's drawing type.")
        if page is None:
            page = WallPage(sheet_id=sheet.id)
            db.add(page)
        page.classification = None
        page.catalog_stage, page.catalog_error = "page_classification", None
        db.commit()
        # A verified scale is enough to request a fresh page-kind check. If the page is confirmed as a floor plan,
        # the existing catalog job finds its wall tags and the viewer's normal polling reports progress.
        start_catalog(db, db.get(PlanFile, sheet.file_id), user)
        db.expire_all()
        return workflow.sheet_state(db, sheet)
    _catalog_ready(db, sheet)
    prior = workflow.latest_run(db, sheet_id=sheet.id)
    # Only a run that is going on blocks a rescan. A plan with no sheet run yet (its tags were marked while the PDF was
    # processed), or one whose run failed or waits for a scale, can simply be searched again.
    if prior and prior.status in workflow.ACTIVE:
        raise HTTPException(409, "Finish the current wall run before rescanning this page.")
    if not workflow.scale_verified(sheet):
        raise HTTPException(409, "Verify this page's scale before rescanning.")
    if not workflow.configured("jev"):
        raise HTTPException(503, "Configure Jev before rescanning this page.")
    enqueue(db, [AiRun(project_id=sheet.project_id, file_id=sheet.file_id, sheet_id=sheet.id, kind=workflow.WORKFLOW,
                       result={"stage": "wall_identification", "rescan": True},
                       created_by=user.id, created_at=workflow.now())], user)
    db.expire_all()
    return workflow.sheet_state(db, sheet)


@router.post("/sheets/{sheet_id}/walls/{wall_id}/review", dependencies=[Depends(rate_limit("ai", "rate_ai_start_per_min"))])
def review_wall(sheet_id: str, wall_id: str, body: WallReviewIn, db: Session = Depends(get_db),
                user: User = Depends(require_editor)):
    sheet = get_sheet(db, sheet_id, user)
    require_drywall(db, sheet.project_id)
    _refresh_stalled(db, sheet.project_id)
    sheet = _lock_sheet(db, sheet)
    _catalog_ready(db, sheet, marked_is_enough=True)
    # Only a run that is going on blocks a decision. A plan whose tags were marked while the PDF was processed has no
    # sheet run at all, and its marks are shown, so the estimator can keep, remove or retype them.
    prior = workflow.latest_run(db, sheet_id=sheet.id)
    if prior and prior.status in workflow.ACTIVE:
        raise HTTPException(409, "Wait for the current wall workflow to finish.")
    wall = db.query(WallInstance).filter_by(id=wall_id, sheet_id=sheet.id).with_for_update().one_or_none()
    if not wall:
        raise HTTPException(404, "Wall not found on this sheet.")
    if not workflow.scale_verified(sheet):
        raise HTTPException(409, "Verify the page scale before reviewing its walls.")
    if body.action == "reverify" and not (prior and wall.annotation):
        raise HTTPException(409, "This wall has not been checked yet. Run the wall analysis on this page first.")
    note = body.note.strip()
    if body.action == "change_type":
        key = workflow.tag_key(body.tag)
        selected = next((entry for entry in workflow.catalog(db, sheet)
                         if workflow.tag_key(entry["tag"]) == key), None)
        if not selected:
            raise HTTPException(422, "Select one of the extracted project wall types.")
        previous = (wall.review_type or wall.wall_type or {}).get("tag")
        workflow.add_event(wall, user, body.action, tag=selected["tag"], previous_tag=previous, note=note,
                           previous_verification=wall.verification)
        wall.review_type, wall.review_status = selected, "pending"
        if wall.verification:  # a mark never checked stays unchecked, so a later page run still checks it
            wall.verification = {"status": "needs_review", "reason": "Estimator changed the wall type.",
                                 "issues": ["Reverify the updated type or keep the wall after manual review."],
                                 "confidence": None}
    elif body.action == "reverify":
        if not workflow.configured("claude"):
            raise HTTPException(503, "Configure ANTHROPIC_API_KEY before requesting reverification.")
        workflow.add_event(wall, user, "reverify_requested", tag=(wall.review_type or wall.wall_type or {}).get("tag"),
                           note=note, previous_verification=wall.verification)
        enqueue(db, [AiRun(project_id=sheet.project_id, file_id=sheet.file_id, sheet_id=sheet.id,
                           kind=workflow.REVERIFY, result={"stage": "claude_verification", "wall_id": wall.id},
                           created_by=user.id, created_at=workflow.now())], user)
    else:
        wall.review_status = "kept" if body.action == "keep" else "removed"
        workflow.add_event(wall, user, body.action, tag=(wall.review_type or wall.wall_type or {}).get("tag"), note=note)
    db.commit()
    db.expire_all()
    return workflow.sheet_state(db, sheet)
