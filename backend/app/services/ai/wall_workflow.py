"""Persist the AI wall pipeline independently of manual takeoff items."""

import logging
import re
from colorsys import hsv_to_rgb
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal

import fitz
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AiRun, PlanFile, Project, Sheet, User, WallInstance, WallPage, WallTypeColor
from app.services.ai import llm
from app.services.ai.local_page_kind import (
    WALL_TABLE,
    classify_page_from_text,
    demote_non_wall_sheet,
    demote_other_trade_sheet,
    require_printed_scale,
)
from app.services.ai.pricing import estimate_cost
from app.services.ai.wall_pipeline_providers import same_detection_box, tag_key
from app.services.documents import ocr_fallback
from app.services.documents.scale_verification import describe as scale_description
from app.services.documents.scale_verification import is_verified as scale_verified
from app.services.documents.scale_verification import verify_sheet_from_pdf

log = logging.getLogger(__name__)

CATALOG = "wall_catalog"
WORKFLOW = "wall_workflow"
REVERIFY = "wall_reverify"
KINDS = (CATALOG, WORKFLOW, REVERIFY)
ACTIVE = ("queued", "running")
FLOOR_PLAN = "floor_plan"
MARK_FAILED = "Wall tags could not be marked on this floor plan: "  # starts the page warning of a failed search
BATCH_SIZE = 6
COLORS = ("#1369C7", "#11844A", "#C57705", "#9047B3", "#047B89", "#BA4494",
          "#6052BD", "#677700", "#95572E", "#0074AB", "#266351", "#A44665",
          "#28478D", "#7751A1", "#9B5C00", "#00957E")


def now() -> datetime:
    return datetime.now(timezone.utc)


def configured(provider: Literal["jev", "gemini", "claude"] | None = None) -> bool:
    if settings.ai_mock:
        return False
    keys = {"jev": settings.typesafe_api_key, "gemini": settings.gemini_api_key, "claude": llm.api_key()}
    return bool(keys[provider]) if provider else all(keys.values())


def _color(key: str, taken: set[str]) -> str:
    first = int.from_bytes(sha256(key.encode()).digest()[:4], "big")
    for offset in range(len(COLORS)):
        color = COLORS[(first + offset) % len(COLORS)]
        if color not in taken:
            return color
    # Space the additional hues before varying lightness, and avoid the red used for detection.
    for offset in range(4096):
        hue = (0.08 + ((first % 4096) + offset * 0.61803398875) % 0.84)
        rgb = hsv_to_rgb(hue, 0.78, 0.66 + 0.08 * (offset % 3))
        color = "#" + "".join(f"{round(channel * 255):02X}" for channel in rgb)
        if color not in taken:
            return color
    raise llm.AIError("This project has too many wall tags to assign distinct annotation colors.")


def _assign_colors(db: Session, project_id: str, types: list[dict]) -> None:
    db.query(Project.id).filter_by(id=project_id).with_for_update().one()
    by_tag = {tag_key(row.tag_key): row.color for row in db.query(WallTypeColor).filter_by(project_id=project_id)}
    taken = set(by_tag.values())
    for entry in sorted(types, key=lambda row: tag_key(row["tag"])):
        key = tag_key(entry["tag"])
        if key not in by_tag:
            by_tag[key] = _color(key, taken)
            taken.add(by_tag[key])
            db.add(WallTypeColor(project_id=project_id, tag_key=key, color=by_tag[key]))
        entry["color"] = by_tag[key]


def _text(sheet: Sheet, document: fitz.Document) -> list[dict]:
    return ocr_fallback.text_lines(sheet, document)[0]


