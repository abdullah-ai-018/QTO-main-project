"""Lookups that enforce organization ownership and trade isolation."""

from typing import Literal

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models import Classification, PlanFile, Project, Sheet, TakeoffItem, User
from app.roofing_models import RoofDocument, RoofDocumentPage

Trade = Literal["drywall", "roofing"]


def _404(what: str):
    return HTTPException(404, f"{what} not found")


def project_trade(project: Project) -> str:
    return getattr(project, "trade", None) or "drywall"


def require_trade(project: Project, expected: Trade) -> Project:
    actual = project_trade(project)
    if actual != expected:
        label = "Roofing" if expected == "roofing" else "Drywall"
        raise HTTPException(409, f"This operation is only available for {label} projects.")
    return project


def get_project(db: Session, project_id: str, user: User, *, expected_trade: Trade | None = None) -> Project:
    p = db.get(Project, project_id)
    if not p or p.org_id != user.org_id:
        raise _404("Project")
    if expected_trade is not None:
        require_trade(p, expected_trade)
    return p


def get_file(db: Session, file_id: str, user: User, *, expected_trade: Trade | None = "drywall") -> PlanFile:
    f = db.get(PlanFile, file_id)
    if not f:
        raise _404("File")
    get_project(db, f.project_id, user, expected_trade=expected_trade)
    return f


def get_sheet(db: Session, sheet_id: str, user: User, *, expected_trade: Trade | None = "drywall") -> Sheet:
    s = db.get(Sheet, sheet_id)
    if not s:
        raise _404("Sheet")
    get_project(db, s.project_id, user, expected_trade=expected_trade)
    return s


def get_classification(db: Session, cid: str, user: User, *, expected_trade: Trade | None = "drywall") -> Classification:
    c = db.get(Classification, cid)
    if not c:
        raise _404("Classification")
    get_project(db, c.project_id, user, expected_trade=expected_trade)
    return c


def get_item(db: Session, item_id: str, user: User, *, expected_trade: Trade | None = "drywall") -> TakeoffItem:
    i = db.get(TakeoffItem, item_id)
    if not i:
        raise _404("Item")
    get_sheet(db, i.sheet_id, user, expected_trade=expected_trade)
    return i


def get_roof_document(db: Session, document_id: str, user: User) -> RoofDocument:
    doc = db.get(RoofDocument, document_id)
    if not doc:
        raise _404("Roof document")
    get_project(db, doc.project_id, user, expected_trade="roofing")
    return doc


def get_roof_page(db: Session, page_id: str, user: User) -> RoofDocumentPage:
    page = db.get(RoofDocumentPage, page_id)
    if not page:
        raise _404("Roof document page")
    get_project(db, page.project_id, user, expected_trade="roofing")
    return page
