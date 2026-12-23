"""Automatic OCR for pages that have no usable text, kept inside a budget.

Some plan pages have no text layer because the text is drawn as lines (outlined) or the page is a picture. Such a
page has zero text lines, so its title, wall types and tags cannot be read. PaddleOCR can read it, but it is slow on
a CPU, so it is never run blindly: only pages that matter are read, one page at a time, on a shrunk copy of the sheet,
and each page gives up after `ocr_page_timeout_s`. There is no page cap by default (`ocr_max_pages_per_pdf` = 0). A
page that is not read keeps a plain warning; a skipped or failed OCR never fails the run.

A page is read by PaddleOCR first and by OCRia-nano-1 when that fails (see `ocr.ocr_image`). When both fail the page is
saved with both reasons and left; the estimator can retry it. A crash that kills the worker process is handled by the
notes of `ocr_attempts`: the redelivered task skips the engine that crashed.

Every page OCR considers gets a state (see `read_state`): its status, the reason, the seconds it took, the engine and
the time. The state is saved on the page (`WallPage.ocr`) and shown per page. An estimator can read one page again
from the page list; that runs as a worker task (`retry_page`) with the longer `ocr_retry_timeout_s`.

Results go to the same `<sheet>_ocr.json` cache as scans (`ocr.sheet_ocr`), so a page is never read twice.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import fitz
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.orm import Session

from app.core.config import ocr_task_limits, settings
from app.models import Sheet, WallPage
from app.services.documents import ocr, ocr_attempts
from app.services.documents.ocr import ocr_enabled, sheet_ocr
from app.services.documents.search import page_lines

log = logging.getLogger(__name__)

MIN_TEXT_LINES = 8  # fewer text lines than this on a drawing means the text is outlined or the page is a picture
MATTERING_KINDS = ("floor_plan", "wall_schedule", "legend")  # pages where wall types and tags are read
DEFAULT_NUMBER = "Page "  # a sheet number the title block never gave starts with this

# The per-page statuses the estimator sees. A failed read has the status "could not read" and a plain reason.
READ, CACHED, SKIPPED, TIMED_OUT, FAILED = "read", "read from cache", "skipped: over the per-PDF limit", "timed out", "could not read"
PENDING_GRACE_S = 600  # a retry marked pending for longer than its time limit plus this is treated as lost
# A scanned page (no text layer, only an image) is not read while its PDF renders. It is saved as waiting for OCR, and
# the OCR tasks are queued once the render has finished (queue_scanned_pages), one page at a time.
SCANNED_PENDING = "ocr pending"
SCANNED_REASON = "scanned page, OCR queued"
CORNER_REASON = "title corner, OCR queued"  # an outlined drawing: its title block corner is read by a queued task


def has_drawing(page: fitz.Page) -> bool:
    """Vector drawings or pictures on the page: a blank page or a page of nothing does not need OCR."""
    try:
        if page.get_images():
            return True
        cdrawings = getattr(page, "get_cdrawings", None)
        return bool(cdrawings() if cdrawings else page.get_drawings())
    except Exception:  # noqa: BLE001 - a page that cannot be inspected is treated as having nothing to read
        return False


def needs_ocr(line_count: int, drawing: bool, *, classification: dict | None = None, identified: bool = True) -> str | None:
    """Why this page needs OCR, or None. Pure rule, so it is easy to test.

    A page needs it when it has almost no text lines but is a drawing (so the text is outlined or the page is a
    picture) AND it matters: a floor plan, a page flagged as holding wall types, a legend or schedule, or (before the
    page analysis exists) a page whose title block gave no sheet number or title. A drawing that is neither (a photo,
    a detail sheet with a printed title) is left alone: reading it would only cost time.
    """
    if line_count >= MIN_TEXT_LINES or not drawing:
        return None
    if classification:
        if classification.get("has_wall_types"):
            return "wall_types"
        if classification.get("kind") in MATTERING_KINDS:
            return classification["kind"]
    if not identified:
        return "no_sheet_identity"
    return None


def is_identified(sheet) -> bool:
    """The title block gave this sheet a real number or a title."""
    return bool((sheet.title or "").strip()) or not str(sheet.number or "").startswith(DEFAULT_NUMBER)


def read_title_corner(image_path: str, timeout_s: float | None = None) -> list[dict]:
    """Words in the bottom-right corner of the sheet image (sheet pixels), for the sheet number and title."""
    import cv2

    from app.services.documents.ocr import corner_ocr

    img = cv2.imread(image_path, cv2.IMREAD_COLOR)
    if img is None:
        return []
    limit = settings.ocr_page_timeout_s if timeout_s is None else timeout_s
    with ocr_attempts.page_attempt(image_path, "corner"):
        return corner_ocr(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), limit)


PRIORITY = {"wall_types": 0, "floor_plan": 1, "wall_schedule": 2, "legend": 3, "no_sheet_identity": 4}


def pages_needing_ocr(planned: list, document: fitz.Document, *, after_classification: bool) -> list:
    """The sheets (most important first) that have no usable text and matter.

    Before the page analysis only a page whose title block gave no number or title can be judged (we do not yet know
    what it is). After it, floor plans, wall-information pages, legends and schedules are the pages that matter.
    `planned` is [(Sheet, WallPage)]."""
    wanted = []
    for sheet, page in planned:
        classification = page.classification if after_classification else None
        if after_classification != (page.classification is not None):
            continue
        pdf_page = document[sheet.page_index]
        lines = page_lines(pdf_page, sheet.dpi)
        reason = needs_ocr(len(lines), len(lines) < MIN_TEXT_LINES and has_drawing(pdf_page),
                           classification=classification, identified=after_classification or is_identified(sheet))
        if reason:
            wanted.append((PRIORITY[reason], sheet))
    return [sheet for _, sheet in sorted(wanted, key=lambda item: item[0])]


def fill_identity(sheet, words: list[dict]) -> bool:
    """Give a sheet the number and title OCR read in its title block, when it still has the defaults."""
    from app.services.documents.ocr import title_block_info

    default_number = str(sheet.number or "").startswith(DEFAULT_NUMBER)
    empty_title = not (sheet.title or "").strip()
    if not (default_number or empty_title) or not words:
        return False
    number, title, _ = title_block_info(words, sheet.width, sheet.height)
    changed = False
    if default_number and number:
        sheet.number, changed = number, True
    if empty_title and title:
        sheet.title, changed = title, True
    return changed


def text_lines(sheet, document: fitz.Document) -> tuple[list[dict], str | None]:
    """The sheet's text lines and where they came from: the PDF text layer ("text"), cached OCR ("ocr") or nothing.

    A drawing whose few real text lines sit beside outlined text has too little text to work from, so when OCR has
    read it (automatic fallback) the OCR lines, which include everything visible, take over."""
    lines = page_lines(document[sheet.page_index], sheet.dpi)
    if len(lines) >= MIN_TEXT_LINES:
        return lines, "text"
    words = sheet_ocr(sheet.image_path, run=False) or []
    ocr_lines = [{"text": word["text"], "box": word["box"]} for word in words]
    if ocr_lines:
        return ocr_lines, "ocr"
    return (lines, "text") if lines else ([], None)


@dataclass
class OcrBudget:
    """OCR pages used so far for one PDF (shared by the two passes of the analysis). Only used when the per-PDF cap is
    set (`ocr_max_pages_per_pdf` above 0); with the default 0 there is no limit."""
    used: int = 0

    def left(self) -> int | None:
        """Pages this PDF may still read, or None when there is no limit."""
        cap = settings.ocr_max_pages_per_pdf
        return None if cap <= 0 else max(0, cap - self.used)


@dataclass
class OcrOutcome:
    read: list[str] = field(default_factory=list)  # sheet ids OCR read now or had cached
    capped: list[str] = field(default_factory=list)  # left unread because the per-PDF cap was reached
    failed: dict[str, str] = field(default_factory=dict)  # sheet id -> plain reason (timeout, error, OCR off)
    states: dict[str, dict] = field(default_factory=dict)  # sheet id -> read_state() of every page considered


def read_state(status: str, reason: str | None = None, seconds: float | None = None, engine: str | None = None) -> dict:
    """The state saved for one page: what happened, why, how long it took, which engine, and when."""
    return {"status": status, "reason": reason, "seconds": seconds, "engine": engine,
            "at": datetime.now(timezone.utc).isoformat()}


def soft_limit_state(seconds: float | None = None) -> dict:
    """The state of a page whose OCR task reached its soft time limit: timed out, with the plain reason the estimator sees."""
    minutes = f"{ocr_task_limits(settings)[0] / 60:g}"
    return read_state(TIMED_OUT, f"OCR took longer than {minutes} minutes, skipped; you can retry it from the page list",
                      seconds)


def save_timed_out(db: Session, sheet_id: str) -> None:
    """Save a page as timed out when its task was stopped outside the OCR step (the soft limit hit before or after it)."""
    page = db.get(WallPage, sheet_id)
    if page is None:
        page = WallPage(sheet_id=sheet_id)
        db.add(page)
    page.ocr = soft_limit_state()
    db.commit()


def _elapsed(started: float) -> float:
    return round(time.monotonic() - started, 1)


def read_pages(sheets: list, budget: OcrBudget, on_page: "Callable[[Sheet, dict], None] | None" = None) -> OcrOutcome:
    """OCR the given sheets (in priority order), one page at a time, within the budget (no limit by default). Never
    raises for a page that cannot be read.

    A page already in the cache is free. The others are read one after another; with a cap, the first `budget.left()`
    of them are read and the rest get the skipped status. Every sheet given gets a state in the outcome.

    `on_page`, when given, is called right after each sheet gets its state (cached, read, failed, timed out or
    skipped) - even one page a run strictly serial reads one at a time, so this is the only way the caller sees
    progress while the batch is still working. A page can take 10s of seconds, so the caller uses this to prove the
    job is still alive (a heartbeat) rather than only reporting once the whole batch is done."""
    outcome = OcrOutcome()
    todo = []
    for sheet in sheets:
        try:
            cached = sheet_ocr(sheet.image_path, run=False)
        except Exception:  # noqa: BLE001 - a damaged cache file is read again below
            cached = None
        if cached:
            outcome.read.append(sheet.id)
            outcome.states[sheet.id] = read_state(CACHED, engine=ocr.cached_engine(sheet.image_path))
            if on_page:
                on_page(sheet, outcome.states[sheet.id])
        else:
            todo.append(sheet)
    if todo and not ocr_enabled():
        for sheet in todo:
            outcome.failed[sheet.id] = "OCR is turned off on this server"
            outcome.states[sheet.id] = read_state(FAILED, outcome.failed[sheet.id])
            if on_page:
                on_page(sheet, outcome.states[sheet.id])
        return outcome
    left = budget.left()
    chosen, rest = (todo, []) if left is None else (todo[:left], todo[left:])
    budget.used += len(chosen)
    outcome.capped = [sheet.id for sheet in rest]
    for sheet in rest:
        outcome.states[sheet.id] = read_state(SKIPPED, f"the limit of {settings.ocr_max_pages_per_pdf} OCR pages per PDF "
                                                       "was reached")
        if on_page:
            on_page(sheet, outcome.states[sheet.id])

    for sheet in chosen:  # strictly one page after another: a stuck page only holds up itself until its time limit
        started = time.monotonic()
        try:
            words = sheet_ocr(sheet.image_path, timeout_s=settings.ocr_page_timeout_s)
        except ocr.OcrFailed as exc:
            state = failed_read_state(exc, _elapsed(started))
        except ocr.OcrTimeout:
            state = read_state(TIMED_OUT, f"OCR ran past its {settings.ocr_page_timeout_s} second limit", _elapsed(started))
        except Exception as exc:  # noqa: BLE001 - OCR is a fallback; any failure leaves the page as it was
            log.warning("OCR fallback failed on sheet %s: %s", sheet.id, exc)
            state = read_state(FAILED, "the OCR engine stopped with an error", _elapsed(started))
        else:
            engine = ocr.last_engine() or ocr.first_engine()
            if words:
                state = read_state(READ, None, _elapsed(started), engine)
            else:
                state = read_state(FAILED, "no text was found on it", _elapsed(started), engine)
        outcome.states[sheet.id] = state
        if state["status"] == READ:
            outcome.read.append(sheet.id)
        else:
            outcome.failed[sheet.id] = state["reason"] or state["status"]
        if on_page:  # heartbeat: lets the caller prove to a watchdog that this (slow, serial) page just finished
            on_page(sheet, state)
    return outcome


def warning_for(outcome: OcrOutcome, sheet_id: str) -> str | None:
    """The plain-language note a page keeps when OCR did not read it."""
    state = outcome.states.get(sheet_id) or {}
    status = state.get("status")
    if status == SKIPPED:
        return ("OCR was skipped for this page because the limit of "
                f"{settings.ocr_max_pages_per_pdf} OCR pages per PDF was reached, so its text could not be read. "
                "Retry OCR on this page from the page list.")
    if status == TIMED_OUT:
        return ("OCR ran out of time reading this page, so its text is missing. "
                "Retry OCR on this page from the page list.")
    if status == FAILED:
        return (f"OCR could not read this page ({state.get('reason')}). Wall types and tags on it may be missed. "
                "Retry OCR on this page from the page list.")
    return None


def summary(outcome: OcrOutcome) -> str | None:
    """One line for the whole PDF when pages were left unread."""
    skipped = len(outcome.capped) + len(outcome.failed)
    if not skipped:
        return None
    return f"OCR was skipped for {skipped} page{'s' if skipped != 1 else ''} with no text layer."


def failed_state(reason: str) -> dict:
    return read_state(FAILED, reason)


def failed_read_state(error: "ocr.OcrFailed", seconds: float) -> dict:
    """The state of a page no engine could read: the reasons, and "timed out" when running out of time was one."""
    return read_state(TIMED_OUT if error.timed_out else FAILED, error.reason, seconds)


def page_state(page: WallPage | None) -> dict | None:
    """The OCR state the read model and the API show for a page, with `pending` while a retry is queued or running."""
    if page is None or not page.ocr:
        return None
    raw = dict(page.ocr)
    until = raw.pop("pending_until", None)
    pending = bool(until) and datetime.fromisoformat(until) > datetime.now(timezone.utc)
    return {"status": raw.get("status"), "reason": raw.get("reason"), "seconds": raw.get("seconds"),
            "engine": raw.get("engine"), "at": raw.get("at"), "pending": pending}


def mark_pending(page: WallPage, time_limit_s: float) -> None:
    """Mark a retry as queued on the page. Its pending flag lapses by itself if the worker never finishes."""
    seconds = time_limit_s + ocr.second_engine_budget_s() + PENDING_GRACE_S
    until = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    page.ocr = {**(page.ocr or {}), "pending_until": until.isoformat()}


def clear_pending(page: WallPage) -> None:
    page.ocr = {key: value for key, value in (page.ocr or {}).items() if key != "pending_until"} or None


def retry_page(db: Session, sheet: Sheet, time_limit_s: float | None = None) -> dict:
    """Read one page again. Runs in the worker, never in a web request.

    `time_limit_s` is the page's limit (the queued OCR of a scanned page passes `ocr_page_timeout_s`; the estimator's
    retry button uses the longer `ocr_retry_timeout_s`). The cache file is replaced only when the new read finds words.
    The page's state is saved either way, and then the page's context row is saved again from the new words, so the
    page's text, title and scale reflect the OCR. Only this page is read: the PDF is not rendered again."""
    page = db.get(WallPage, sheet.id)
    if page is None:
        page = WallPage(sheet_id=sheet.id)
        db.add(page)
    limit = time_limit_s or settings.ocr_retry_timeout_s
    started = time.monotonic()
    words = None
    # End the transaction before the slow read: OCR takes minutes, and an open transaction holds table locks that
    # block the startup migration. The values are taken first because a commit expires the loaded rows.
    sheet_id, image_path = sheet.id, sheet.image_path
    db.commit()
    with ocr_attempts.page_attempt(image_path) as attempt:  # covers the whole task: see ocr_attempts.MAX_DEATHS
        if not ocr_enabled():
            state = failed_state("OCR is turned off on this server")
        else:
            try:
                words = ocr.reread_sheet(image_path, limit)
                engine = ocr.last_engine() or ocr.first_engine()
                if words:
                    state = read_state(READ, None, _elapsed(started), engine)
                else:
                    state = read_state(FAILED, "no text was found on it", _elapsed(started), engine)
            except SoftTimeLimitExceeded:  # the task's soft time limit: saved as timed out, so the queue moves on
                state = soft_limit_state(_elapsed(started))
            except ocr.OcrFailed as exc:
                state = failed_read_state(exc, _elapsed(started))
            except ocr.OcrTimeout:
                which = "limit" if time_limit_s else "retry limit"
                state = read_state(TIMED_OUT, f"OCR ran past its {limit} second {which}", _elapsed(started))
            except Exception as exc:  # noqa: BLE001 - a failed read is reported on the page, never raised
                log.warning("OCR read failed on sheet %s: %s", sheet_id, type(exc).__name__)
                state = read_state(FAILED, "the OCR engine stopped with an error", _elapsed(started))
        page.ocr = state  # the last result; a failed read keeps the cache file, so the page still has the words read before
        db.commit()
        if attempt.exhausted:  # the process keeps dying on this page: nothing more is done with it
            return state
        try:
            from app.services.documents.pdf_processing import refresh_page_after_ocr

            refresh_page_after_ocr(db, sheet, words)
        except Exception:  # noqa: BLE001 - the state is saved; a context that cannot be refreshed never fails the read
            db.rollback()
            log.exception("Could not refresh the context of sheet %s after OCR", sheet.id)
    return state