def _overlaps(a: list[float], b: list[float]) -> bool:
    """Two text boxes cover the same place (more than half of the smaller one is shared)."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return smaller > 0 and ix * iy > 0.5 * smaller


def jev_page_lines(sheet: Sheet, document: fitz.Document) -> list[dict]:
    """Every text line Jev is given for a page: the PDF's own text layer and all cached OCR words, so a tag or note that
    only one of them holds is not lost. An OCR word that sits where a PDF line already is, is not added twice."""
    from app.services.documents import ocr

    lines = list(_text(sheet, document))
    words = ocr.sheet_ocr(sheet.image_path, run=False) or []
    for word in words:
        if not any(_overlaps(word["box"], line["box"]) for line in lines):
            lines.append({"text": word["text"], "box": word["box"]})
    return lines


def _context_hints(sheets: list[Sheet]) -> dict[str, str]:
    """What the saved context knows about each page (sheet number, title, scale, categories), as text for Jev. Empty when
    the context database is not available: Jev still gets the page and its text."""
    from sqlalchemy import select

    from app.core.context_db import ContextSessionLocal, init_context_database
    from app.services.context.models import ContextPage

    if not sheets:
        return {}
    try:
        if not init_context_database():
            return {}
        with ContextSessionLocal() as context:
            rows = context.scalars(select(ContextPage).where(ContextPage.id.in_([s.id for s in sheets]))).all()
            return {row.id: "Saved context: sheet number "
                            f"{row.sheet_number or 'unknown'}, title {row.title or 'unknown'}, "
                            f"scale {(row.details or {}).get('scale') or 'not saved'}." for row in rows}
    except Exception:  # noqa: BLE001 - the hints are extra; the page is still analyzed without them
        log.exception("Saved context could not be read for the wall analysis")
        return {}


def _sheet_rows(db: Session, *, project_id: str, file_id: str | None = None):
    query = (db.query(Sheet, WallPage).outerjoin(WallPage, WallPage.sheet_id == Sheet.id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)))
    if file_id:
        query = query.filter(Sheet.file_id == file_id)
    return query.order_by(Sheet.page_index, Sheet.id)


def _type_rows(rows) -> list[dict]:
    return [entry for _, page in rows if page for entry in page.wall_types or []]


def _differs(a: dict, b: dict) -> bool:
    """Do two definitions of a tag print a different board or framing, thickness or assembly? A field only one of them
    prints is not a difference."""
    def value(entry: dict, field: str) -> set[str]:
        return {" ".join(part.casefold().split()) for part in str(entry.get(field) or "").split(",") if part.strip()}

    return any(value(a, field) and value(b, field) and value(a, field) != value(b, field)
               for field in ("material", "thickness", "assembly"))


def catalog(db: Session, sheet: Sheet) -> list[dict]:
    """This sheet's own legend wins for itself, then definitions in this PDF, retaining all source evidence for each
    candidate. ``other_definitions`` lists what other sheets say differently, so a conflict is shown, never hidden."""
    rows = _sheet_rows(db, project_id=sheet.project_id).all()
    sheet_numbers = {re.sub(r"\.0+$", "", tag_key(s.number)) for s, _ in rows}
    grouped: dict[str, list[dict]] = {}
    for entry in _type_rows(rows):
        key = tag_key(entry["tag"])
        # Architectural drawing references such as A-401/ A-401.00 are not wall codes.
        if re.fullmatch(r"[a-z]+-?\d+(?:\.\d+)?", entry["tag"], re.I) and re.sub(r"\.0+$", "", key) in sheet_numbers:
            continue
        grouped.setdefault(key, []).append(entry)
    result = []
    for sources in grouped.values():
        own = [entry for entry in sources if entry.get("sheet_id") == sheet.id and entry.get("material")
               and not entry.get("requires_review")]
        preferred = own or [entry for entry in sources if entry["file_id"] == sheet.file_id] or sources
        # A row of the printed legend defines the type. Mentions of the same tag in notes or sections stay listed as
        # sources, but they cannot make the definition look contradictory.
        defining = [entry for entry in preferred if entry.get("legend_row") and not entry.get("requires_review")]
        confirmed = defining or [entry for entry in preferred if not entry.get("requires_review")]
        conflicts = any(len({" ".join(str(entry[field]).casefold().split()) for entry in confirmed if entry.get(field)}) > 1
                        for field in ("material", "thickness", "assembly"))
        # Among equally trusted legend rows, the one that prints the most (board, studs, thickness) is the definition.
        detail = lambda entry: sum(bool(entry.get(field)) for field in ("thickness", "assembly")) + len(  # noqa: E731
            {part.strip().lower() for part in str(entry.get("material") or "").split(",") if part.strip()})
        best = max(defining or preferred, key=lambda entry: (not entry.get("requires_review"), entry.get("confidence") or 0,
                                                               detail(entry)))
        others = {}
        for entry in sources:
            if not entry.get("requires_review") and entry.get("sheet_id") != best.get("sheet_id") and _differs(entry, best):
                others.setdefault(" ".join(str(entry.get("description") or "").split()), {
                    key: entry.get(key) for key in ("sheet_id", "page_number", "description")})
        result.append({**best, "sources": preferred, "conflicting_sources": conflicts,
                       "own_sheet": best.get("sheet_id") == sheet.id, "other_definitions": list(others.values())})
    return sorted(result, key=lambda entry: tag_key(entry["tag"]))


def latest_run(db: Session, *, file_id: str | None = None, sheet_id: str | None = None) -> AiRun | None:
    runs = db.query(AiRun)
    if sheet_id:
        runs = runs.filter(AiRun.sheet_id == sheet_id, AiRun.kind.in_((WORKFLOW, REVERIFY)))
    else:
        runs = runs.filter(AiRun.file_id == file_id, AiRun.kind == CATALOG)
    return runs.order_by(AiRun.created_at.desc(), AiRun.id.desc()).first()


def _wall_output(wall: WallInstance) -> dict:
    effective = wall.review_type or wall.wall_type
    latest_evidence = wall.detection.get("rescan_evidence") or wall.detection
    return {
        **wall.detection, "id": wall.id, "wall_type": wall.wall_type, "review_type": wall.review_type,
        "evidence": latest_evidence.get("evidence"), "requires_review": bool(latest_evidence.get("requires_review")),
        "color": (effective or {}).get("color"), "annotation": wall.annotation, "verification": wall.verification,
        "review_status": wall.review_status, "review_tag": (wall.review_type or {}).get("tag"),
        "history": wall.history, "created_at": wall.created_at, "updated_at": wall.updated_at,
    }


RENDERING_FILE_STATUSES = ("uploaded", "processing")  # PlanFile.status values while the PDF is still being read


def file_state(db: Session, plan: PlanFile) -> dict:
    rows = _sheet_rows(db, project_id=plan.project_id, file_id=plan.id).all()
    run = latest_run(db, file_id=plan.id)
    stage = "pdf_upload" if plan.status != "ready" else "page_classification"
    # While the PDF is still being read, the analysis has not started: "rendering" with the pages read so far, never
    # "running" (which would show as analysis in progress). An analysis requested now starts when the PDF is ready.
    rendering = plan.status in RENDERING_FILE_STATUSES
    if run:
        status = run.status
    elif rendering:
        status = "rendering"
    else:
        status = "failed" if plan.status == "failed" else "idle"
    error = run.error if run else plan.error
    message = None
    # Pages the analysis will not reach by itself are shown (and can be opened) as other pages. Nothing is saved for
    # them, so a retry classifies exactly those.
    stopped = None
    if plan.status == "ready" and any(page is None or page.classification is None for _, page in rows):
        stopped = classification_stopped(db, plan)
    if stopped and status in ("idle", "done"):
        status, error = "failed", stopped
    if rendering:
        message = (f"Rendering pages: {plan.pages_done} of {plan.page_count}" if plan.page_count
                   else "Reading the PDF")
        message += "; the wall analysis starts when the PDF is ready."
    return {
        "file_id": plan.id, "filename": plan.filename, "page_count": plan.page_count,
        "pages_done": plan.pages_done, "stage": (run.result or {}).get("stage", stage) if run else stage,
        "status": status, "message": message,
        "unsearched_plans": len(unsearched_plans(db, plan)),
        "error": error, "wall_types": _type_rows(rows),
        "pages": [{
            "sheet_id": sheet.id, "page_number": sheet.page_index + 1,
            "kind": ((page.classification or {}).get("kind") if page and page.classification
                     else "other" if stopped else None),
            "has_wall_types": bool(page and (page.classification or {}).get("has_wall_types")),
            "classification": page.classification if page else None,
            "stage": page.catalog_stage if page else "page_classification",
            "error": page.catalog_error if page else None,
            "warning": page.catalog_warning if page else None,
            "ocr": ocr_fallback.page_state(page),
        } for sheet, page in rows],
    }


def sheet_state(db: Session, sheet: Sheet) -> dict:
    page = db.get(WallPage, sheet.id)
    run = latest_run(db, sheet_id=sheet.id)
    source = latest_run(db, file_id=sheet.file_id)
    classification = (page.classification or {}) if page else {}
    verified = scale_verified(sheet)
    kind = classification.get("kind")
    if not classification:
        plan = db.get(PlanFile, sheet.file_id)
        if plan and plan.status == "ready" and classification_stopped(db, plan):
            kind = "other"  # not classified and not going to be by itself: the sheet is an other page
    # Marks found while the PDF was processed are ready to show as soon as the scale is verified.
    red_ready = bool(verified and page and (page.red_ready_at or page.detected_at))
    walls = [_wall_output(wall) for wall in db.query(WallInstance).filter_by(sheet_id=sheet.id)
             .order_by(WallInstance.position)] if red_ready else []
    # How many tags Jev marked here, so a page whose marks are still hidden (scale or height missing) says what is waiting.
    marks_found = (db.query(WallInstance).filter(WallInstance.sheet_id == sheet.id, WallInstance.review_status != "removed").count()
                   if page and (page.red_ready_at or page.detected_at) else None)
    stage, status, error = "page_classification", "idle", None
    if source:
        stage = (source.result or {}).get("stage", stage)
        status, error = source.status, source.error
        if status == "done":
            stage, status = "wall_identification", "idle"
    if run:
        stage = (run.result or {}).get("stage", "wall_identification")
        status = "waiting_scale" if run.status == "paused" else run.status
        error = run.error
        if not verified and page and page.detected_at and status == "done":
            stage, status = "scale_verification", "waiting_scale"
        if status == "done" and walls and all(wall["review_status"] != "pending" for wall in walls):
            stage = "final_results"
    if page and page.catalog_warning and (
            "No wall tag rows could be read" in page.catalog_warning
            or (page.catalog_warning or "").startswith(MARK_FAILED)):
        status, error = "failed", page.catalog_warning
    return {
        "sheet_id": sheet.id, "file_id": sheet.file_id, "page_number": sheet.page_index + 1,
        "page_kind": kind, "page_classification": classification or None,
        "scale_verified": verified, "red_ready": red_ready, "marks_found": marks_found, "stage": stage, "status": status, "error": error,
        "scale_verification": scale_description(sheet), "pixels_per_foot": sheet.pixels_per_foot,
        "wall_types": catalog(db, sheet) if source and source.status in ("done", "failed") else [],
        "walls": walls, "progress": (run.result or {}).get("progress") if run else None,
        "coverage": page.detection_coverage if page else None,
        "ocr": ocr_fallback.page_state(page),
        "rescanning": bool(run and run.status in ACTIVE and (run.result or {}).get("rescan")),
    }


def _stage(db: Session, run: AiRun, stage: str, **details) -> None:
    run.result = {**(run.result or {}), "stage": stage, **details}
    db.commit()


def _account(run: AiRun, provider: str, usage: dict) -> None:
    stats = dict((run.result or {}).get("usage", {}))
    old = stats.get(provider, {})
    model = str(usage.get("model") or "")
    input_tokens = usage.get("input_tokens") or 0
    output_tokens = usage.get("output_tokens") or 0
    cost = estimate_cost(provider, model, input_tokens, output_tokens)
    stats[provider] = {
        "model": model, "models": list(dict.fromkeys([*old.get("models", []), model])),
        "input_tokens": old.get("input_tokens", 0) + input_tokens,
        "output_tokens": old.get("output_tokens", 0) + output_tokens,
        "calls": old.get("calls", 0) + usage.get("calls", 1),
        "cost_usd": old.get("cost_usd", 0) + (cost or 0),
        "unpriced_calls": old.get("unpriced_calls", 0) + (usage.get("calls", 1) if cost is None else 0),
    }
    run.result = {**(run.result or {}), "usage": stats}
    run.input_tokens += input_tokens
    run.output_tokens += output_tokens
    run.cost_usd = (None if any(s["unpriced_calls"] for s in stats.values())
                    else round(sum(s["cost_usd"] for s in stats.values()), 6))
    run.model = " / ".join(s["model"] for s in stats.values())[:60]


def _check_budget(db: Session, run: AiRun) -> None:
    from app.services.ai.budget import exhausted

    budget = settings.ai_daily_budget_usd
    if budget > 0:
        org_id = db.query(Project.org_id).filter_by(id=run.project_id).scalar()
        if exhausted(db, org_id):
            raise llm.AIError("The daily AI budget is used up. Resume this workflow after the budget resets.")
    if settings.ai_soft_daily_budget_usd > 0:  # the softer cap: stop starting new pages once it is reached
        from app.services.ai import spend_guard

        spend_guard.check_job(db, db.query(Project.org_id).filter_by(id=run.project_id).scalar())


def _call_many(db: Session, run: AiRun, provider: str, func, jobs: list[tuple]) -> list:
    """The same model call for several pages at once (the wait for the answer is what takes the time).

    Returns, in job order, either (output, usage) or the AIError of that call. The calls themselves touch no database;
    their cost is booked here, one by one, on the caller's thread."""
    if not jobs:
        return []

    def one(job):
        try:
            return func(*job)
        except llm.AIError as exc:
            return exc
        except Exception as exc:  # noqa: BLE001 - an unreadable page image must not stop the other pages
            log.exception("A page could not be read during the analysis")
            return llm.AIError(f"This page could not be read ({type(exc).__name__}). Re-upload or rescan this page.")

    if settings.ai_daily_budget_usd > 0:
        # Check and book each call before the next one; other companies remain independent.
        def checked(*job):
            result = one(job)
            if isinstance(result, llm.AIError):
                raise result
            return result
        results = []
        for job in jobs:
            try:
                results.append(_call(db, run, provider, checked, *job))
            except llm.AIError as exc:
                results.append(exc)
        return results
    try:
        _check_budget(db, run)
    except llm.AIError as exc:  # a daily cap was reached: every page of this batch gets that answer, nothing is called
        return [exc for _ in jobs]
    db.commit()  # end the read transaction: the calls below can take minutes, and an idle transaction is cut off

    with ThreadPoolExecutor(max(1, min(settings.ai_parallel, len(jobs)))) as pool:
        results = list(pool.map(one, jobs))
    for result in results:
        usage = getattr(result, "usage", None) if isinstance(result, llm.AIError) else result[1]
        if usage:
            _account(run, provider, usage)
    db.commit()
    return results


