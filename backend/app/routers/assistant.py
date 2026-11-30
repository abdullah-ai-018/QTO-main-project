"""QTO Assistant: chat about the saved PDF context of a project, through the normal project permissions."""

import logging
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.context_db import ContextSessionLocal, init_context_database
from app.core.db import get_db
from app.core.deps import get_project, get_sheet
from app.models import User
from app.schemas import AssistantChatIn, AssistantChatOut, AssistantStartOut
from app.services.ai import assistant_guard as guard
from app.services.ai import llm, qto_assistant

router = APIRouter(tags=["assistant"])
log = logging.getLogger(__name__)


class ContextUnavailable(Exception):
    """The context database cannot serve this request right now."""


@contextmanager
def _context_session():
    try:
        if not init_context_database():
            raise ContextUnavailable
        with ContextSessionLocal() as session:
            yield session
    except SQLAlchemyError as exc:
        log.warning("Assistant could not read the context database (%s)", type(exc).__name__)
        raise ContextUnavailable from exc


def _open_sheet_id(db: Session, project_id: str, sheet_id: str | None, user: User) -> str | None:
    """Only a sheet of this project may steer the search; another project's sheet is a 404."""
    if not sheet_id:
        return None
    sheet = get_sheet(db, sheet_id, user)
    if sheet.project_id != project_id:
        raise HTTPException(404, "Sheet not found")
    return sheet.id


@router.get("/projects/{project_id}/assistant/start", response_model=AssistantStartOut)
def assistant_start(
    project_id: str,
    sheet_id: Annotated[str | None, Query(max_length=36)] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user)
    open_sheet = _open_sheet_id(db, project_id, sheet_id, user)
    try:
        with _context_session() as context:
            return AssistantStartOut(**qto_assistant.start(db, context, project_id, user, open_sheet))
    except (ContextUnavailable, SQLAlchemyError):
        return AssistantStartOut(greeting=guard.GREETING, ready=False, suggestions=[], note=guard.UNAVAILABLE)


@router.post("/projects/{project_id}/assistant/chat", response_model=AssistantChatOut)
def assistant_chat(
    project_id: str,
    body: AssistantChatIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user)
    open_sheet = _open_sheet_id(db, project_id, body.sheet_id, user)
    unavailable = AssistantChatOut(answer=guard.UNAVAILABLE, status="unavailable")
    try:
        with _context_session() as context:
            result = qto_assistant.answer(db, context, project_id, user, body.message, open_sheet,
                                          [turn.model_dump() for turn in body.history])
        return AssistantChatOut(**result)
    except llm.AIError as exc:
        # Provider messages can mention keys or accounts, so only the type is logged and nothing is returned.
        log.warning("Assistant provider failure (%s)", type(exc).__name__)
        return unavailable
    except (ContextUnavailable, SQLAlchemyError) as exc:
        log.warning("Assistant could not read project context (%s)", type(exc).__name__)
        return unavailable


@router.get("/sheets/{sheet_id}/heights")
def sheet_heights(sheet_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Every height the drawings print for the floor this plan shows (sections, named heights, ceiling notes), read
    from the saved page text with no model call. The wall height is picked from this list after each trace."""
    sheet = get_sheet(db, sheet_id, user)
    from app.services.ai.assistant_retrieval import floor_height_list

    try:
        with _context_session() as context:
            return floor_height_list(db, context, sheet.project_id, sheet)
    except (ContextUnavailable, SQLAlchemyError):
        return {"floor": [], "heights": [], "note": "The saved drawing text is not available right now."}
