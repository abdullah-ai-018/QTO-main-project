"""Lookups that also enforce that the record belongs to the user's organization."""

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Classification, PlanFile, Project, ProjectMember, Sheet, TakeoffItem, User


def _404(what: str):
    return HTTPException(404, f"{what} not found")


def get_project(db: Session, project_id: str, user: User) -> Project:
    p = db.get(Project, project_id)
    if not p or p.org_id != user.org_id:
        raise _404("Project")
    if user.role == "member" and not db.query(ProjectMember).filter_by(project_id=p.id, user_id=user.id).first():
        raise _404("Project")  # a member sees only the project they were added to
    return p


def get_file(db: Session, file_id: str, user: User) -> PlanFile:
    f = db.get(PlanFile, file_id)
    if not f:
        raise _404("File")
    get_project(db, f.project_id, user)
    return f


def get_sheet(db: Session, sheet_id: str, user: User) -> Sheet:
    s = db.get(Sheet, sheet_id)
    if not s:
        raise _404("Sheet")
    get_project(db, s.project_id, user)
    return s


def get_classification(db: Session, cid: str, user: User) -> Classification:
    c = db.get(Classification, cid)
    if not c:
        raise _404("Classification")
    get_project(db, c.project_id, user)
    return c


def get_item(db: Session, item_id: str, user: User) -> TakeoffItem:
    i = db.get(TakeoffItem, item_id)
    if not i:
        raise _404("Item")
    get_sheet(db, i.sheet_id, user)
    return i