def _call(db: Session, run: AiRun, provider: str, func, *args):
    from app.services.ai.budget import company_lock

    org_id = db.query(Project.org_id).filter_by(id=run.project_id).scalar() if settings.ai_daily_budget_usd > 0 else None
    with company_lock(db, org_id):
        result = _call_booked(db, run, provider, func, *args)
        if settings.ai_daily_budget_usd > 0:
            db.commit()
        return result


def _call_booked(db: Session, run: AiRun, provider: str, func, *args):
    _check_budget(db, run)
    db.commit()  # end the read transaction before the model call (see _call_many)
    try:
        output, usage = func(*args)
    except llm.AIError as exc:
        if getattr(exc, "usage", None):
            _account(run, provider, exc.usage)
            db.commit()
        raise
    if usage:
        _account(run, provider, usage)
    return output, usage


def _join_warnings(*parts: str | None) -> str | None:
    return " ".join(dict.fromkeys(part for part in parts if part)) or None


def _ocr_pass(db: Session, run: AiRun, document: fitz.Document, planned: list[tuple[Sheet, WallPage]],
              budget: ocr_fallback.OcrBudget, notes: dict[str, str], *, after_classification: bool) -> None:
    """Read pages that have no usable text with OCR, inside the budget (see services/documents/ocr_fallback.py).

    Never fails the run: a page that is skipped (cap), times out or cannot be read keeps a plain warning in `notes`
    (and on the page), and the analysis goes on without its text. Every page the pass considers gets its OCR state
    (`WallPage.ocr`): read, read from cache, skipped, timed out or could not read. The run's own status is never touched."""
    wanted, states = [], {}
    pages = {sheet.id: page for sheet, page in planned}
    completed = 0
    try:
        wanted = ocr_fallback.pages_needing_ocr(planned, document, after_classification=after_classification)
        if not wanted:
            return
        _stage(db, run, "ocr", progress={"completed": 0, "total": len(wanted)})

        def heartbeat(sheet: Sheet, state: dict) -> None:
            """Runs right after each page (even inside this one strictly-serial batch) gets its OCR state.

            Without this, `run.updated_at` only moved before and after the whole OCR batch, so a run reading 25 slow
            pages sat "unchanged" for tens of minutes and `clear_stuck` (app/routers/ai.py) wrongly marked a job that
            was actively working as failed. Saving progress after each page keeps `updated_at` moving in step with the
            real work. It also writes the page's freshly read (or cached) OCR text into the saved document context
            right away, instead of leaving `document-context` reporting "needs_ocr" for a page already read."""
            nonlocal completed
            completed += 1
            pages[sheet.id].ocr = state
            if state.get("status") in (ocr_fallback.READ, ocr_fallback.CACHED):
                try:
                    from app.services.documents.pdf_processing import refresh_page_after_ocr

                    words = ocr_fallback.sheet_ocr(sheet.image_path, run=False)
                    refresh_page_after_ocr(db, sheet, words)
                except SoftTimeLimitExceeded:
                    raise
                except Exception:  # noqa: BLE001 - the page's OCR state is already saved; a context hiccup is not fatal
                    log.exception("Could not refresh the document context of sheet %s after OCR", sheet.id)
                    db.rollback()
            _stage(db, run, "ocr", progress={"completed": completed, "total": len(wanted)})

        outcome = ocr_fallback.read_pages(wanted, budget, on_page=heartbeat)
        states = outcome.states
        for sheet in wanted:
            if sheet.id in outcome.read and ocr_fallback.fill_identity(
                    sheet, ocr_fallback.sheet_ocr(sheet.image_path, run=False)):
                db.commit()
            pages[sheet.id].ocr = states.get(sheet.id) or ocr_fallback.failed_state("the OCR step stopped early")
            note = ocr_fallback.warning_for(outcome, sheet.id)
            if note:
                notes[sheet.id] = _join_warnings(notes.get(sheet.id), note)
                pages[sheet.id].catalog_warning = _join_warnings(pages[sheet.id].catalog_warning, note)
        db.commit()
        _stage(db, run, "ocr", progress={"completed": len(wanted), "total": len(wanted)}, ocr_note=ocr_fallback.summary(outcome))
    except (llm.AIError, SoftTimeLimitExceeded):
        raise
    except Exception:  # noqa: BLE001 - OCR is a fallback; the analysis must go on without it
        log.exception("The OCR fallback failed; the analysis goes on without it")
        db.rollback()
        # The pages it had considered still say what happened to them (the states read so far, or that the step stopped).
        pages = {sheet.id: page for sheet, page in planned}
        for sheet in wanted:
            pages[sheet.id].ocr = states.get(sheet.id) or ocr_fallback.failed_state("the OCR step stopped early")
        db.commit()


NO_TEXT_WARNING = ("This page looks like it holds wall types, but it has no readable text, so none could be read. "
                   "Add its wall types by hand, or upload a PDF whose text can be read.")


def _read_page_types(db: Session, run: AiRun, provider, plan: PlanFile, sheet: Sheet, page: WallPage, lines: list[dict],
                     note: str | None = None, *, preserve: bool = False) -> None:
    """Save the wall types printed on one page.

    A page with no text (a picture, or text drawn as lines) has nothing the text rules can read. That must not stop the
    whole PDF: the page says so in a warning, keeps no wall types, and the other pages go on."""
    flagged = bool((page.classification or {}).get("has_wall_types"))
    if not lines:
        page.wall_types, page.catalog_stage = (page.wall_types or []) if preserve else [], "ready"
        page.catalog_warning = _join_warnings(note, NO_TEXT_WARNING if flagged else None)
        db.commit()
        return
    options = {} if flagged else {"specified_only": True}
    with Image.open(sheet.image_path) as image:
        types, usage = _call(db, run, "jev", lambda *args: provider.extract_wall_types(*args, **options),
                             image, lines, sheet.page_index + 1)
    records = [{
        **record, "file_id": plan.id, "sheet_id": sheet.id, "page_number": sheet.page_index + 1,
        "model": usage.get("model"), "processed_at": now().isoformat(),
    } for record in types]
    _assign_colors(db, run.project_id, records)
    page.wall_types, page.catalog_stage = merge_definitions(page.wall_types or [], records) if preserve else records, "ready"
    page.catalog_warning = _join_warnings(note, usage.get("extraction_warning"))
    db.commit()


def _classify_chunk(db: Session, run: AiRun, provider, chunk: list[tuple], lines_of: dict, hints: dict) -> dict:
    """What each page of the chunk is: {sheet id: (classification, usage) or the AIError}.

    Jev looks at every page: the whole sheet picture, its PDF and OCR text, and what the saved context knows about it.
    No text rule and no other model decides a page's kind; those rules only run on Jev's answer."""
    def classify(path, lines, number, hint):
        with Image.open(path) as image:
            return provider.classify_page(image, lines, number, hint)

    results = _call_many(db, run, "jev", classify, [(sheet.image_path, lines_of[sheet.id], sheet.page_index + 1,
                                                     hints.get(sheet.id, ""))
                                                    for _, sheet, _ in chunk])
    return {sheet.id: result for (_, sheet, _), result in zip(chunk, results)}


