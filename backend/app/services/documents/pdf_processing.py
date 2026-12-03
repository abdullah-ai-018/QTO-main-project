"""Turn an uploaded PDF into sheets: page images, thumbnails, sheet number/title and scale guesses."""

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction

from datetime import datetime, timezone

import fitz  # PyMuPDF
from PIL import Image
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import PlanFile, Sheet, uid
from app.services.documents.ocr import sheet_ocr, title_block_info

log = logging.getLogger(__name__)
THUMB_PX = 400
TEXT_FLAGS = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES

# 1/8" = 1'-0"   3/16"=1'-0"   1 1/2" = 1'-0"   1" = 1'
ARCH_SCALE = re.compile(
    r"(\d+[^\S\r\n]+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\s*(?:\"|”|''|in\b)\s*=\s*1\s*(?:'|’|ft\b)\s*(?:-?\s*0\s*(?:\"|”)?)?",
    re.IGNORECASE,
)
# 1" = 20'  (engineering / site scales)
ENG_SCALE = re.compile(r"1\s*(?:\"|”)\s*=\s*(\d{2,3})\s*(?:'|’)(?!\s*-)")
TITLE_WORDS = re.compile(
    r"\b(PLANS?|SECTIONS?|ELEVATIONS?|DETAILS?|SCHEDULES?|NOTES|LEGEND|COVER|DIAGRAMS?|ANALYSIS|"
    r"SPECIFICATIONS?|CEILING|ROOF|SITE|ZONING|INDEX)\b", re.IGNORECASE)
SHEET_NUMBER = re.compile(r"^[A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,3})?[A-Z]?$")


# Some CAD exports embed subset fonts without a Unicode map; their text comes out shifted down by
# 29 code points ("352*5(66" for "PROGRESS", \x03 for a space). Spot it and shift it back.
_SHIFT = 29


def _letter_share(s: str) -> float:
    vis = [c for c in s if not c.isspace()]
    return sum(c.isalpha() for c in vis) / len(vis) if vis else 0.0


def fix_text(s: str, inline: bool = False) -> str:
    """Undo the shifted-glyph encoding when a string is clearly garbled; leave normal text alone.

    inline=True for a single PDF span: there a newline is never a real line break but a shifted
    apostrophe (the foot mark in 1'-0"), so it is shifted back too.
    """
    if not s or len(s.strip()) < 2:
        return s
    keep = "" if inline else "\n\t\r"
    shifted = "".join(c if c in keep else (chr(ord(c) + _SHIFT) if 0 < ord(c) + _SHIFT < 127 else c) for c in s)
    # \x03 is a shifted space: a sure sign.
    if any(ord(c) < 32 and c not in keep for c in s) and (not inline or _letter_share(shifted) >= _letter_share(s)):
        return shifted
    # A shifted UPPERCASE word has no letters at all, only digits and the marks that A, B, C, E, F,
    # G, H, I turn into ($ % & ( ) * + ,). Real dimensions, scales and sheet numbers never mix those.
    core = s.strip()
    if (len(core) >= 3 and not any(c.isalpha() for c in core) and sum(c in "$%&()*+," for c in core) >= 1
            and not re.fullmatch(r"[(\[]?[\d.,\s]+[)\]]?", core) and _letter_share(shifted) > 0.75):
        return shifted
    return s


def page_text(page: "fitz.Page", textpage: "fitz.TextPage | None" = None) -> str:
    """All text on a page, one line per PDF text line, with garbled spans repaired span by span. `textpage` is the page's
    parsed text layer (TEXT_FLAGS) when the caller already has it: each get_text call parses the page again."""
    lines = []
    for block in page.get_text("dict", flags=TEXT_FLAGS, textpage=textpage).get("blocks", []):
        for line in block.get("lines", []):
            lines.append("".join(fix_text(sp["text"], inline=True) for sp in line.get("spans", [])))
    return "\n".join(lines)


def _to_inches(text: str) -> float:
    text = text.strip()
    parts = text.split()
    if len(parts) == 2:
        whole, frac = parts
        return float(int(whole) + Fraction(frac))
    return float(Fraction(text)) if "/" in text else float(text)