def queue_scanned_pages(db: Session, file_id: str) -> tuple[list[tuple[str, float, str]], list[str]]:
    """Plan the OCR of a PDF's waiting pages once it has rendered: scanned pages (a full-page read) and outlined drawings
    (a title-block corner read). Every waiting page is queued, in page order, each with `ocr_page_timeout_s`; the tasks
    run one at a time on the indexing queue. Only a per-PDF cap above 0 (`ocr_max_pages_per_pdf`) leaves pages out: those
    get the skipped status. Returns ([(sheet_id, time_limit_s, kind)] to queue, where kind is "scanned" or "corner", and
    [sheet_id] skipped). The states are saved before any task is queued.

    A queued page's pending flag lapses after its place in the queue (its turn plus a grace period), so a page waiting
    its turn is not offered a second read."""
    rows = (db.query(WallPage).join(Sheet, Sheet.id == WallPage.sheet_id)
            .filter(Sheet.file_id == file_id).order_by(Sheet.page_index).all())
    waiting = [row for row in rows if (row.ocr or {}).get("status") == SCANNED_PENDING]
    if not waiting:
        return [], []
    if not ocr_enabled():
        for row in waiting:
            row.ocr = failed_state("OCR is turned off on this server")
        db.commit()
        return [], []
    queued: list[tuple[str, float, str]] = []
    skipped: list[str] = []
    limit = settings.ocr_page_timeout_s
    cap = settings.ocr_max_pages_per_pdf
    extra = ocr.second_engine_budget_s()  # a page's turn can take both engines' time
    for row in waiting:
        if cap <= 0 or len(queued) < cap:
            kind = "corner" if (row.ocr or {}).get("reason") == CORNER_REASON else "scanned"
            mark_pending(row, (limit + extra) * (len(queued) + 1) - extra)  # mark_pending adds this page's extra
            queued.append((row.sheet_id, limit, kind))
        else:
            row.ocr = read_state(SKIPPED, f"the limit of {settings.ocr_max_pages_per_pdf} OCR pages per PDF was reached")
            skipped.append(row.sheet_id)
    db.commit()
    return queued, skipped


