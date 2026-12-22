"""Drywall's analysis costs money, so it is only started on a job that is bid on drywall."""

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Project

NOT_BID = "This job is not bid on drywall. Add drywall to the job's trades on the project page first."


def bid_on_drywall(db: Session, project_id: str) -> bool:
    from app.trades import registry

    project = db.get(Project, project_id)
    return project is None or any(m.key == "drywall" for m in registry.of_project(project))


def require_drywall(db: Session, project_id: str) -> None:
    if not bid_on_drywall(db, project_id):
        raise HTTPException(409, NOT_BID)
