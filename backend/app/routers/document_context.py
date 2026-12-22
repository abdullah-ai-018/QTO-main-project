"""Read persisted PDF context through the primary QTO project permissions."""

import logging
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.context_db import ContextSessionLocal, init_context_database
from app.core.db import get_db
from app.core.deps import get_file, get_project, get_sheet
from app.models import PlanFile, User
from app.services.context import store

router = APIRouter(tags=["document context"])
log = logging.getLogger(__name__)
Offset = Annotated[int, Query(ge=0)]


class DocumentSummary(BaseModel):
    id: str
    document_id: str
    original_pdf_id: str | None = None
    project_id: str
    filename: str
    page_count: int
    saved_pages: int
    ready_pages: int
    needs_ocr_pages: int
    failed_pages: int
    status: str
    updated_at: datetime | None = None


class ProjectContext(BaseModel):
    documents: list[DocumentSummary]


class SearchHit(BaseModel):
    id: str
    document_id: str
    page_id: str
    page_number: int
    sheet_number: str | None = None
    title: str | None = None
    text: str
    source: str | None = None
    box: list[float] | None = None
    kind: str | None = None
    confidence: float | None = None


class ContextSearch(BaseModel):
    hits: list[SearchHit]
    next_offset: int | None


class PageInventory(BaseModel):
    document: DocumentSummary
    pages: list[dict]
    next_offset: int | None


@contextmanager
def _context_session():
    """Keep context database outages local to context endpoints."""
    try:
        if not init_context_database():
            raise HTTPException(503, "Document context storage is unavailable.")
        with ContextSessionLocal() as session:
            yield session
    except SQLAlchemyError as exc:
        log.warning("Context database could not serve a read (%s)", type(exc).__name__)
        raise HTTPException(503, "Document context storage is unavailable.") from exc


def _summary(plan: PlanFile, indexed: dict | None) -> DocumentSummary:
    record = indexed or {}
    default_status = {
        "uploaded": "indexing", "processing": "indexing", "failed": "failed",
    }.get(plan.status, "unindexed")
    return DocumentSummary(
        id=plan.id,
        document_id=plan.id,
        original_pdf_id=record.get("original_pdf_id"),
        project_id=plan.project_id,
        filename=plan.filename,
        page_count=plan.page_count,
        saved_pages=record.get("saved_pages", 0),
        ready_pages=record.get("ready_pages", 0),
        needs_ocr_pages=record.get("needs_ocr_pages", 0),
        failed_pages=record.get("failed_pages", 0),
        status="failed" if plan.status == "failed" else record.get("status", default_status),
        updated_at=record.get("updated_at"),
    )


@router.get("/projects/{project_id}/document-context", response_model=ProjectContext)
def project_context(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    get_project(db, project_id, user, expected_trade="drywall")
    plans = db.query(PlanFile).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None)).order_by(PlanFile.created_at, PlanFile.id).all()
    if not plans:
        return ProjectContext(documents=[])
    with _context_session() as context:
        summaries = {row["document_id"]: row for row in store.document_summaries(context, [p.id for p in plans])}
    return ProjectContext(documents=[_summary(plan, summaries.get(plan.id)) for plan in plans])


@router.get("/projects/{project_id}/document-context/search", response_model=ContextSearch)
def search_context(
    project_id: str,
    q: Annotated[str, Query(max_length=200)],
    file_id: Annotated[str | None, Query(max_length=36)] = None,
    category: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Offset = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="drywall")
    query = q.strip()
    if not query:
        raise HTTPException(400, "Enter a term to search the saved context.")
    plans = db.query(PlanFile.id).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None))
    if file_id:
        plan = get_file(db, file_id, user)
        if plan.project_id != project_id:
            raise HTTPException(404, "File not found")
        plans = plans.filter(PlanFile.id == plan.id)
    document_ids = [row.id for row in plans]
    if not document_ids:
        return ContextSearch(hits=[], next_offset=None)
    with _context_session() as context:
        hits = store.search_document(context, document_ids, query, category=category, limit=limit + 1, offset=offset)
    return ContextSearch(hits=hits[:limit], next_offset=offset + limit if len(hits) > limit else None)


@router.get("/files/{file_id}/document-context", response_model=PageInventory)
def file_context(
    file_id: str,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Offset = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    plan = get_file(db, file_id, user)
    with _context_session() as context:
        summary = store.document_summary(context, plan.id)
        pages = store.list_pages(context, plan.id, limit=limit + 1, offset=offset) if summary else []
    return PageInventory(document=_summary(plan, summary), pages=pages[:limit],
                         next_offset=offset + limit if len(pages) > limit else None)


@router.get("/sheets/{sheet_id}/document-context")
def sheet_context(
    sheet_id: str,
    limit: Annotated[int, Query(ge=1, le=250)] = 100,
    offset: Offset = 0,
    include_full_text: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    sheet = get_sheet(db, sheet_id, user)
    with _context_session() as context:
        detail = store.page_detail(context, sheet.file_id, sheet.id, limit=limit, offset=offset)
    if detail is None:
        raise HTTPException(404, "Saved page context is not available.")
    if not include_full_text:
        detail.pop("full_text", None)
    detail["next_offset"] = offset + limit if offset + limit < detail["text_count"] else None
    return detail
