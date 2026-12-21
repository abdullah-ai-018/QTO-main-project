"""QTO Assistant: chat about the saved PDF context of a project, through the normal project permissions."""

import logging
import hashlib
import json
import uuid
from contextlib import contextmanager
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from redis import Redis
from redis.exceptions import RedisError

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.context_db import ContextSessionLocal, init_context_database
from app.core.db import get_db
from app.core.deps import get_project, get_sheet
from app.core.limits import concurrency_slot, rate_limit
from app.models import SectionHeightResult, Sheet, User
from app.schemas import AssistantChatIn, AssistantChatOut, AssistantStartOut, SectionHeightsIn, SectionHeightsOut
from app.services.ai import assistant_guard as guard
from app.services.ai import llm, qto_assistant, spend_guard

router = APIRouter(tags=["assistant"])
log = logging.getLogger(__name__)


class ContextUnavailable(Exception):
    """The context database cannot serve this request right now."""


@lru_cache(maxsize=1)
def _reply_cache():
    return Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)


@contextmanager
def _chat_request(project_id: str, user: User, body: AssistantChatIn):
    """A retry shares the first request's result rather than starting another paid answer."""
    if not body.request_id:
        yield None, lambda reply: None
        return
    scope = f"{user.org_id}:{user.id}:{project_id}:{body.request_id}"
    key = "assistant:reply:" + hashlib.sha256(scope.encode()).hexdigest()
    fingerprint = hashlib.sha256(body.model_dump_json(exclude={"request_id"}).encode()).hexdigest()
    claim = json.dumps({"fingerprint": fingerprint, "pending": True, "lease": uuid.uuid4().hex})
    cache = _reply_cache()
    try:
        claimed = cache.set(key, claim, nx=True, ex=300)
        if not claimed:
            existing = json.loads(cache.get(key) or "{}")
            if existing.get("fingerprint") != fingerprint:
                raise HTTPException(409, "This request ID belongs to a different question. Send a new request ID.")
            if existing.get("pending"):
                raise HTTPException(429, "This answer is still being prepared. Please wait, then retry.",
                                    headers={"Retry-After": "2"})
            yield existing["reply"], lambda reply: None
            return
    except (RedisError, ValueError, KeyError) as exc:
        log.warning("Assistant retry cache unavailable (%s)", type(exc).__name__)
        raise HTTPException(503, "The assistant is temporarily unavailable. Please try again.") from exc

    saved = False

    def save(reply):
        nonlocal saved
        if reply.get("status") == "unavailable":
            return
        value = json.dumps({"fingerprint": fingerprint, "reply": reply})
        try:
            cache.eval("if redis.call('get',KEYS[1]) == ARGV[1] then "
                       "return redis.call('set',KEYS[1],ARGV[2],'EX',300) end", 1, key, claim, value)
            saved = True
        except RedisError:
            # Keep the pending lease: an uncertain cache write must not trigger a duplicate paid request.
            saved = True
            log.warning("Could not cache the assistant reply")

    try:
        yield None, save
    finally:
        if not saved:
            try:
                cache.eval("if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) end",
                           1, key, claim)
            except RedisError:
                log.warning("Could not release the assistant request lease")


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


@router.post("/projects/{project_id}/assistant/chat", response_model=AssistantChatOut,
             dependencies=[Depends(rate_limit("chat", "rate_chat_per_min")),
                           Depends(concurrency_slot("chat", "chat_max_concurrent", 150))])
def assistant_chat(
    project_id: str,
    body: AssistantChatIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user)
    open_sheet = _open_sheet_id(db, project_id, body.sheet_id, user)
    db.commit()  # end the read transaction: the answer waits on the model, and an idle transaction is cut off
    with _chat_request(project_id, user, body) as (cached, save):
        if cached is not None:
            return AssistantChatOut(**cached)
        result = _answer_chat(db, project_id, user, body, open_sheet)
        save(result.model_dump())
        return result