def _catalog_job(run: AiRun, db: Session) -> None:
    from app.services.ai import wall_pipeline_providers as provider

    plan = db.get(PlanFile, run.file_id)
    if not plan or plan.status != "ready":
        raise llm.AIError("The PDF must finish rendering before wall analysis.")
    if not configured("jev"):
        raise llm.AIError("Configure the TypeSafe Jev key and turn off AI mock mode.")
    rows = _sheet_rows(db, project_id=run.project_id, file_id=plan.id).all()
    if not rows:  # a page that could not be rendered is left out; the others are analyzed
        raise llm.AIError("Some PDF pages are unavailable. Verify the rendered upload before analyzing it.")
    planned = []
    for sheet, page in rows:
        if page is None:
            page = WallPage(sheet_id=sheet.id)
            db.add(page)
        planned.append((sheet, page))
    db.commit()
    refresh_pages = set((run.result or {}).get("rescan_pages") or [])
    refreshed = set((run.result or {}).get("rescan_completed") or [])
    classified_rescan = set((run.result or {}).get("rescan_classified") or [])
    selected_pages = [(sheet, page) for sheet, page in planned if not refresh_pages or sheet.id in refresh_pages]
    if refresh_pages and not (run.result or {}).get("context_refreshed"):
        from app.services.context.indexing import index_saved_pdf

        if not index_saved_pdf(plan.id, force=True, page_ids=sorted(refresh_pages)):
            raise llm.AIError("The PDF context could not be refreshed or another read is active. Retry the rescan.")
        run.result = {**run.result, "context_refreshed": True}
        db.commit()
    with fitz.open(plan.path) as document:
        budget, notes = ocr_fallback.OcrBudget(), {}
        # Pages with no text layer (outlined text, pictures) are read with OCR first, inside a budget, so the page
        # analysis below sees their text. A page whose title block gave no sheet number is read now; floor plans,
        # legends and wall-information pages are read once the analysis has told which pages they are.
        _ocr_pass(db, run, document, selected_pages, budget, notes, after_classification=False)
        todo = [(index, sheet, page) for index, (sheet, page) in enumerate(planned)
                if (sheet.id in refresh_pages - classified_rescan if refresh_pages
                    else page.classification is None or _legacy_scale_demoted(page))]
        def readable_text(sheet: Sheet) -> list[dict]:
            try:
                return jev_page_lines(sheet, document)
            except SoftTimeLimitExceeded:
                raise
            except Exception:  # noqa: BLE001 - one damaged page must not stop the others: it is read from its picture
                log.exception("The text of sheet %s could not be read", sheet.id)
                return []

        lines_of = {sheet.id: readable_text(sheet) for _, sheet, _ in todo}
        hints = _context_hints([sheet for _, sheet, _ in todo])
        # Jev reads every page of the PDF; its answers are the only page kinds. Pages go a few at a time (ai_parallel).
        asked = list(todo)
        answers: dict[str, object] = {}
        step = max(1, settings.ai_parallel)
        for k in range(0, len(asked), step):
            chunk = asked[k:k + step]
            _stage(db, run, "page_classification", progress={"completed": chunk[0][0], "total": len(planned)})

            answers.update(_classify_chunk(db, run, provider, chunk, lines_of, hints))
        first_failure: Exception | None = None
        for index, sheet, page in todo:
            page.catalog_stage, page.catalog_error = "page_classification", None
            _stage(db, run, "page_classification", progress={"completed": index, "total": len(planned)})
            try:
                answer = answers[sheet.id]
                if isinstance(answer, Exception):
                    raise answer
                outcome, usage = answer
                printed_plan = classify_page_from_text(lines_of[sheet.id], sheet.number, sheet.title)
                if printed_plan and printed_plan.get("kind") == FLOOR_PLAN and outcome.get("kind") != FLOOR_PLAN:
                    # A readable drawing title and its page identity are direct evidence. Keep a vision-model miss
                    # from hiding a real floor plan just because the scale is absent or outside the title block.
                    outcome = {**outcome, **printed_plan,
                               "has_wall_types": bool(outcome.get("has_wall_types") or printed_plan.get("has_wall_types")),
                               "evidence": {**(outcome.get("evidence") or {}), **printed_plan.get("evidence", {})}}
                retrying_legacy = _legacy_scale_demoted(page)
                outcome = require_printed_scale(outcome, lines_of[sheet.id])
                outcome = demote_non_wall_sheet(outcome, sheet.title)  # an egress sheet or a details sheet is not one either
                outcome = demote_other_trade_sheet(outcome, sheet.number)  # an E/FA/M/P/S sheet is not one either
                page.classification = {**outcome, "model": usage.get("model"), "processed_at": now().isoformat()}
                if retrying_legacy and outcome["kind"] == FLOOR_PLAN and sheet.id not in refresh_pages:
                    # This page was previously excluded solely because its scale had not been read. Its own schedule
                    # can now contribute definitions when the catalog is rebuilt.
                    page.wall_types = None
                if outcome["kind"] == FLOOR_PLAN:
                    db.refresh(sheet, with_for_update=True)
                    verify_sheet_from_pdf(db, sheet, document[sheet.page_index])
                # The catalog holds the legends of the wall information pages and nothing else. Sections, details and
                # notes mention wall tags in passing; those mentions are not definitions, so those pages are not read.
                # A floor plan that prints a wall legend is read too, whether or not the model flagged it.
                reads_tags = (bool(outcome.get("has_wall_types"))
                              or outcome["kind"] == FLOOR_PLAN and _prints_wall_legend(lines_of[sheet.id])
                              or _has_wall_definition_candidates(provider, lines_of[sheet.id]))
                page.catalog_stage = "wall_information" if reads_tags else "ready"
                if not reads_tags and sheet.id not in refresh_pages:
                    page.wall_types = []
                if sheet.id in refresh_pages:
                    classified_rescan.add(sheet.id)
                    run.result = {**run.result, "rescan_classified": sorted(classified_rescan)}
                db.commit()
            except Exception as exc:
                db.rollback()
                page.catalog_error = str(exc)[:1000] if isinstance(exc, llm.AIError) else "Page classification failed."
                db.commit()
                if isinstance(exc, SoftTimeLimitExceeded):
                    raise
                first_failure = first_failure or exc  # the other pages are still saved: a retry reads only the missed ones
        _ocr_pass(db, run, document, selected_pages, budget, notes, after_classification=True)
        for index, (sheet, page) in enumerate(planned):
            if refresh_pages and sheet.id not in refresh_pages:
                continue
            retry_empty_extraction = bool(page.catalog_warning and "No wall tag rows could be read" in page.catalog_warning)
            refreshing = sheet.id in refresh_pages - refreshed
            if refreshing and page.catalog_error and page.catalog_stage == "page_classification":
                continue
            lines = jev_page_lines(sheet, document) if refreshing else None
            if refreshing and not (page.classification or {}).get("has_wall_types") and not _has_wall_definition_candidates(provider, lines):
                refreshed.add(sheet.id)
                run.result = {**run.result, "rescan_completed": sorted(refreshed)}
                db.commit()
                continue
            if (page.wall_types is not None and not retry_empty_extraction and not refreshing) or page.classification is None:
                continue
            page.catalog_stage, page.catalog_error = "wall_information", None
            _stage(db, run, "wall_information", progress={"completed": index, "total": len(planned)})
            try:
                previous = list(page.wall_types or [])
                _read_page_types(db, run, provider, plan, sheet, page, jev_page_lines(sheet, document),
                                 notes.get(sheet.id), **({"preserve": True} if refreshing else {}))
                if refreshing:
                    if configured("gemini"):
                        with Image.open(sheet.image_path) as image:
                            recovered, usage = _call(db, run, "gemini", provider.recheck_wall_types,
                                                     image, jev_page_lines(sheet, document), sheet.page_index + 1)
                        recovered = [{**record, "file_id": plan.id, "sheet_id": sheet.id,
                                      "page_number": sheet.page_index + 1, "model": usage.get("model"),
                                      "processed_at": now().isoformat()} for record in recovered]
                        _assign_colors(db, run.project_id, recovered)
                        page.wall_types = merge_definitions(page.wall_types or [], recovered)
                    current_types = list(page.wall_types or [])
                    page.wall_types = merge_definitions(previous, current_types)
                    added = len(page.wall_types) - len(merge_definitions([], previous))
                    refreshed.add(sheet.id)
                    run.result = {**run.result, "rescan_completed": sorted(refreshed),
                                  "rescan_added": (run.result or {}).get("rescan_added", 0) + added}
                    db.commit()
            except Exception as exc:
                db.rollback()
                page.catalog_error = str(exc)[:1000] if isinstance(exc, llm.AIError) else "Wall information extraction failed."
                db.commit()
                if isinstance(exc, SoftTimeLimitExceeded):
                    raise
                first_failure = first_failure or exc
    # Wall heights are not measured here: no model reads the sections during the analysis. The estimator asks for a
    # measurement one wall type at a time from the chatbot (POST /sheets/{id}/section-heights).
    _save_definition_links(db, run, selected_pages)
    if not refresh_pages:
        _mark_all_floor_plans(run, db, planned, partial=first_failure is not None)
    if refresh_pages:
        run.result = {**run.result, "rescan_report":
                      f"Rechecked {len(refreshed)} pages; recovered {(run.result or {}).get('rescan_added', 0)} "
                      "distinct wall definitions. Exact duplicates were merged; earlier source definitions were retained."}
        db.commit()
    if first_failure:  # everything else is done and saved; the run says what failed, and a retry reads only that
        raise first_failure
    _stage(db, run, "wall_identification", progress={"completed": len(planned), "total": len(planned)})