def printed_scales(text: str) -> list[tuple[str, float]]:
    """Read expressly printed scales as (label, paper inches per real foot)."""
    found: list[tuple[str, float]] = []
    for m in ARCH_SCALE.finditer(text):
        try:
            inches = _to_inches(m.group(1))
        except (ValueError, ZeroDivisionError):
            continue
        if 0 < inches <= 12:
            found.append((f'{m.group(1)}" = 1\'-0"', inches))
    for m in ENG_SCALE.finditer(text):
        feet = int(m.group(1))
        if feet:
            found.append((f"1\" = {feet}'", 1 / feet))
    for m in re.finditer(r"\bscale\s*[:=]?\s*1\s*:\s*(\d{1,4})(?![\d.:])", text, re.I):
        ratio = int(m.group(1))
        if ratio > 1:
            found.append((f"1:{ratio}", 12 / ratio))
    return found


def detect_scale(text: str) -> tuple[str, float] | None:
    """Return the most frequent candidate for the editable upload default."""
    found = printed_scales(text)
    if not found:
        return None
    return Counter(found).most_common(1)[0][0]


def joined_sheet_number(spans: list[tuple[float, str, float, float]]) -> str:
    """A sheet number printed in pieces ("A" above "1.0", or "A-" beside "2.0"): join the largest text of the title
    block in reading order and keep the result only when it reads as a sheet number.

    `spans` are (font size, text, x, y) in visible-page coordinates, sorted by size, largest first.
    """
    if not spans:
        return ""
    biggest = spans[0][0]
    big = sorted((s for s in spans if s[0] >= biggest * 0.85), key=lambda s: s[3])
    rows: list[list[tuple[float, str, float, float]]] = []
    for item in big:  # text on one row (within 0.6 of the font size vertically) is read left to right
        if rows and abs(item[3] - rows[-1][0][3]) <= 0.6 * biggest:
            rows[-1].append(item)
        else:
            rows.append([item])
    joined = "".join(t for row in rows for _, t, _, _ in sorted(row, key=lambda s: s[2])).replace(" ", "")
    return joined if SHEET_NUMBER.match(joined) else ""


# Printed names of title block fields: never a title themselves.
FIELD_LABEL = re.compile(
    r"[:#]$|^(?:SHEET|DRAWING|DWG\.?|PROJECT|PROJ\.?|PAGE|DATE|SCALE|DRAWN|CHECKED|CHK|APPROVED|DESIGNED|REVISIONS?|"
    r"SEAL|JOB)\s*(?:NO\.?|NUMBER|TITLE|NAME|BY|DATE|&.*)?\s*(?::.*)?$", re.IGNORECASE)
TITLE_LABEL = re.compile(r"^(?:SHEET|DRAWING|DWG\.?)\s+(?:TITLE|NAME)\s*(?::\s*(.*))?$", re.IGNORECASE)
INDEX_HEADING = re.compile(r"\b(?:(?:LIST|INDEX)\s+OF\s+(?:DRAWINGS|SHEETS)|(?:DRAWING|SHEET)\s+(?:LIST|INDEX))\b", re.I)
INDEX_ROW = re.compile(r"^([A-Z]{1,3}[-.]?\d{1,3}(?:\.\d{1,3})?[A-Z]?)(?:\s*[=:|–—]\s*|\s+-\s+|\s+)(.*[A-Za-z]{3}.*)$")
TRADE_LINE = re.compile(r"^(?:GENERAL|ARCHITECTURAL|STRUCTURAL|CIVIL|LANDSCAPE|MECHANICAL|ELECTRICAL|PLUMBING|"
                        r"FIRE(?: PROTECTION| ALARM)?|INTERIORS?|TELECOM|TECHNOLOGY)$", re.IGNORECASE)
INDEX_PAGES = 5  # a drawing list is printed at the front of a set


@dataclass
class SheetContext:
    """What only the whole set can tell about one page's title block."""
    repeated: frozenset = frozenset()  # text printed on most title blocks (project, address, firm): never a title
    index: dict = field(default_factory=dict)  # sheet number key -> name, from the printed drawing list
    # Each page's text lines as sheet_context read them (page index -> lines), so the page is not parsed again for its title
    lines: dict = field(default_factory=dict)


