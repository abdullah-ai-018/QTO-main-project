import os
import shutil

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import get_db
from app.core.deps import get_project
from app.models import DEFAULT_PROJECT_SETTINGS, Classification, Project, Sheet, User
from app.schemas import ProjectIn, ProjectOut, ProjectPatch

router = APIRouter(tags=["projects"])

DEFAULT_CLASSIFICATIONS = [
    dict(name='Wall A - 5/8" Type X both sides, 3-5/8" studs @16"', kind="linear", color="#2563eb",
         height_ft=10, sides=2, layers=1, board_length_ft=12, stud_spacing_in=16),
    dict(name='Wall B - 5/8" Type X one side (furring)', kind="linear", color="#16a34a",
         height_ft=10, sides=1, layers=1, board_length_ft=12, stud_spacing_in=16),
    dict(name='Wall C - 2 layers 5/8" Type X both sides (rated)', kind="linear", color="#dc2626",
         height_ft=12, sides=2, layers=2, board_length_ft=12, stud_spacing_in=16),
    dict(name="GWB Ceiling", kind="area", color="#9333ea", layers=1, board_length_ft=12,
         include_framing=False),
    dict(name="Soffit", kind="area", color="#ea580c", layers=1, board_length_ft=8,
         include_framing=False),
    dict(name="Doors (openings)", kind="count", color="#0891b2", include_framing=False),
]


def _out(p: Project, sheet_count: int = 0) -> ProjectOut:
    o = ProjectOut.model_validate(p)
    o.sheet_count = sheet_count
    return o


@router.get("/projects", response_model=list[ProjectOut])
def list_projects(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    counts = dict(
        db.query(Sheet.project_id, func.count(Sheet.id))
        .join(Project, Project.id == Sheet.project_id)
        .filter(Project.org_id == user.org_id)
        .group_by(Sheet.project_id)
        .all()
    )
    projects = (db.query(Project).filter(Project.org_id == user.org_id)
                .order_by(Project.updated_at.desc()).all())
    return [_out(p, counts.get(p.id, 0)) for p in projects]


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(body: ProjectIn, db: Session = Depends(get_db), user: User = Depends(require_editor)):
    p = Project(org_id=user.org_id, settings=dict(DEFAULT_PROJECT_SETTINGS), **body.model_dump())
    db.add(p)
    db.flush()
    for i, c in enumerate(DEFAULT_CLASSIFICATIONS):
        db.add(Classification(project_id=p.id, sort_order=i, **c))
    db.commit()
    return _out(p)


@router.get("/projects/{project_id}", response_model=ProjectOut)
def read_project(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = get_project(db, project_id, user)
    return _out(p, db.query(Sheet).filter(Sheet.project_id == p.id).count())


@router.patch("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, body: ProjectPatch, db: Session = Depends(get_db),
                   user: User = Depends(require_editor)):
    p = get_project(db, project_id, user)
    data = body.model_dump(exclude_unset=True)
    if "settings" in data:
        merged = {**DEFAULT_PROJECT_SETTINGS, **(p.settings or {})}
        merged.update({k: v for k, v in data.pop("settings").items() if k in DEFAULT_PROJECT_SETTINGS})
        p.settings = merged
    for k, v in data.items():
        setattr(p, k, v)
    db.commit()
    return _out(p, db.query(Sheet).filter(Sheet.project_id == p.id).count())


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