def _prints_wall_legend(lines: list[dict]) -> bool:
    return any(len(line["text"].strip()) <= 80 and WALL_TABLE.search(line["text"]) for line in lines)


def merge_definitions(previous: list[dict], current: list[dict]) -> list[dict]:
    """Only equal tag and specification text are duplicates. Distinct printed specifications keep their evidence."""
    merged = {}
    for entry in [*previous, *current]:
        key = (tag_key(entry["tag"]), " ".join(str(entry.get("description") or "").casefold().split()))
        merged[key] = entry
    return list(merged.values())


def _save_definition_links(db: Session, run: AiRun, planned: list) -> None:
    from app.core.context_db import ContextSessionLocal, init_context_database
    from app.services.ai.assistant_retrieval import linked_page_evidence

    if not init_context_database():
        return
    try:
        files = [key for (key,) in db.query(PlanFile.id).filter_by(project_id=run.project_id, archived_at=None)]
        with ContextSessionLocal() as context:
            for sheet, page in planned:
                if not page.wall_types:
                    continue
                links = linked_page_evidence(context, files, [sheet.id])
                # Page text is stored once in document context. Definitions retain links instead of copies of it.
                page.wall_types = [{**entry, "related_sheet_ids": [link["sheet_id"] for link in links]}
                                   for entry in page.wall_types]
        db.commit()
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        db.rollback()
        log.exception("Referenced wall information could not be refreshed")


def _has_wall_definition_candidates(provider, lines: list[dict]) -> bool:
    """Catch a wall assembly table even when its title block or headings do not say "wall schedule"."""
    if not lines:
        return False
    try:
        return any(provider.wall_evidence(provider._clean_description(item))
                   for item in provider._all_legend_candidates(lines))
    except (KeyError, TypeError, ValueError):
        # A malformed text box should not prevent the rest of the PDF from being classified.
        log.exception("Could not inspect a possible wall definition table")
        return False


def _legacy_scale_demoted(page: WallPage) -> bool:
    classification = page.classification or {}
    evidence = classification.get("evidence") or {}
    return (classification.get("kind") != FLOOR_PLAN and evidence.get("was") == FLOOR_PLAN
            and evidence.get("printed_scale") is False
            and "No scale is printed on this page" in (classification.get("reason") or ""))


def catalog_retry_pages(db: Session, plan: PlanFile) -> int:
    """Previously excluded scale-demoted plans and wall schedules whose printed rows were unreadable."""
    rows = _sheet_rows(db, project_id=plan.project_id, file_id=plan.id).all()
    return sum(1 for _, page in rows if page is not None and (
        _legacy_scale_demoted(page)
        or bool(page.catalog_warning and "No wall tag rows could be read" in page.catalog_warning)))


PARTIAL = "partial_catalog"  # in a page's coverage: searched while some page of the PDF could not be read


def _floor_plans(rows) -> list[tuple[Sheet, WallPage]]:
    return [(sheet, page) for sheet, page in rows
            if page is not None and (page.classification or {}).get("kind") == FLOOR_PLAN]


def unsearched_plans(db: Session, plan: PlanFile) -> list[tuple[Sheet, WallPage]]:
    """This PDF's scale-verified floor plans whose tags are ready to search."""
    rows = _sheet_rows(db, project_id=plan.project_id, file_id=plan.id).all()
    left = [(sheet, page) for sheet, page in _floor_plans(rows)
            if page.detected_at is None and scale_verified(sheet)]
    return left if left and catalog(db, left[0][0]) else []


def _waiting_elsewhere(db: Session, project_id: str, file_id: str) -> list[tuple[Sheet, WallPage]]:
    """Floor plans of the project's other analyzed PDFs that were never tried: when their PDF was analyzed there were
    no wall types yet (the legend is in another PDF)."""
    left = [(sheet, page) for sheet, page in _floor_plans(_sheet_rows(db, project_id=project_id).all())
            if sheet.file_id != file_id and page.detected_at is None
            and scale_verified(sheet)
            and not (page.catalog_warning or "").startswith(MARK_FAILED)]
    done = {key for key in {sheet.file_id for sheet, _ in left}
            if (run := latest_run(db, file_id=key)) and run.status == "done"}
    return [(sheet, page) for sheet, page in left if sheet.file_id in done]


def _stalled(run: AiRun) -> bool:
    """True when the worker lost this run (the same limits as routers.ai.clear_stuck; nothing is changed here)."""
    from app.routers.ai import STUCK_QUEUED, STUCK_RUNNING

    updated = run.updated_at
    if updated is None or run.status not in ACTIVE:
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return now() - updated > (STUCK_RUNNING if run.status == "running" else STUCK_QUEUED)


def _analysis_going(db: Session, project_id: str) -> bool:
    files = db.query(PlanFile.id).filter(PlanFile.project_id == project_id, PlanFile.archived_at.is_(None))
    return any((run := latest_run(db, file_id=key)) and run.status in ACTIVE and not _stalled(run) for (key,) in files)


def classification_stopped(db: Session, plan: PlanFile) -> str | None:
    """Why the pages of this rendered PDF that are not classified will not be classified by themselves (the analysis
    failed, was lost, or was never started), or None while it may still happen."""
    from app.services.documents.pdf_processing import work_is_overdue

    run = latest_run(db, file_id=plan.id)
    if run is None:
        if not configured("jev"):
            return "The wall analysis is not set up on this server."
        return "The wall analysis was never started." if work_is_overdue(db, plan) else None
    if run.status in ACTIVE:
        return "The worker did not finish this job." if _stalled(run) else None
    return run.error or ("The analysis failed." if run.status == "failed"
                         else "The analysis ended without reading every page.")


def unclassified_pages(db: Session, plan: PlanFile) -> int:
    rows = _sheet_rows(db, project_id=plan.project_id, file_id=plan.id).all()
    return sum(1 for _, page in rows if page is None or page.classification is None or _legacy_scale_demoted(page))


def tag_search_state(db: Session, plan: PlanFile) -> tuple[str, str]:
    """The processing gate's tag search step for one rendered PDF: ("done" | "running" | "failed", message).

    "failed" does not keep the plans locked (see pdf_processing.processing_state). Nothing here starts any work."""
    rows = _sheet_rows(db, project_id=plan.project_id, file_id=plan.id).all()
    plans = _floor_plans(rows)
    unsearched = [(sheet, page) for sheet, page in plans if page.detected_at is None]
    awaiting_scale = [(sheet, page) for sheet, page in unsearched if not scale_verified(sheet)]
    searchable = [(sheet, page) for sheet, page in unsearched if scale_verified(sheet)]
    searched = len(plans) - len(unsearched)
    run = latest_run(db, file_id=plan.id)
    stalled = bool(run and _stalled(run))
    classified = all(page is not None and page.classification is not None for _, page in rows)
    types_read = classified and all(page.wall_types is not None for _, page in rows)
    retry = "The floor plans can still be opened. Retry the analysis on the project page."
    if run and run.status in ACTIVE and not stalled:
        if not types_read:
            return "running", "Waiting for the pages and wall types to be read"
        if not searchable and awaiting_scale:
            return "running", f"Waiting for a verified scale on {len(awaiting_scale)} floor plan(s) before searching tags"
        if not unsearched:
            others = len(_waiting_elsewhere(db, plan.project_id, plan.id))
            if others:
                return "running", f"Finding wall tags: {others} floor plans of other PDFs left"
        return "running", f"Finding wall tags: {searched} of {len(plans) - len(awaiting_scale)} scale-verified floor plans"
    active_sheet_runs = [(sheet, latest_run(db, sheet_id=sheet.id)) for sheet, _ in plans]
    active_sheet_runs = [(sheet, item) for sheet, item in active_sheet_runs if item and item.status in ACTIVE]
    if active_sheet_runs:
        sheet, active = active_sheet_runs[0]
        if not _stalled(active):
            return "running", f"Running wall takeoff on floor plan page {sheet.page_index + 1}"
        return "failed", f"Wall takeoff on page {sheet.page_index + 1} did not finish. Retry Run Takeoff on that page."
    failed = stalled or bool(run and run.status == "failed")
    reason = "The worker did not finish this job." if stalled else (run and run.error) or "The analysis failed."
    if not classified:
        stopped = classification_stopped(db, plan)
        if stopped:
            return "failed", f"Wall tags were not searched: {stopped[:300]} Retry the analysis on the project page."
        return "running", "Waiting for the pages to be classified"
    unreadable = [page.catalog_warning for _, page in rows if page and page.catalog_warning
                  and "No wall tag rows could be read" in page.catalog_warning]
    if unreadable:
        return "failed", f"Wall type information was present but could not be read: {unreadable[0][:300]} Retry the analysis on the project page."
    if not plans:
        return "done", "No floor plans in this PDF, so there are no tags to find"
    if not unsearched:
        return "done", f"Wall tags searched on all {len(plans)} floor plans"
    if not catalog(db, (searchable or unsearched)[0][0]) and (types_read or not failed):
        return "done", "No wall types were found in this PDF, so there are no wall tags to find."
    if not searchable:
        return "done", f"Tag search is waiting for a verified scale on {len(awaiting_scale)} floor plan(s). Set the scale and run takeoff to find their wall tags."
    if failed:
        return "failed", f"Wall tags were found on {searched} of {len(plans)} floor plans: {reason[:300]} {retry}"
    warnings = [page.catalog_warning for _, page in unsearched if (page.catalog_warning or "").startswith(MARK_FAILED)]
    if run and not warnings and _analysis_going(db, plan.project_id):
        return "done", f"{len(unsearched)} floor plans will be searched with the PDF being processed"
    pages = ", ".join(str(sheet.page_index + 1) for sheet, _ in searchable[:12]) + (" and more" if len(searchable) > 12 else "")
    detail = f" ({warnings[0][len(MARK_FAILED):][:200]})" if warnings else ""
    return "failed", f"Wall tags could not be found on page(s) {pages}{detail}. {retry}"