def _number_key(number: str) -> str:
    return re.sub(r"\.0+$", "", number.upper()).replace("-", "").replace(".", "").replace(" ", "")


def _plain(text: str) -> str:
    return " ".join(text.upper().split())


def _clean_line(text: str) -> str:
    """Drop the separators and unreadable bubble numbers some exports print in front of a name."""
    return " ".join(re.sub(r"^[\x00-\x20=|_~•·–—-]+", "", re.sub(r"[\x00-\x1f]", " ", text)).split())


def _visible_lines(page: "fitz.Page", textpage: "fitz.TextPage | None" = None) -> list[dict]:
    """Text lines in visible-page coordinates."""
    rot = page.rotation_matrix  # text coordinates are unrotated; map them to the visible sheet
    out = []
    for block in page.get_text("dict", flags=TEXT_FLAGS, textpage=textpage).get("blocks", []):
        for line in block.get("lines", []):
            spans = []
            for sp in line.get("spans", []):
                text = fix_text(sp["text"], inline=True)
                if text.strip():
                    box = fitz.Rect(sp["bbox"]) * rot if page.rotation else fitz.Rect(sp["bbox"])
                    spans.append((sp["size"], text, box))
            if not spans:
                continue
            r = fitz.Rect(line["bbox"]) * rot if page.rotation else fitz.Rect(line["bbox"])
            out.append({"text": _clean_line("".join(t for _, t, _ in spans)), "size": max(size for size, _, _ in spans),
                        "x0": r.x0, "y0": r.y0, "x1": r.x1, "y1": r.y1,
                        "spans": [(size, t.strip(), box) for size, t, box in spans]})
    return out


def _in_corner(line: dict, page: "fitz.Page") -> bool:
    return line["x0"] > page.rect.width * 0.6 and line["y0"] > page.rect.height * 0.6


def drawing_list(lines: list[dict]) -> dict[str, str]:
    """{number key: sheet name} from a page that prints the set's list of drawings."""
    if not any(INDEX_HEADING.search(line["text"]) for line in lines):
        return {}
    found: dict[str, str] = {}
    for line in lines:
        row = INDEX_ROW.match(line["text"])
        if row:
            number, name = row.group(1), row.group(2)
        elif SHEET_NUMBER.match(line["text"]):  # number and name in two table cells of one row
            number, height = line["text"], line["y1"] - line["y0"]
            beside = [o for o in lines if o is not line and abs(o["y0"] - line["y0"]) < 0.5 * height
                      and 0 <= o["x0"] - line["x1"] < 20 * height and re.search(r"[A-Za-z]{3}", o["text"])]
            if not beside:
                continue
            name = min(beside, key=lambda o: o["x0"])["text"]
        else:
            continue
        found.setdefault(_number_key(number), name.strip()[:255])
    return found if len(found) >= 5 else {}