def _answer_chat(db, project_id, user, body, open_sheet):
    unavailable = AssistantChatOut(answer=guard.UNAVAILABLE, status="unavailable")
    try:
        capped = spend_guard.reached(db, getattr(user, "org_id", None))
        if capped:  # today's AI limit: say so plainly instead of the generic "unavailable" reply
            return AssistantChatOut(answer=capped, status="unavailable")
        with _context_session() as context:
            result = qto_assistant.answer(db, context, project_id, user, body.message, open_sheet,
                                          [turn.model_dump(exclude_none=True) for turn in body.history])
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
    from app.services.ai import section_heights as sh
    from app.services.ai.assistant_retrieval import floor_height_list

    # The wall types' saved section heights (measured ones carry their warning) come with the floor's list, no model call.
    wall_types = list(sh.wall_type_answers(db, sheet.project_id).values())
    try:
        with _context_session() as context:
            return {**floor_height_list(db, context, sheet.project_id, sheet), "wall_types": wall_types}
    except (ContextUnavailable, SQLAlchemyError):
        return {"floor": [], "heights": [], "note": "The saved drawing text is not available right now.",
                "wall_types": wall_types}


def _cached_section_heights(db: Session, sheet_id: str, tag: str) -> SectionHeightResult | None:
    return db.query(SectionHeightResult).filter_by(sheet_id=sheet_id, tag=tag.strip().upper()).first()