def _mark_all_floor_plans(run: AiRun, db: Session, planned: list[tuple[Sheet, WallPage]],
                          partial: bool = False) -> None:
    """Find catalog tags on scale-verified floor plans while the PDF is processed. Unscaled plans wait for Run Takeoff.
    A page already searched is never searched again.

    The plans are searched a few at a time (the model's answer is the wait). A floor plan that cannot be read does not
    stop the others; its warning says what to do. With ``partial`` (a page of the PDF could not be read, so a legend may
    be missing) the pages say so and are searched again by the retry, which only adds marks.
    """
    plans = [(sheet, page) for sheet, page in _floor_plans(planned)
             if scale_verified(sheet)
             and (page.detected_at is None or (page.detection_coverage or {}).get(PARTIAL))]
    plans += _waiting_elsewhere(db, run.project_id, run.file_id)
    # With no wall types there is nothing to search for, and the pages must stay unsearched for when there are.
    if not plans or not catalog(db, plans[0][0]):
        return

    def warn(sheet: Sheet, problem: str) -> None:
        db.rollback()
        page = db.get(WallPage, sheet.id)
        page.catalog_warning = f"{MARK_FAILED}{problem[:300]}"
        db.commit()

    step = max(1, settings.ai_parallel)
    for k in range(0, len(plans), step):
        chunk = plans[k:k + step]
        _stage(db, run, "wall_identification", progress={"completed": k, "total": len(plans)})
        ready, inputs = [], []
        for sheet, page in chunk:
            try:  # reads the PDF page and its text; a damaged page is warned about, the others go on
                inputs.append(_detect_inputs(db, sheet))
                ready.append((sheet, page))
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("Floor plan %s could not be prepared for tag marking", sheet.id)
                warn(sheet, f"this page could not be read ({type(exc).__name__})")
        results = _call_many(db, run, "jev", _locate, inputs)
        for (sheet, page), result in zip(ready, results):
            if isinstance(result, llm.AIError):
                warn(sheet, str(result))
                continue
            try:
                detections, usage = result
                if partial:
                    usage = {**usage, "coverage": {**(usage.get("coverage") or {}), PARTIAL: True}}
                _apply_detections(run, db, sheet, page, detections, usage)
            except llm.AIError as exc:  # for example more tags than the configured limit: this plan only
                warn(sheet, str(exc))
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:  # noqa: BLE001 - one plan that cannot be saved must not stop the others
                log.exception("The tags of floor plan %s could not be saved", sheet.id)
                warn(sheet, f"its marks could not be saved ({type(exc).__name__})")


def _load_floor_plan(run: AiRun, db: Session) -> tuple[Sheet, WallPage]:
    sheet = db.get(Sheet, run.sheet_id)
    page = db.get(WallPage, run.sheet_id)
    source = latest_run(db, file_id=sheet.file_id) if sheet else None
    # A run that failed on another page still searched this one: its walls can be worked on.
    if not source or not (source.status == "done" or (source.status == "failed" and page and page.detected_at)):
        raise llm.AIError("Finish wall information analysis for this PDF before identifying walls.")
    if not page or (page.classification or {}).get("kind") != FLOOR_PLAN:
        raise llm.AIError("Wall annotations are available on classified floor plans only.")
    return sheet, page


def _text_source(sheet: Sheet, document: fitz.Document) -> tuple[list[dict], str | None]:
    """The sheet's text lines and where they came from: the PDF text layer, cached OCR, or nothing."""
    return ocr_fallback.text_lines(sheet, document)


def _definition_regions(types: list[dict], sheet: Sheet) -> list[list[float]]:
    """Rows of this sheet's own legend or schedule: a tag printed there is a definition, not a callout."""
    return [line["box"] for entry in types if entry.get("sheet_id") == sheet.id
            for line in (entry.get("evidence") or {}).get("lines", []) if line.get("box")]


def _detect_inputs(db: Session, sheet: Sheet) -> tuple:
    """What the tag search needs for one floor plan (read on the caller's thread: it uses the database and the PDF)."""
    types = catalog(db, sheet)
    plan = db.get(PlanFile, sheet.file_id)
    with fitz.open(plan.path) as document:
        lines, source = _text_source(sheet, document)
    # Marks land on the printed tag callouts of every extracted wall tag, not on guessed wall runs. Every catalog tag
    # is searched, numbered ones ("1", "10") too: tag_locator keeps a bare number only where it is printed alone and
    # Jev confirms it is a wall-type callout, not a room number, grid bubble or detail mark.
    return sheet.image_path, lines, types, source, _definition_regions(types, sheet)


def _locate(path: str, lines, searchable, source, regions):
    from app.services.ai import tag_locator

    with Image.open(path) as image:
        return tag_locator.locate_tags(image, lines, searchable, source, regions)


def _detect(run: AiRun, db: Session, sheet: Sheet, page: WallPage, image: Image.Image) -> None:
    """Search one floor plan now (a rescan) and keep what is found."""
    _stage(db, run, "wall_identification")
    from app.services.ai import tag_locator

    _, lines, searchable, source, regions = _detect_inputs(db, sheet)
    detections, usage = _call(db, run, "jev", tag_locator.locate_tags, image, lines, searchable, source, regions)
    _apply_detections(run, db, sheet, page, detections, usage)


STALE = "stale_on_rescan"
PENDING = "rescan_pending"  # in the page's coverage: what the rescan changed, and what it retires if it completes
SCORE_MARGIN = 0.2  # a score this close under its floor is within the model's run-to-run noise
UNCHECKED = ("Not checked by Claude: this mark was already on the page and the rescan did not change it. "
             "Request reverification to check it.")
DEFINITION_FIELDS = ("description", "material", "thickness", "assembly", "category")


def _untouched(wall: WallInstance) -> bool:
    """A mark no person has decided anything about: the app may refresh or retire it on a rescan."""
    return (wall.review_status == "pending" and not wall.review_type
            and not any(event.get("user_id") for event in wall.history or []))


def _retired(wall: WallInstance) -> bool:
    """A mark a rescan retired (not one the estimator removed)."""
    return wall.review_status == "removed" and bool(wall.history) and wall.history[-1].get("action") == STALE


def _scored_out_narrowly(wall: WallInstance, tag: str | None, coverage: dict) -> bool:
    """Was this callout read again and left out only by a model score at or near its floor (or never scored)? The score
    jitters from run to run, so that says nothing new about the mark."""
    return any(tag_key(row.get("tag")) == tag_key(tag)
               and same_detection_box(wall.detection.get("detection_box"), row.get("box"))
               and (row.get("probability") is None or row["probability"] >= row["floor"] - SCORE_MARGIN)
               for row in coverage.get("below_floor") or [])


