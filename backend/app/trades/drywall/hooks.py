"""What the drywall trade does after a PDF has been read: queue the wall catalog analysis (when the AI key is set)."""

import logging

log = logging.getLogger(__name__)


def start_uploaded_wall_catalog(file_id: str, created_by: str) -> None:
    from fastapi import HTTPException

    from app.core.db import SessionLocal
    from app.models import AiRun, PlanFile, Project, User
    from app.trades.drywall.ai.wall_workflow import CATALOG, configured, latest_run, now
    from app.trades.drywall.routers.walls import start_catalog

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