def read_corner_page(db: Session, sheet: Sheet, time_limit_s: float | None = None) -> dict:
    """Read the title-block corner of an outlined drawing (a queued task, never in the upload). Saves the page's state,
    then its number and title (only where still defaults) and its context row. A failed or timed-out read leaves the
    page as it was, with its state saying why. Never raises for a page that cannot be read."""
    page = db.get(WallPage, sheet.id)
    if page is None:
        page = WallPage(sheet_id=sheet.id)
        db.add(page)
    limit = time_limit_s or settings.ocr_page_timeout_s
    started = time.monotonic()
    words: list[dict] = []
    # End the transaction before the slow read: OCR takes minutes, and an open transaction holds table locks that
    # block the startup migration. The values are taken first because a commit expires the loaded rows.
    sheet_id, image_path = sheet.id, sheet.image_path
    db.commit()
    with ocr_attempts.page_attempt(image_path, "corner") as attempt:
        if not ocr_enabled():
            state = failed_state("OCR is turned off on this server")
        else:
            try:
                words = read_title_corner(image_path, limit)
                engine = ocr.last_engine() or ocr.first_engine()
                if words:
                    state = read_state(READ, None, _elapsed(started), engine)
                else:
                    state = read_state(FAILED, "no text was found in the title block", _elapsed(started), engine)
            except SoftTimeLimitExceeded:  # the task's soft time limit: saved as timed out, so the queue moves on
                state = soft_limit_state(_elapsed(started))
            except ocr.OcrFailed as exc:
                state = failed_read_state(exc, _elapsed(started))
            except ocr.OcrTimeout:
                state = read_state(TIMED_OUT, f"OCR ran past its {limit} second limit", _elapsed(started))
            except Exception as exc:  # noqa: BLE001 - a failed title block read is reported on the page, never raised
                log.warning("Title block OCR failed on sheet %s: %s", sheet_id, type(exc).__name__)
                state = read_state(FAILED, "the OCR engine stopped with an error", _elapsed(started))
        page.ocr = state
        db.commit()
        if attempt.exhausted:
            return state
        try:
            from app.services.documents.pdf_processing import refresh_page_after_corner

            refresh_page_after_corner(db, sheet, words)
        except Exception:  # noqa: BLE001 - the state is saved; a context that cannot be refreshed never fails the read
            db.rollback()
            log.exception("Could not refresh the context of sheet %s after its title block read", sheet.id)
    return state