def _stale_marks(walls: list[WallInstance], found: set[int], by_tag: dict, usage: dict) -> list[dict]:
    """The marks a rescan found the plan no longer supports: the tag left the wall-type list, or a callout read from the
    page text is not read any more. None when the search was incomplete or there is no wall-type list to compare with,
    and never a mark a person reviewed. They are only retired once the whole rescan run has succeeded."""
    coverage = usage.get("coverage") or {}
    if not by_tag or coverage.get("verification_warning") or coverage.get("search_warning"):
        return []
    stale = []
    for wall in walls:
        if id(wall) in found or not _untouched(wall):
            continue
        tag = (wall.wall_type or {}).get("tag") or wall.detection.get("tag")
        listed = tag_key(tag) in by_tag
        # A mark the model boxed on the picture may simply be missed on a second look, so it goes only with its tag.
        from_text = (wall.detection.get("evidence") or {}).get("source") in ("text", "ocr")
        if listed and (not from_text or _scored_out_narrowly(wall, tag, coverage)):
            continue
        stale.append({"id": wall.id, "tag": tag, "reason": "The tag is no longer on the wall-type list." if not listed
                      else "The rescan did not read this callout again."})
    return stale


def _rescan_pending(page: WallPage) -> dict:
    return (page.detection_coverage or {}).get(PENDING) or {}


def _finish_rescan(db: Session, run: AiRun, page: WallPage) -> None:
    """Retire the stale marks, now that the rescan has completed (a mark reviewed in the meantime stays)."""
    pending = _rescan_pending(page)
    if not (run.result or {}).get("rescan") or not pending.get("retire"):
        return
    for row in pending["retire"]:
        wall = db.get(WallInstance, row["id"])
        if wall and _untouched(wall):
            add_event(wall, None, STALE, tag=row["tag"], reason=row["reason"], previous_verification=wall.verification)
            wall.review_status = "removed"
    page.detection_coverage = {**page.detection_coverage, PENDING: {**pending, "retire": []}}
    db.commit()


def _apply_detections(run: AiRun, db: Session, sheet: Sheet, page: WallPage, detections: list, usage: dict) -> None:
    types = catalog(db, sheet)
    if len(detections) > settings.wall_check_max_walls:
        raise llm.AIError(f"This floor plan exceeds the configured {settings.wall_check_max_walls}-wall limit.")
    by_tag = {tag_key(entry["tag"]): entry for entry in types}
    rescan = bool((run.result or {}).get("rescan"))
    existing = db.query(WallInstance).filter_by(sheet_id=sheet.id).all()
    before, found, changed = list(existing), set(), []
    position = max((wall.position for wall in existing), default=-1) + 1
    for detection in detections:
        match = by_tag.get(tag_key(detection.get("tag")))
        payload = {"tag": detection.get("tag"), "detection_box": detection.get("detection_box"),
                   "detection_paths": detection.get("detection_paths") or [],
                   "confidence": detection.get("confidence"), "evidence": detection.get("evidence"),
                   "requires_review": bool(detection.get("requires_review")), "model": usage.get("model")}
        previous = next((wall for wall in existing if (
            not match or not wall.wall_type or tag_key(wall.wall_type["tag"]) == tag_key(match["tag"])
        ) and same_detection_box(wall.detection.get("detection_box"), payload["detection_box"])), None)
        if previous:
            found.add(id(previous))
            if rescan and _retired(previous):  # read again: the mark comes back
                add_event(previous, None, "restored_on_rescan")
                previous.review_status = "pending"
            if match and not previous.wall_type and not previous.review_type and previous.review_status == "pending":
                previous.wall_type = match
                previous.detection = {**previous.detection, "rescan_evidence": payload}
                add_event(previous, None, "tag_matched_on_rescan", tag=match["tag"],
                          previous_verification=previous.verification)
                previous.verification = None
                changed.append(previous)
            elif rescan and match and previous.wall_type and _untouched(previous) and any(
                    previous.wall_type.get(key) != match.get(key) for key in DEFINITION_FIELDS):
                # The legend was read again and says something else about this wall type: take the new definition.
                add_event(previous, None, "definition_updated_on_rescan", tag=match["tag"],
                          previous_type=previous.wall_type, previous_verification=previous.verification)
                previous.wall_type = match
                previous.verification = None
                changed.append(previous)
            continue
        wall = WallInstance(sheet_id=sheet.id, position=position, wall_type=match, detection=payload)
        db.add(wall)
        existing.append(wall)
        changed.append(wall)
        found.add(id(wall))
        position += 1
    page.detected_at, page.detection_model = now(), usage.get("model")
    page.detection_coverage = usage.get("coverage")
    if (page.catalog_warning or "").startswith(MARK_FAILED):
        page.catalog_warning = None
    if rescan:
        db.flush()  # new marks get their ids
        page.detection_coverage = {**(usage.get("coverage") or {}), PENDING: {
            "changed": [wall.id for wall in changed], "retire": _stale_marks(before, found, by_tag, usage)}}
        run.result = {**run.result, "rescan_complete": True}
    db.commit()


def _verified_scale(db: Session, run: AiRun, sheet: Sheet) -> bool:
    db.refresh(sheet)
    if scale_verified(sheet):
        return True
    run.status = "paused"
    _stage(db, run, "scale_verification")
    return False


def check_saved_pdf_scale(db: Session, sheet: Sheet) -> None:
    earlier = sheet.scale_verification if isinstance(sheet.scale_verification, dict) else None
    if scale_verified(sheet) or (sheet.scale_verification is not None and (earlier or {}).get("method") != "unresolved"):
        return
    if earlier and earlier.get("reason") == "The original PDF page is unavailable.":
        return
    plan = db.get(PlanFile, sheet.file_id)
    if not plan:
        sheet.scale_verification = {"method": "unresolved", "reason": "The original PDF page is unavailable."}
        return
    try:
        with fitz.open(plan.path) as document:
            verify_sheet_from_pdf(db, sheet, document[sheet.page_index])
    except (OSError, RuntimeError, IndexError):
        sheet.scale_verification = {"method": "unresolved", "reason": "The original PDF page is unavailable."}


def _provider_wall(wall: WallInstance) -> dict:
    effective = wall.review_type or wall.wall_type
    return {**_wall_output(wall), "tag": (effective or {}).get("tag", wall.detection.get("tag")),
            "wall_type": effective}


def _batches(walls: list[WallInstance]):
    for offset in range(0, len(walls), BATCH_SIZE):
        yield walls[offset:offset + BATCH_SIZE]


def _trace_vector(db: Session, sheet: Sheet, pending: list[WallInstance]) -> dict[str, dict | None]:
    """Wall geometry for each pending wall from the PDF's vector drawing, at no AI cost. Empty on scans."""
    from app.services.detection import tag_walls

    tags = [{"id": wall.id, "box": wall.detection.get("detection_box")} for wall in pending
            if wall.detection.get("detection_box")]
    plan = db.get(PlanFile, sheet.file_id)
    if not tags or not plan or not sheet.pixels_per_foot:
        return {}
    try:
        with fitz.open(plan.path) as document:
            page = document[sheet.page_index]
            if not tag_walls.is_vector_page(page):
                return {}
            return tag_walls.trace_tags(page, sheet.dpi, sheet.pixels_per_foot, tags)
    except (OSError, RuntimeError, IndexError, ValueError):
        return {}


def _geometry_annotation(result: dict, **extra) -> dict:
    keys = ("boundaries", "centerline", "confidence", "reason", "method")
    return {**{key: result[key] for key in keys if key in result}, "model": "vector-geometry",
            "processed_at": now().isoformat(), **extra}


def _resolve_ambiguous(db: Session, run: AiRun, image: Image.Image, wall: WallInstance, result: dict) -> dict:
    """Let a cheap crop call pick among close candidate walls; never fail the run because of it."""
    annotation = _geometry_annotation(result)
    candidates = result.get("candidates") or []
    review = "The tag could not be tied to one wall; review this annotation."
    from app.services.ai import wall_choice

    tag = ((wall.review_type or wall.wall_type) or {}).get("tag", wall.detection.get("tag"))
    # Gemini first, a small Claude model second. A provider that fails three times is not retried for this run.
    failures = getattr(run, "_choice_failures", None)
    if failures is None:
        failures = run._choice_failures = {}
    index, usage, answered = None, None, False
    for provider_name, func in (("gemini", wall_choice.choose_wall), ("claude", wall_choice.choose_wall_claude)):
        if failures.get(provider_name, 0) >= 3 or not configured(provider_name) or not candidates:
            continue
        try:
            index, usage = _call(db, run, provider_name, func, image, wall.detection.get("detection_box"), tag, candidates)
            answered = True
            break
        except llm.AIError as exc:
            if "budget" in str(exc).lower():
                raise
            failures[provider_name] = failures.get(provider_name, 0) + 1
    if not answered:
        return {**annotation, "confidence": min(annotation.get("confidence") or 0.3, 0.3), "reason": review}
    model = (usage or {}).get("model") or "gemini-choice"
    if index is None or not 0 <= index < len(candidates):
        return {**annotation, "confidence": 0.3, "model": model,
                "reason": "The model could not tell which wall the tag names."}
    chosen = candidates[index]
    return {**annotation, **{k: chosen[k] for k in ("boundaries", "centerline") if k in chosen},
            "confidence": 0.8, "model": model, "method": "model_choice",
            "reason": "A model picked this wall from the close candidates around the tag."}