@router.get("/sheets/{sheet_id}/section-heights", response_model=SectionHeightsOut)
def get_section_heights(sheet_id: str, tag: Annotated[str, Query(min_length=1, max_length=30)],
                        db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The last saved answer for this wall type (no model call; any role that can see the project). A wall type is the
    same on every floor, so when this floor has no answer of its own the project's answer for the type is shown. Empty,
    with cached false, when nobody has asked yet."""
    from app.services.ai import section_heights as sh

    sheet = get_sheet(db, sheet_id, user)
    row = _cached_section_heights(db, sheet.id, tag) or sh.project_answer(db, sheet.project_id, tag)
    if row is None or row.result.get("version") != sh.LOGIC_VERSION:  # an answer of older rules is not shown
        return SectionHeightsOut(tag=tag.strip().upper())
    return SectionHeightsOut(**{**row.result, "cached": True})


@router.get("/sheets/{sheet_id}/named-section")
def find_named_section(sheet_id: str, name: Annotated[str, Query(min_length=1, max_length=40)],
                       db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The sheet of this project that is called `name` (its number, letters and digits only: A-501 = A501), so the
    estimator can point at the cut on it. Only the sheet's id, number, title and size."""
    from app.services.ai import section_heights as sh

    sheet = get_sheet(db, sheet_id, user)
    key = sh._name_key(name)
    for other in db.query(Sheet).filter(Sheet.project_id == sheet.project_id, Sheet.archived_at.is_(None)).all():
        if key and sh._name_key(other.number) == key:
            return {"id": other.id, "number": other.number, "title": other.title or "", "width": other.width,
                    "height": other.height}
    raise HTTPException(404, f"No sheet of this project is called {name}.")


@router.post("/sheets/{sheet_id}/section-heights", response_model=SectionHeightsOut,
             dependencies=[Depends(rate_limit("ai", "rate_ai_start_per_min"))])
def find_section_heights(sheet_id: str, body: SectionHeightsIn, db: Session = Depends(get_db),
                         user: User = Depends(require_editor)):
    from app.services.ai.budget import company_lock

    spend_guard.check_http(db, user.org_id)
    try:
        with company_lock(db, user.org_id):
            return _find_section_heights(sheet_id, body, db, user)
    except llm.AIError as exc:
        raise HTTPException(429, "The AI measurement service is busy or its daily budget cannot be used. Retry shortly.") from exc


def _find_section_heights(sheet_id: str, body: SectionHeightsIn, db: Session, user: User):
    """Heights of one wall type as the sections show them: printed and computed ones from the saved page text, and a
    measured one (one cheap Gemini call on an image crop) only when a page shows the wall without printing its
    top. Saved per sheet and tag, and returned from the save unless refresh is true or the saved pages changed.
    `measure: true` is the estimator asking for a measurement even though a height is printed (several heights, a short
    wall): still one call, and the answer says which height is the system's own."""
    from app.services.ai import qto_assistant
    from app.services.ai import section_heights as sh

    sheet = get_sheet(db, sheet_id, user)
    tag = body.tag.strip().upper()
    if body.trace_points:
        from app.services.takeoff.geometry import validate_points

        if problem := validate_points("linear", body.trace_points):
            raise HTTPException(422, problem)
        try:
            with _context_session() as context:
                over_budget = qto_assistant._budget_used(db, user)
                result = sh.find_low_wall_height(db, context, sheet, tag, body.trace_points, body.section_reference,
                                                 ask=None if over_budget else sh.default_ask)
        except (ContextUnavailable, SQLAlchemyError) as exc:
            raise HTTPException(503, "The saved drawing text is not available right now.") from exc
        # This reading is for one trace, so it must not become a cached height for every wall of the same type.
        sh.record_usage(db, sheet.project_id, sheet.id, user, result["usage"])
        return SectionHeightsOut(**result)
    if body.sections:  # the estimator named the sections: measure exactly those, every time
        try:
            with _context_session() as context:
                stamp = sh.context_stamp(context, db, sheet.project_id)
                over_budget = qto_assistant._budget_used(db, user)
                points = {sh._name_key(name): point for name, point in body.points.items() if len(point) == 2}
                result = sh.find_named_sections(db, context, sheet.project_id, sheet, tag, body.sections,
                                                ask=None if over_budget else sh.default_ask, points=points)
                if over_budget:
                    result["warnings"].append("The company's daily AI budget is used up, so nothing was measured.")
        except (ContextUnavailable, SQLAlchemyError) as exc:
            log.warning("Named sections could not read the context database (%s)", type(exc).__name__)
            raise HTTPException(503, "The saved drawing text is not available right now.") from exc
        # The floor's other answers for this wall type (printed, computed) stay; the named measurements join them.
        saved = _cached_section_heights(db, sheet.id, tag)
        if saved and saved.result.get("version") == sh.LOGIC_VERSION:
            kept = [v for v in saved.result.get("variants", []) if (v.get("sheet"), v.get("page")) not in
                    {(n.get("sheet"), n.get("page")) for n in result["variants"] if n.get("method") == "measured"}]
            result["variants"] = kept + result["variants"]
        sh.record_usage(db, sheet.project_id, sheet.id, user, result["usage"])
        sh.save_result(db, sheet, tag, result, stamp, user.id)
        return SectionHeightsOut(**result)
    try:
        with _context_session() as context:
            stamp = sh.context_stamp(context, db, sheet.project_id)
            row = _cached_section_heights(db, sheet.id, tag)
            asked_again = body.measure and not (row and row.result.get("measure_tried"))
            if (row and not body.refresh and not asked_again and (row.extractor_version, row.page_count) == stamp
                    and row.result.get("version") == sh.LOGIC_VERSION):
                return SectionHeightsOut(**{**row.result, "cached": True})
            over_budget = qto_assistant._budget_used(db, user)
            result = sh.find_section_heights(db, context, sheet.project_id, sheet, tag,
                                             ask=None if over_budget else sh.default_ask,
                                             force_measure=body.measure)
            if over_budget:
                result["warnings"].append("The company's daily AI budget is used up, so nothing was measured.")
    except (ContextUnavailable, SQLAlchemyError) as exc:
        log.warning("Section heights could not read the context database (%s)", type(exc).__name__)
        raise HTTPException(503, "The saved drawing text is not available right now.") from exc
    sh.record_usage(db, sheet.project_id, sheet.id, user, result["usage"])
    sh.save_result(db, sheet, tag, result, stamp, user.id)
    return SectionHeightsOut(**result)
