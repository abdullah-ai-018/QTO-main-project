"""Automatic OCR for pages that have no usable text, kept inside a budget.

Some plan pages have no text layer because the text is drawn as lines (outlined) or the page is a picture. Such a
page has zero text lines, so its title, wall types and tags cannot be read. PaddleOCR can read it, but it is slow on
a CPU, so it is never run blindly: only pages that matter are read, at most `ocr_max_pages_per_pdf` per PDF, on a
shrunk copy of the sheet, and each page gives up after `ocr_page_timeout_s`. A page that is not read keeps a plain
warning; a skipped or failed OCR never fails the run.

Results go to the same `<sheet>_ocr.json` cache as scans (`ocr.sheet_ocr`), so a page is never read twice.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import fitz

from app.core.config import settings
from app.services.documents.ocr import ocr_enabled, sheet_ocr
from app.services.documents.search import page_lines

log = logging.getLogger(__name__)

MIN_TEXT_LINES = 8  # fewer text lines than this on a drawing means the text is outlined or the page is a picture
MATTERING_KINDS = ("floor_plan", "wall_schedule", "legend")  # pages where wall types and tags are read
DEFAULT_NUMBER = "Page "  # a sheet number the title block never gave starts with this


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


def read_title_corner(image_path: str) -> list[dict]:
    """Words in the bottom-right corner of the sheet image (sheet pixels), for the sheet number and title."""
    import cv2

    from app.services.documents.ocr import corner_ocr

    img = cv2.imread(image_path, cv2.IMREAD_COLOR)
    if img is None:
        return []
    return corner_ocr(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), settings.ocr_page_timeout_s)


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
    ocr = [{"text": word["text"], "box": word["box"]} for word in words]
    if ocr:
        return ocr, "ocr"
    return (lines, "text") if lines else ([], None)


@dataclass
class OcrBudget:
    """OCR pages used so far for one PDF (shared by the title block pass at upload and the analysis)."""
    used: int = 0

    def left(self) -> int:
        return max(0, settings.ocr_max_pages_per_pdf - self.used)


@dataclass
class OcrOutcome:
    read: list[str] = field(default_factory=list)  # sheet ids OCR read now or had cached
    capped: list[str] = field(default_factory=list)  # left unread because the per-PDF cap was reached
    failed: dict[str, str] = field(default_factory=dict)  # sheet id -> plain reason (timeout, error, OCR off)


def read_pages(sheets: list, budget: OcrBudget) -> OcrOutcome:
    """OCR the given sheets (in priority order), within the budget. Never raises for a page that cannot be read.

    A page already in the cache is free. The others are read a few at a time (`ocr_parallel`), the first
    `budget.left()` of them; the rest are reported as capped."""
    outcome = OcrOutcome()
    todo = []
    for sheet in sheets:
        try:
            cached = sheet_ocr(sheet.image_path, run=False)
        except Exception:  # noqa: BLE001 - a damaged cache file is read again below
            cached = None
        if cached:
            outcome.read.append(sheet.id)
        else:
            todo.append(sheet)
    if todo and not ocr_enabled():
        outcome.failed.update({sheet.id: "OCR is turned off on this server" for sheet in todo})
        return outcome
    chosen, outcome.capped = todo[:budget.left()], [sheet.id for sheet in todo[budget.left():]]
    budget.used += len(chosen)

    def read(sheet):
        try:
            words = sheet_ocr(sheet.image_path, timeout_s=settings.ocr_page_timeout_s)
        except Exception as exc:  # noqa: BLE001 - OCR is a fallback; any failure leaves the page as it was
            log.warning("OCR fallback failed on sheet %s: %s", sheet.id, exc)
            return sheet, None, "it took too long" if type(exc).__name__ == "OcrTimeout" else "OCR could not read it"
        return sheet, words, None

    with ThreadPoolExecutor(max(1, min(settings.ocr_parallel, len(chosen) or 1))) as pool:
        for sheet, words, problem in pool.map(read, chosen):
            if problem:
                outcome.failed[sheet.id] = problem
            elif words:
                outcome.read.append(sheet.id)
            else:
                outcome.failed[sheet.id] = "no text was found on it"
    return outcome


def warning_for(outcome: OcrOutcome, sheet_id: str) -> str | None:
    """The plain-language note a page keeps when OCR did not read it."""
    if sheet_id in outcome.capped:
        return ("OCR was skipped for this page (the limit of "
                f"{settings.ocr_max_pages_per_pdf} OCR pages per PDF was reached), so its text could not be read. "
                "Raise OCR_MAX_PAGES_PER_PDF or upload the pages that matter as a smaller PDF.")
    if sheet_id in outcome.failed:
        return f"This page has no text layer and OCR could not read it ({outcome.failed[sheet_id]}). Wall types and tags on it may be missed."
    return None


def summary(outcome: OcrOutcome) -> str | None:
    """One line for the whole PDF when pages were left unread."""
    skipped = len(outcome.capped) + len(outcome.failed)
    if not skipped:
        return None
    return f"OCR was skipped for {skipped} page{'s' if skipped != 1 else ''} with no text layer."