def refresh_context(db: Session, sheet_id: str) -> None:
    """Save a page's context row again from its saved state, with no new words (used when its OCR will not run)."""
    from app.services.documents.pdf_processing import refresh_page_after_ocr

    sheet = db.get(Sheet, sheet_id)
    if sheet is not None:
        refresh_page_after_ocr(db, sheet, None)


def fail_queued_page(db: Session, sheet_id: str, reason: str) -> None:
    """A queued page whose task could not be sent to the worker: it is saved as could not read, with the reason."""
    page = db.get(WallPage, sheet_id)
    if page is not None:
        page.ocr = failed_state(reason)
        db.commit()
        sheet = db.get(Sheet, sheet_id)
        if sheet is not None:
            try:
                from app.services.documents.trade_processing import dispatch_trades_after_ocr

                dispatch_trades_after_ocr(db, sheet.file_id)
            except Exception:  # noqa: BLE001
                log.exception("Could not check post-OCR trade dispatch after failed OCR queue on %s", sheet_id)


def waiting_counts(db: Session, file_ids: list[str]) -> dict[str, int]:
    """How many scanned pages of each PDF are still waiting for their OCR (queued or being read)."""
    if not file_ids:
        return {}
    rows = (db.query(Sheet.file_id, WallPage.ocr).join(WallPage, WallPage.sheet_id == Sheet.id)
            .filter(Sheet.file_id.in_(file_ids)).all())
    counts: dict[str, int] = {}
    for file_id, ocr_state in rows:
        if (ocr_state or {}).get("status") == SCANNED_PENDING:
            counts[file_id] = counts.get(file_id, 0) + 1
    return counts
