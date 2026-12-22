import os
import shutil

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_project, project_trade
from app.models import DEFAULT_PROJECT_SETTINGS, PlanFile, Project, Sheet, User
from app.roofing_models import RoofDocument, RoofDocumentPage
from app.schemas import ProjectIn, ProjectOut, ProjectPatch

router = APIRouter(tags=["projects"])


def _out(p: Project, sheet_count: int = 0) -> ProjectOut:
    o = ProjectOut.model_validate(p)
    o.trade = project_trade(p)
    o.sheet_count = sheet_count
    return o


@router.get("/projects", response_model=list[ProjectOut])
def list_projects(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    mine = db.query(Project).filter(Project.org_id == user.org_id)
    projects = mine.order_by(Project.updated_at.desc()).all()
    ids = [p.id for p in projects]
    drywall_counts = dict(
        db.query(Sheet.project_id, func.count(Sheet.id))
        .filter(Sheet.project_id.in_(ids), Sheet.archived_at.is_(None))
        .group_by(Sheet.project_id)
        .all()
    ) if ids else {}
    roofing_counts = dict(
        db.query(RoofDocumentPage.project_id, func.count(RoofDocumentPage.id))
        .filter(RoofDocumentPage.project_id.in_(ids), RoofDocumentPage.archived_at.is_(None))
        .group_by(RoofDocumentPage.project_id)
        .all()
    ) if ids else {}
    return [
        _out(
            p,
            roofing_counts.get(p.id, 0) if project_trade(p) == "roofing" else drywall_counts.get(p.id, 0),
        )
        for p in projects
    ]


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(body: ProjectIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    p = Project(org_id=user.org_id, settings=dict(DEFAULT_PROJECT_SETTINGS), **body.model_dump())
    db.add(p)
    db.flush()
    db.commit()
    return _out(p)


@router.get("/projects/{project_id}", response_model=ProjectOut)
def read_project(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = get_project(db, project_id, user)
    if project_trade(p) == "roofing":
        count = db.query(RoofDocumentPage).filter(
            RoofDocumentPage.project_id == p.id, RoofDocumentPage.archived_at.is_(None)
        ).count()
    else:
        count = db.query(Sheet).filter(Sheet.project_id == p.id, Sheet.archived_at.is_(None)).count()
    return _out(p, count)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, body: ProjectPatch, db: Session = Depends(get_db),
                   user: User = Depends(require_editor)):
    p = get_project(db, project_id, user)
    data = body.model_dump(exclude_unset=True)
    if "trade" in data:
        next_trade = data["trade"]
        current_trade = project_trade(p)
        if next_trade and next_trade != current_trade:
            has_drywall = (
                db.query(PlanFile.id).filter(PlanFile.project_id == p.id).first() is not None
                or db.query(Sheet.id).filter(Sheet.project_id == p.id).first() is not None
            )
            has_roofing = (
                db.query(RoofDocument.id).filter(RoofDocument.project_id == p.id).first() is not None
                or db.query(RoofDocumentPage.id).filter(RoofDocumentPage.project_id == p.id).first() is not None
            )
            if has_drywall or has_roofing:
                raise HTTPException(
                    409,
                    f"Cannot switch project trade from '{current_trade}' to '{next_trade}' after documents have been uploaded or processed.",
                )
    if "settings" in data:
        merged = {**DEFAULT_PROJECT_SETTINGS, **(p.settings or {})}
        merged.update({k: v for k, v in data.pop("settings").items() if k in DEFAULT_PROJECT_SETTINGS})
        p.settings = merged
    for k, v in data.items():
        setattr(p, k, v)
    db.commit()
    if project_trade(p) == "roofing":
        count = db.query(RoofDocumentPage).filter(
            RoofDocumentPage.project_id == p.id, RoofDocumentPage.archived_at.is_(None)
        ).count()
    else:
        count = db.query(Sheet).filter(Sheet.project_id == p.id, Sheet.archived_at.is_(None)).count()
    return _out(p, count)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    from app.services.context.indexing import remember_context_deletion, request_context_cleanup

    p = get_project(db, project_id, user)
    remember_context_deletion(db, "project", project_id)
    db.delete(p)
    db.commit()
    request_context_cleanup()
    shutil.rmtree(os.path.join(settings.storage_dir, "projects", project_id), ignore_errors=True)
    return Response(status_code=204)