def sheet_context(document: "fitz.Document") -> SheetContext:
    """Read once per PDF. Any trouble leaves the context empty: each page can still be read on its own."""
    try:
        seen: Counter = Counter()
        index: dict[str, str] = {}
        visible: dict[int, list[dict]] = {}
        pages = 0
        for i, page in enumerate(document):
            lines = visible[i] = _visible_lines(page)
            if i < INDEX_PAGES:
                for key, name in drawing_list(lines).items():
                    index.setdefault(key, name)
            corner = {_plain(line["text"]) for line in lines if _in_corner(line, page)}
            if corner:
                pages += 1
                seen.update(corner)
        needed = max(3, pages // 2 + 1)
        return SheetContext(frozenset(t for t, n in seen.items() if n >= needed) if pages >= 4 else frozenset(), index,
                            visible)
    except Exception:  # noqa: BLE001 - titles are a nicety; never fail the upload on them
        log.exception("Could not read the set's title blocks and drawing list")
        return SheetContext()


def _title_line(line: dict) -> bool:
    text = line["text"]
    wide = line["x1"] - line["x0"] >= line["y1"] - line["y0"]  # a title reads across, not up the edge of the sheet
    return bool(wide and re.search(r"[A-Za-z]{2}|&", text) and not FIELD_LABEL.search(text) and not SHEET_NUMBER.match(text)
                and "COPYRIGHT" not in text.upper())


def _grouped(lines: list[dict]) -> list[dict]:
    """Join the lines of one title printed over several lines: same type size, one under the other."""
    groups: list[list[dict]] = []
    for line in sorted(lines, key=lambda s: (s["y0"], s["x0"])):
        height = line["y1"] - line["y0"]
        for group in groups:
            last = group[-1]
            if (abs(last["size"] - line["size"]) <= 0.05 * last["size"] and len(group) < 6
                    and -0.5 * height <= line["y0"] - last["y1"] <= 0.9 * height
                    and min(line["x1"], last["x1"]) > max(line["x0"], last["x0"])):
                group.append(line)
                break
        else:
            groups.append([line])
    # A trade name over the title ("MECHANICAL" over "AIR DISTRIBUTION PLAN") is the sheet's category, not its name.
    groups = [g[1:] if len(g) > 1 and TRADE_LINE.match(g[0]["text"]) else g for g in groups]
    return [{"text": " ".join(s["text"] for s in g), "size": g[0]["size"], "x0": min(s["x0"] for s in g),
             "x1": max(s["x1"] for s in g), "y0": g[0]["y0"], "y1": g[-1]["y1"]} for g in groups]


def _labelled_title(corner: list[dict], blocks: list[dict], width: float) -> str:
    """The title printed under (or beside) a "SHEET TITLE:" / "DRAWING TITLE:" field name."""
    named = [b for b in blocks if re.search(r"[A-Za-z]{3}", b["text"])]
    for label in corner:
        match = TITLE_LABEL.match(label["text"])
        if not match:
            continue
        if match.group(1) and re.search(r"[A-Za-z]{3}", match.group(1)):
            return match.group(1)
        height = label["y1"] - label["y0"]
        below = [b for b in named if -0.3 * height <= b["y0"] - label["y1"] <= 5 * height
                 and b["x1"] > label["x0"] and b["x0"] < label["x0"] + 0.1 * width]
        beside = [b for b in named if abs(b["y0"] - label["y0"]) <= height and 0 <= b["x0"] - label["x1"] < 0.1 * width]
        if below or beside:
            return min(below or beside, key=lambda b: (b["y0"], b["x0"]))["text"]
    return ""


def _sheet_number(page: "fitz.Page", spans: list[tuple[float, str, float, float]]) -> str:
    """The largest number-like text of the title block, whole or printed in pieces. The PDF's own page label decides
    between candidates when it names one of them."""
    singles = [(size, t) for size, t, _, _ in spans if SHEET_NUMBER.match(t)]
    joined = joined_sheet_number(spans)
    candidates = [t for _, t in singles]
    if joined and (not singles or spans[0][0] > singles[0][0] * 1.25):
        candidates.insert(0, joined)  # a small tag or drawing reference never beats a much larger split number
    elif joined:
        candidates.append(joined)
    try:
        label = page.get_label()
    except Exception:  # noqa: BLE001 - a damaged label table
        label = ""
    named = {_number_key(t) for t in re.split(r"[\s\x00]+|(?<=[A-Za-z])-(?=[A-Z]{1,2}-?\d)", label or "")
             if SHEET_NUMBER.match(t)}
    return next((c for c in candidates if _number_key(c) in named), candidates[0] if candidates else "")


def guess_sheet_info(page: "fitz.Page", context: SheetContext | None = None,
                     textpage: "fitz.TextPage | None" = None) -> tuple[str, str]:
    """Sheet number and title from the title block (bottom-right). `context` (see sheet_context) says what the rest of
    the set shows; without it the page is read on its own.

    Title, most reliable first: the text under a printed title field name; the set's drawing list; the largest text of
    the title block that reads like a drawing title."""
    context = context or SheetContext()
    w = page.rect.width
    lines = context.lines.pop(page.number, None)  # read by sheet_context already
    if lines is None:
        lines = _visible_lines(page, textpage)
    corner = [line for line in lines if _in_corner(line, page)]
    spans = sorted(((size, t, r.x0, r.y0) for line in corner for size, t, r in line["spans"]
                    if r.x0 > w * 0.6 and r.y0 > page.rect.height * 0.6), key=lambda s: -s[0])
    number = _sheet_number(page, spans)
    blocks = _grouped([line for line in corner if _title_line(line) and _plain(line["text"]) not in context.repeated
                       and line["text"] != number])
    title = _labelled_title(corner, blocks, w) or context.index.get(_number_key(number), "")
    if not title:
        # Text repeated on every sheet marks where the title block is: drawing labels left of it are not titles.
        edges = [line["x0"] for line in corner if _plain(line["text"]) in context.repeated]
        inside = [b for b in blocks if not edges or (b["x0"] + b["x1"]) / 2 >= min(edges) - 0.01 * w]
        texts = [b["text"] for b in sorted(inside or blocks, key=lambda b: -b["size"])
                 if len(b["text"]) > 4 and re.search(r"[A-Za-z]{3}", b["text"])]
        # Prefer text that reads like a drawing title over the (often larger) project name.
        title = next((t for t in texts if TITLE_WORDS.search(t)), texts[0] if texts else "")
    return number[:50], title[:255]


def is_scanned(page: "fitz.Page", text: str | None = None) -> bool:
    """A page with images but (almost) no text and no vector drawings is a scan."""
    text = page_text(page) if text is None else text
    return len(text.strip()) < 20 and not page.get_drawings() and bool(page.get_images())


def _render(page: "fitz.Page", out_path: str, max_px: int, dpi: float, thumb_path: str | None = None) -> tuple[int, int, float]:
    """Save the page as an image (no larger than max_px on its long side) and, when asked, its small thumbnail."""
    pw, ph = page.rect.width, page.rect.height
    if not pw or not ph:
        raise ValueError("This page has no size")
    zoom = dpi / 72
    if max(pw, ph) * zoom > max_px:
        zoom = max_px / max(pw, ph)
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    pix.save(out_path)
    if thumb_path:
        small = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        small.thumbnail((THUMB_PX, THUMB_PX), Image.LANCZOS)
        small.save(thumb_path)
    return pix.width, pix.height, zoom * 72


def check_pdf(path: str) -> tuple[int, str]:
    """(page count, "") for a PDF this app can work with, else (0, what is wrong in plain words)."""
    try:
        with fitz.open(path) as doc:
            # Only a PDF that will not open without a password is refused. A file that is encrypted with an empty user
            # password (permissions set by the author, as many plan sets are) opens and is read.
            if doc.needs_pass:
                return 0, "This PDF is password protected. Remove the password and upload it again."
            if doc.page_count < 1:
                return 0, "This PDF has no pages."
            if doc.page_count > settings.max_pdf_pages:
                return doc.page_count, f"This PDF has {doc.page_count} pages; the limit is {settings.max_pdf_pages}. Split it and upload the parts."
            doc.load_page(0)  # a damaged page tree fails here, not in the middle of processing
            return doc.page_count, ""
    except Exception:  # noqa: BLE001 - any parse failure means the file is not a usable PDF
        return 0, "This file could not be read as a PDF. It may be damaged."


RENDER_PROCS = max(1, min(6, os.cpu_count() or 1))
RENDER_STALL_S = 600  # no page finished for this long while the analysis waits: the render processes are stopped


class PageRenderer:
    """Renders the pages of a PDF that still need an image, in background processes (RENDER_PROCS at once, each taking
    every RENDER_PROCS-th page). All pages are started at once, not a batch at a time, so the page analysis in this
    process takes each page as soon as it is ready and never waits for a batch to finish.

    Separate processes because the upload worker is a daemon process, which cannot start child processes with
    multiprocessing. A page that no process rendered (a failed process, a stalled one) is not returned by `take`, and the
    caller renders it itself."""

    def __init__(self, path: str, jobs: list[dict]):
        self._cond = threading.Condition()
        self._ready: dict[int, tuple[int, int, float, list | None]] = {}
        self._pending = {job["index"] for job in jobs}
        self._procs: list[subprocess.Popen] = []
        self._last_progress = time.monotonic()
        if not jobs:
            return
        for k in range(min(RENDER_PROCS, len(jobs))):
            chunk = jobs[k::RENDER_PROCS]
            indexes = {job["index"] for job in chunk}
            try:
                proc = subprocess.Popen([sys.executable, "-m", "app.services.documents.render_worker", path, json.dumps(chunk)],
                                        stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
            except OSError:
                log.warning("A page render process could not start; its pages are rendered here")
                self._pending -= indexes
                continue
            self._procs.append(proc)
            threading.Thread(target=self._collect, args=(proc, indexes), daemon=True).start()

    def _collect(self, proc: subprocess.Popen, indexes: set[int]) -> None:
        try:
            for line in proc.stdout:
                try:
                    item = json.loads(line)
                except ValueError:  # stray output is not a page result
                    continue
                with self._cond:
                    self._ready[item["index"]] = (item["w"], item["h"], item["dpi"], item.get("tables"))
                    self._pending.discard(item["index"])
                    self._last_progress = time.monotonic()
                    self._cond.notify_all()
        finally:
            proc.wait()
            with self._cond:
                self._pending -= indexes  # what this process did not render is left to the caller
                self._cond.notify_all()

    def _stop_locked(self) -> None:
        for proc in self._procs:
            if proc.poll() is None:
                proc.kill()
        self._pending.clear()
        self._cond.notify_all()

    def take(self, index: int) -> tuple[int, int, float, list | None] | None:
        """(width, height, dpi, tables) of the page image once it is on disk, or None when no process rendered it. The
        tables are None when the process was not asked to find them."""
        with self._cond:
            while index in self._pending:
                if time.monotonic() - self._last_progress > RENDER_STALL_S:
                    log.warning("Page renders stalled; the remaining pages are rendered in this process")
                    self._stop_locked()
                    break
                self._cond.wait(1.0)
            return self._ready.get(index)

    def close(self) -> None:
        with self._cond:
            self._stop_locked()


def _start_context_capture(db, plan: PlanFile, document: fitz.Document) -> bool:
    file_id = plan.id
    try:
        from app.core.context_db import ContextSessionLocal, init_context_database
        from app.services.context.store import ensure_document

        if not init_context_database():
            return False
        if db.query(PlanFile.id).filter(PlanFile.id == file_id).with_for_update().scalar() is None:
            db.rollback()
            return False
        with ContextSessionLocal() as context:
            ensure_document(
                context, document_id=plan.id, project_id=plan.project_id, filename=plan.filename,
                page_count=plan.page_count, original_path=plan.path, metadata={
                    "pdf": {key: str(value).replace("\x00", "") for key, value in (document.metadata or {}).items()
                            if value is not None},
                    "size_bytes": plan.size_bytes,
                },
            )
            context.commit()
        db.commit()
        return True
    except Exception:
        db.rollback()
        log.exception("Context indexing unavailable for PDF %s", file_id)
        return False


def _save_rendered_context(db, page: fitz.Page, sheet: Sheet, ocr_words: list[dict] | None,
                          textpage: "fitz.TextPage | None" = None, tables: list | None = None) -> bool:
    sheet_id, file_id = sheet.id, sheet.file_id
    try:
        from app.core.context_db import ContextSessionLocal
        from app.services.context.extract import extract_page_context, page_context_metadata
        from app.services.context.models import ContextPage
        from app.services.context.store import save_page_context

        try:
            payload = extract_page_context(page, sheet, ocr_words=ocr_words, allow_ocr=False, textpage=textpage,
                                           tables=tables)
        except Exception:
            log.exception("Could not extract context for sheet %s", sheet_id)
            payload = {**page_context_metadata(sheet), "status": "failed", "error": "PDF page context extraction failed."}
        # Keep the source document present until the separate context transaction is committed.
        if db.query(PlanFile.id).filter(PlanFile.id == file_id).with_for_update().scalar() is None:
            db.rollback()
            return False
        with ContextSessionLocal() as context:
            previous = context.get(ContextPage, sheet_id) if payload["status"] != "ready" else None
            if previous is None or previous.status != "ready":
                save_page_context(context, document_id=file_id, **payload)
                context.commit()
        db.commit()
        return True
    except Exception:
        db.rollback()
        log.exception("Could not write context for sheet %s. Remaining pages can be indexed separately.", sheet_id)
        return False


_corner_reads: dict[str, int] = {}  # title block OCR reads done so far for each PDF being processed


def _title_from_corner(page: "fitz.Page", image_path: str, width: int, height: int, text: str, file_id: str,
                       number: str, title: str) -> tuple[str, str]:
    """Sheet number and title for a drawing page with no text layer (outlined text), read from its title block corner.

    Only the bottom-right corner is read with OCR (small and quick), in the worker after the page is rendered, never in
    the web request. Pages with text, blank pages and pages beyond the per-PDF OCR cap are left as they are."""
    from app.services.documents import ocr, ocr_fallback

    if len(text.strip()) >= 20 or not settings.ocr_enabled or _corner_reads.get(file_id, 0) >= settings.ocr_max_pages_per_pdf:
        return number, title
    if not ocr_fallback.has_drawing(page):
        return number, title
    _corner_reads[file_id] = _corner_reads.get(file_id, 0) + 1
    try:
        words = ocr_fallback.read_title_corner(image_path)
        if words:
            o_num, o_title, _ = ocr.title_block_info(words, width, height)
            return number or o_num, title or o_title
    except Exception:  # noqa: BLE001 - a sheet number is a nicety; never fail the upload on it
        log.exception("Title block OCR failed on %s", image_path)
    return number, title


def _add_page(db, f: PlanFile, page: "fitz.Page", i: int, out_dir: str, start_order: int, planned: dict,
              renderer: "PageRenderer | None", capture_context: bool, context: "SheetContext | None" = None) -> bool:
    """Save one page as a sheet: image, thumbnail, number, title, scale and its saved text. Returns whether context
    capture is still on."""
    file_id = f.id
    existing = db.query(Sheet).filter_by(file_id=file_id, page_index=i).order_by(Sheet.created_at, Sheet.id).first()
    if existing is not None:  # a retry: only what is missing is made again
        if not os.path.isfile(existing.image_path):
            _render(page, existing.image_path, max(existing.width, existing.height) + 1, existing.dpi, existing.thumb_path)
        elif not os.path.isfile(existing.thumb_path):
            _render(page, existing.thumb_path, THUMB_PX, 1000)
        f.pages_done = max(f.pages_done, i + 1)
        db.commit()
        return _save_rendered_context(db, page, existing, None) if capture_context else False
    sid = planned.get(i) or uid()
    img = os.path.join(out_dir, f"{sid}.png")
    thumb = os.path.join(out_dir, f"{sid}_thumb.png")
    rendered = renderer.take(i) if renderer is not None else None
    tables = None  # the page's tables, when the render process found them (render_worker)
    if rendered is not None and os.path.isfile(img) and os.path.isfile(thumb):
        width, height, dpi, tables = rendered
    else:
        width, height, dpi = _render(page, img, settings.max_render_px, settings.render_dpi, thumb)

    textpage = page.get_textpage(flags=TEXT_FLAGS)  # parsed once for the title block, the text and the saved context
    number, title = guess_sheet_info(page, context, textpage)
    text = page_text(page, textpage)
    words = None
    if is_scanned(page, text):
        # No text layer: read the sheet image with OCR (cached for wall tags and room names later).
        try:
            words = sheet_ocr(img)
            if words:
                o_num, o_title, text = title_block_info(words, width, height)
                number, title = number or o_num, title or o_title
        except Exception:  # noqa: BLE001 - OCR is a nice-to-have; never fail the upload on it
            log.exception("OCR failed on page %s of %s", i + 1, f.filename)
    elif not (number or title):
        number, title = _title_from_corner(page, img, width, height, text, f.id, number, title)
    scale = detect_scale(text)
    sheet = Sheet(
        id=sid, project_id=f.project_id, file_id=f.id, page_index=i, number=number or f"Page {i + 1}", title=title,
        image_path=img, thumb_path=thumb, width=width, height=height, dpi=dpi,
        scale_text=scale[0] if scale else None, pixels_per_foot=dpi * scale[1] if scale else None,
        scale_source="detected" if scale else "none", sort_order=start_order + i,
    )
    db.add(sheet)
    f.pages_done = max(f.pages_done, i + 1)
    db.commit()
    return _save_rendered_context(db, page, sheet, words, textpage, tables) if capture_context else False


def archive_replaced(db: Session, new: PlanFile) -> int:
    """A PDF that has just been read takes the place of the copy it replaces: the PDF picked for "Replace PDF", or an
    earlier upload with the same content or the same file name. Its sheets first take over the work done on the
    earlier sheets with the same number (heights, scales, traced walls), then the earlier copy is hidden everywhere but
    kept in the database, so nothing is lost and nothing shows twice.

    Called only once the new PDF is ready, so a failed upload never hides the PDF that was working."""
    from app.services.documents import revisions

    old = revisions.replaced_by(db, new)
    if old:
        revisions.carry_over(db, old, new)
    now = datetime.now(timezone.utc)
    for plan in old:
        revisions.archive(db, plan, now)
    return len(old)


def process_file(file_id: str) -> None:
    db = SessionLocal()
    try:
        f = db.get(PlanFile, file_id)
        if not f:
            return
        f.status, f.error = "processing", None
        db.commit()

        out_dir = os.path.join(settings.storage_dir, "projects", f.project_id, "sheets")
        os.makedirs(out_dir, exist_ok=True)
        first = db.query(Sheet.sort_order, Sheet.page_index).filter_by(file_id=file_id).order_by(Sheet.page_index).first()
        start_order = first.sort_order - first.page_index if first else db.query(Sheet).filter_by(project_id=f.project_id).count()

        unreadable: list[int] = []
        with fitz.open(f.path) as doc:
            f.page_count = doc.page_count
            db.commit()
            # Every page still missing starts rendering now, in background processes; the analysis below takes each page
            # when it is ready. The rendering is started before the set is read, so it overlaps with that work.
            have = {x for (x,) in db.query(Sheet.page_index).filter(Sheet.file_id == file_id)}
            planned: dict[int, str] = {k: uid() for k in range(doc.page_count) if k not in have}
            jobs = [{"index": k, "image": os.path.join(out_dir, f"{sid}.png"), "thumb": os.path.join(out_dir, f"{sid}_thumb.png"),
                     "max_px": settings.max_render_px, "dpi": settings.render_dpi, "tables": True}
                    for k, sid in planned.items()]
            renderer = PageRenderer(f.path, jobs)
            try:
                capture_context = _start_context_capture(db, f, doc)
                context = sheet_context(doc)  # repeated title block text and the drawing list need the whole set
                for i in range(doc.page_count):
                    f = db.query(PlanFile).filter_by(id=file_id).populate_existing().with_for_update().one_or_none()
                    if f is None:  # the file was deleted while it was being processed
                        return
                    try:
                        capture_context = _add_page(db, f, doc[i], i, out_dir, start_order, planned, renderer,
                                                    capture_context, context)
                    except Exception:  # noqa: BLE001 - one damaged page must not lose the other pages
                        db.rollback()
                        log.exception("Page %s of %s could not be processed", i + 1, file_id)
                        unreadable.append(i + 1)
            finally:
                renderer.close()

        _corner_reads.pop(file_id, None)
        f = db.query(PlanFile).filter_by(id=file_id).populate_existing().with_for_update().one_or_none()
        if f is not None:
            f.status = "ready" if len(unreadable) < f.page_count else "failed"
            if unreadable:
                shown = ", ".join(map(str, unreadable[:12])) + (" and more" if len(unreadable) > 12 else "")
                f.error = f"{len(unreadable)} page(s) could not be read and were left out: {shown}."
            if f.status == "ready":
                archive_replaced(db, f)  # only now: until this PDF is ready, the copy it replaces stays in use
            db.commit()
    except Exception as e:  # noqa: BLE001 - surface any failure to the user
        db.rollback()
        f = db.get(PlanFile, file_id)
        if f:
            f.status, f.error = "failed", str(e)[:1000]
            db.commit()
        raise
    finally:
        db.close()