def _annotate(run: AiRun, db: Session, sheet: Sheet, image: Image.Image, walls: list[WallInstance]) -> bool:
    from app.services.ai import wall_pipeline_providers as provider

    pending = [wall for wall in walls if wall.annotation is None]
    _stage(db, run, "gemini_annotation", progress={"completed": len(walls) - len(pending), "total": len(walls)})
    if pending:
        traced = _trace_vector(db, sheet, pending)
        for wall in pending:
            result = traced.get(wall.id)
            if not result:
                continue
            if not _verified_scale(db, run, sheet):
                return False
            if result.get("ambiguous"):
                wall.annotation = _resolve_ambiguous(db, run, image, wall, result)
            else:
                wall.annotation = _geometry_annotation(result)
            db.commit()
        pending = [wall for wall in walls if wall.annotation is None]
        _stage(db, run, "gemini_annotation", progress={
            "completed": len(walls) - len(pending), "total": len(walls),
        })
    if pending and not configured("gemini"):
        raise llm.AIError("Configure GEMINI_API_KEY to continue with wall annotations.")
    failure = None  # a batch that fails does not stop the others; the run reports it once they are done
    for batch in _batches(pending):
        if not _verified_scale(db, run, sheet):
            return False
        try:
            answers, usage = _call(db, run, "gemini", provider.annotate_walls, image, [_provider_wall(w) for w in batch])
        except llm.AIError as exc:
            failure = failure or exc
            continue
        if not _verified_scale(db, run, sheet):
            return False
        for wall in batch:
            if wall.id not in answers:
                failure = failure or llm.AIError("Gemini omitted a wall annotation. Resume to retry the incomplete batch.")
                continue
            wall.annotation = {**answers[wall.id], "model": usage.get("model"), "processed_at": now().isoformat()}
        _stage(db, run, "gemini_annotation", progress={
            "completed": sum(w.annotation is not None for w in walls), "total": len(walls),
        })
    if failure:
        raise failure
    return True


def _review_batch(run: AiRun, db: Session, sheet: Sheet, image: Image.Image, batch: list[WallInstance]):
    from app.services.ai import wall_pipeline_providers as provider

    source_images = {}
    with ExitStack() as stack:
        for wall in batch:
            source_id = ((wall.review_type or wall.wall_type) or {}).get("sheet_id")
            if source_id and source_id not in source_images:
                source = db.get(Sheet, source_id)
                if source and source.project_id == sheet.project_id:
                    source_images[source_id] = stack.enter_context(Image.open(source.image_path))
        return _call(db, run, "claude", provider.verify_walls, image,
                     [_provider_wall(w) for w in batch], source_images)


def _own_issues(wall: WallInstance) -> list[str]:
    """What the app itself knows is open about a mark, without asking a model."""
    effective = wall.review_type or wall.wall_type
    issues = []
    if not effective:
        issues.append("No wall type was supported by the source information.")
    elif effective.get("conflicting_sources"):
        issues.append("The source pages contain conflicting definitions for this tag.")
    current_detection = wall.detection.get("rescan_evidence") or wall.detection
    if current_detection.get("requires_review") and not wall.review_type:
        issues.append("Jev flagged this wall identification for review.")
    if len((wall.annotation or {}).get("boundaries") or []) < 2:
        issues.append("Both wall sides could not be established.")
    return issues


def _skip_unchanged(run: AiRun, db: Session, sheet: Sheet, pending: list[WallInstance]) -> list[WallInstance]:
    """A rescan pays Claude only for the marks it added or changed. The others that were never checked say so (so they
    can still be reviewed, and reverified one at a time)."""
    page = db.get(WallPage, sheet.id)
    scope = _rescan_pending(page) if page else {}
    if run.kind == REVERIFY or not (run.result or {}).get("rescan") or "changed" not in scope:
        return pending
    changed = set(scope["changed"])
    for wall in pending:
        if wall.id not in changed:
            wall.verification = {"status": "needs_review", "reason": UNCHECKED, "issues": _own_issues(wall),
                                 "confidence": None, "model": None, "processed_at": now().isoformat()}
    db.commit()
    return [wall for wall in pending if wall.id in changed]


def _verify(run: AiRun, db: Session, sheet: Sheet, image: Image.Image, walls: list[WallInstance]) -> bool:
    pending = [wall for wall in walls if wall.verification is None or run.kind == REVERIFY]
    pending = _skip_unchanged(run, db, sheet, pending)
    _stage(db, run, "claude_verification", progress={"completed": len(walls) - len(pending), "total": len(walls)})
    if pending and not configured("claude"):
        raise llm.AIError("Configure ANTHROPIC_API_KEY to continue with wall verification.")
    failure = None
    for offset, batch in enumerate(_batches(pending)):
        if not _verified_scale(db, run, sheet):
            return False
        try:
            answers, usage = _review_batch(run, db, sheet, image, batch)
        except llm.AIError as exc:
            failure = failure or exc
            continue
        if not _verified_scale(db, run, sheet):
            return False
        for wall in batch:
            if wall.id not in answers:
                failure = failure or llm.AIError("Claude omitted a wall verification. Resume to retry the incomplete batch.")
                continue
            result = dict(answers[wall.id])
            effective = wall.review_type or wall.wall_type
            issues = [*(result.get("issues") or []), *_own_issues(wall)]
            if issues:
                result["status"], result["issues"] = "needs_review", list(dict.fromkeys(issues))
            wall.verification = {**result, "model": usage.get("model"), "processed_at": now().isoformat()}
            if run.kind == REVERIFY:
                actor = db.get(User, run.created_by) if run.created_by else None
                add_event(wall, actor, "reverified", tag=(effective or {}).get("tag"), verification=wall.verification)
        _stage(db, run, "claude_verification", progress={
            "completed": len(walls) - len(pending) + offset * BATCH_SIZE + len(batch), "total": len(walls),
        })
    if failure:
        raise failure
    return True


def _floor_job(run: AiRun, db: Session) -> None:
    sheet, page = _load_floor_plan(run, db)
    db.refresh(sheet, with_for_update=True)
    check_saved_pdf_scale(db, sheet)
    _stage(db, run, "scale_verification", progress=None)
    if not _verified_scale(db, run, sheet):
        return
    with Image.open(sheet.image_path) as image:
        checkpoint = run.result or {}
        if page.detected_at is None or (checkpoint.get("rescan") and not checkpoint.get("rescan_complete")):
            if not configured("jev"):
                raise llm.AIError("Configure TYPESAFE_API_KEY and turn off AI mock mode to identify walls.")
            _detect(run, db, sheet, page, image)
        if page.red_ready_at is None:
            page.red_ready_at = now()
        _stage(db, run, "red_detection")
        walls = db.query(WallInstance).filter_by(sheet_id=sheet.id).order_by(WallInstance.position).all()
        stale = {row["id"] for row in _rescan_pending(page).get("retire") or []} if checkpoint.get("rescan") else set()
        # No annotation or check is paid for a retired mark, or one this rescan is about to retire.
        walls = [wall for wall in walls if not (_retired(wall) or wall.id in stale)]
        if run.kind == REVERIFY:
            walls = [wall for wall in walls if wall.id == (run.result or {}).get("wall_id")]
            if not walls or not walls[0].annotation:
                raise llm.AIError("That wall has no saved annotation to reverify.")
        if (run.kind == REVERIFY or _annotate(run, db, sheet, image, walls)) and _verify(run, db, sheet, image, walls):
            if run.kind != REVERIFY:
                _finish_rescan(db, run, page)
            _stage(db, run, "estimator_review", progress={"completed": len(walls), "total": len(walls)})


def add_event(wall: WallInstance, actor: User | None, action: str, **details) -> None:
    wall.history = [*wall.history, {
        "at": now().isoformat(), "by": actor.email if actor else "system",
        "user_id": actor.id if actor else None, "action": action, **details,
    }]


def execute(run: AiRun, db: Session) -> None:
    if run.kind == CATALOG:
        _catalog_job(run, db)
    else:
        _floor_job(run, db)
