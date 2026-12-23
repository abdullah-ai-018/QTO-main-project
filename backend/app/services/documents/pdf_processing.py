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
from celery.exceptions import SoftTimeLimitExceeded
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import PlanFile, Project, Sheet, WallPage, uid
from app.trades.base import SharedProcessing
from app.services.context.store import PAGE_FINAL, PAGE_OK
from app.services.documents.ocr import split_glued_title, title_block_info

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


# Whole fonts whose glyph codes are shifted by a constant (a font without a Unicode map: every character is the real one
# minus 29, so "UNDERSIDE" comes out as "81'(56,'(" with \x03 for each space). Found per font on each page, from the
# words the text decodes to, so no file is special-cased. The words are the ones a drawing set is made of.
SHIFT_WORDS = frozenset((
    "WALL", "WALLS", "TYPE", "TYPES", "PARTITION", "PARTITIONS", "FLOOR", "FLR", "PLAN", "PLANS", "SECTION", "DETAIL",
    "DETAILS", "SCHEDULE", "NOTE", "NOTES", "GYPSUM", "BOARD", "STUD", "STUDS", "FRAMING", "STEEL", "DECK", "CEILING",
    "HEIGHT", "UNDERSIDE", "STRUCTURE", "STRUCTURAL", "SLAB", "CONCRETE", "ROOM", "BATH", "KITCHEN", "CLOSET", "DOOR",
    "WINDOW", "FINISH", "LEGEND", "ELEVATION", "ARCHITECTURAL", "GENERAL", "EXISTING", "PROPOSED", "TYPICAL", "SHEET",
    "DRAWING", "TITLE", "SCALE", "LEVEL", "ROOF", "BASEMENT", "CELLAR", "FIRE", "RATED", "INSULATION", "PROJECT",
    "CONTRACTOR", "PROGRESS", "SEE", "THE", "AND", "FOR", "WITH", "NOT", "ALL", "EACH", "SIDE", "FACE", "BOTH", "INTERIOR",
    "EXTERIOR", "HOUR", "HOURS", "UNLESS", "NOTED", "ABOVE", "BELOW", "FINISHED", "CLEAR", "MECHANICAL", "ELECTRICAL",
    "PLUMBING", "ALTERNATE", "BETWEEN", "PARTY", "ASSEMBLY", "CORRIDOR", "STAIR", "LOBBY", "BEDROOM", "LIVING", "DINING",
))
SHIFT_RANGE = tuple(sorted((s for s in range(-40, 41) if s), key=lambda s: (abs(s), s)))  # small shifts win ties
SHIFT_MIN_WORDS = 3          # dictionary words a shift must decode to, and more than twice the unshifted count
PRINTABLE_CODES = frozenset(range(33, 127))


class _ShiftTable(dict):
    """The str.translate table of one shift, filled as characters are met."""

    def __init__(self, shift: int):
        super().__init__()
        self.shift = shift

    def __missing__(self, ordinal: int) -> int:
        code = ordinal + self.shift
        self[ordinal] = value = code if 0 <= code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else ordinal
        return value


_SHIFT_TABLES: dict[int, _ShiftTable] = {}


def shift_text(text: str, shift: int) -> str:
    """Each character moved by `shift` code points; a code that is not a character stays as it is."""
    table = _SHIFT_TABLES.get(shift)
    if table is None:
        table = _SHIFT_TABLES[shift] = _ShiftTable(shift)
    return text.translate(table)


def _word_hits(text: str) -> int:
    return sum(1 for word in re.findall(r"[A-Za-z]{2,}", text) if word.upper() in SHIFT_WORDS)


def _printable_share(text: str) -> float:
    chars = [c for c in text if c != " "]
    return sum(ord(c) in PRINTABLE_CODES for c in chars) / len(chars) if chars else 1.0


def _alnum_share(text: str) -> float:
    chars = [c for c in text if c != " "]
    return sum(c.isascii() and c.isalnum() for c in chars) / len(chars) if chars else 1.0


def font_shift(sample: str) -> int:
    """The constant shift that turns a font's text into real text, or 0 when the text is read as it is printed.

    A shift wins when the shifted text holds dictionary words the plain text does not (at least SHIFT_MIN_WORDS, more
    than twice as many). Text with no words at all (sheet marks, dimensions) is shifted only when the plain text is mostly
    not printable and the shifted text is printable; that is how a callout such as "2A" in a shifted font is found.
    """
    sample = sample[:4000]
    if len(sample.replace(" ", "")) < 12:
        return 0
    plain = _word_hits(sample)
    best, best_hits = 0, max(SHIFT_MIN_WORDS - 1, 2 * plain)
    for shift in SHIFT_RANGE:
        hits = _word_hits(shift_text(sample, shift))
        if hits > best_hits:
            best, best_hits = shift, hits
    if best:
        return best
    if plain == 0 and _printable_share(sample) < 0.75:
        shift = max(SHIFT_RANGE, key=lambda s: (_alnum_share(shift_text(sample, s)), _printable_share(shift_text(sample, s))))
        decoded = shift_text(sample, shift)
        if _printable_share(decoded) >= 0.9 and _alnum_share(decoded) >= 0.5:
            return shift
    return 0


def repair_shifted_fonts(blocks: list[dict]) -> dict[str, int]:
    """Decode, in place, every span of a shifted font in a page's "dict" text blocks. Returns {font: shift} applied."""
    samples: dict[str, list[str]] = {}
    for block in blocks:
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                samples.setdefault(span.get("font", ""), []).append(span.get("text", ""))
    shifts = {font: font_shift(" ".join(parts)) for font, parts in samples.items()}
    shifts = {font: shift for font, shift in shifts.items() if shift}
    if shifts:
        for block in blocks:
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("font", "") in shifts:
                        span["text"] = shift_text(span.get("text", ""), shifts[span.get("font", "")])
    return shifts


def page_dict(page: "fitz.Page", textpage: "fitz.TextPage | None" = None) -> dict:
    """The page's text as "dict" blocks, with shifted fonts decoded. Reads the page; use PageRead.blocks when one exists."""
    data = page.get_text("dict", flags=TEXT_FLAGS, textpage=textpage)
    repair_shifted_fonts(data.get("blocks", []))
    return data


def page_text(page: "fitz.Page | PageRead", textpage: "fitz.TextPage | None" = None) -> str:
    """All text on a page, one line per PDF text line, with garbled spans repaired span by span."""
    lines = []
    for block in as_read(page, textpage).blocks:
        for line in block.get("lines", []):
            lines.append("".join(fix_text(sp["text"], inline=True) for sp in line.get("spans", [])))
    return "\n".join(lines)


TEXT_SHORT = 40  # a page with fewer text characters than this is checked for vector drawings (a scan, outlined text)


def _contents_size(page: "fitz.Page") -> int:
    """Bytes in the page's drawing stream. A page with no content stream (blank) raises in some PyMuPDF builds: 0 then."""
    try:
        return len(page.read_contents())
    except Exception:  # noqa: BLE001 - a blank or damaged stream is an empty drawing, not a failed page
        return 0


@dataclass
class PageRead:
    """Everything the upload reads from one PDF page, read once: the decoded text blocks, words, pictures, the size of
    the drawing stream, links, annotations, the page label and whether it has vector drawings. The render process builds
    it and sends it to the upload as JSON (to_json / from_json); every later stage uses this object, never the page.
    `tables` is the page's ruled tables (None until they are found; `table_note` says why they were not)."""
    index: int
    width: float
    height: float
    rotation: int
    matrix: list
    blocks: list
    words: list = field(default_factory=list)
    images: list = field(default_factory=list)
    contents: int = 0
    links: list = field(default_factory=list)
    annots: list = field(default_factory=list)
    label: str = ""
    vector: bool = False
    shifted_fonts: dict = field(default_factory=dict)
    tables: list | None = None
    table_note: str = ""
    source: object = field(default=None, repr=False, compare=False)  # the fitz page, in this process only

    @classmethod
    def from_page(cls, page: "fitz.Page", textpage: "fitz.TextPage | None" = None) -> "PageRead":
        rect = page.rect
        if textpage is None:
            # One reading of the page serves both the blocks and the words: building a text page interprets the whole
            # drawing, and TEXT_FLAGS are the words' own default flags.
            textpage = page.get_textpage(flags=TEXT_FLAGS)
        data = page.get_text("dict", flags=TEXT_FLAGS, textpage=textpage)
        blocks = data.get("blocks", [])
        shifted = repair_shifted_fonts(blocks)
        words = [[*word[:4], word[4]] for word in page.get_text("words", textpage=textpage)]
        images = [{"xref": entry[0], "width": entry[2], "height": entry[3],
                   "rects": [list(rect_) for rect_ in page.get_image_rects(entry[0])]}
                  for entry in page.get_images(full=True)]
        links = []
        for link in page.get_links():
            item = {key: link[key] for key in ("kind", "page", "uri", "xref") if link.get(key) is not None}
            if link.get("from") is not None:
                item["from"] = list(link["from"])
            links.append(item)
        annots = [{"content": annotation.info.get("content") or "", "type": annotation.type[1], "xref": annotation.xref,
                   "rect": list(annotation.rect)} for annotation in (page.annots() or ())]
        try:
            label = page.get_label() or ""
        except Exception:  # noqa: BLE001 - a damaged label table
            label = ""
        chars = sum(len(span.get("text", "").strip()) for block in blocks for line in block.get("lines", [])
                    for span in line.get("spans", []))
        return cls(index=page.number, width=rect.width, height=rect.height, rotation=page.rotation,
                   matrix=list(page.rotation_matrix), blocks=blocks, words=words, images=images,
                   contents=_contents_size(page), links=links, annots=annots, label=label,
                   vector=bool(page.get_drawings()) if chars < TEXT_SHORT else False, shifted_fonts=shifted,
                   source=page)

    @property
    def rect(self) -> "fitz.Rect":
        return fitz.Rect(0, 0, self.width, self.height)

    @property
    def rotation_matrix(self) -> "fitz.Matrix":
        return fitz.Matrix(*self.matrix)

    def has_drawing(self) -> bool:
        """Vector drawings or pictures on the page: a blank page or a page of nothing does not need OCR."""
        return bool(self.images) or self.vector

    def to_json(self) -> dict:
        return {"index": self.index, "width": self.width, "height": self.height, "rotation": self.rotation,
                "matrix": self.matrix, "blocks": self.blocks, "words": self.words, "images": self.images,
                "contents": self.contents, "links": self.links, "annots": self.annots, "label": self.label,
                "vector": self.vector, "shifted_fonts": self.shifted_fonts}

    @classmethod
    def from_json(cls, data: dict) -> "PageRead":
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data and key not in ("tables", "table_note", "source")})


def as_read(page: "fitz.Page | PageRead", textpage: "fitz.TextPage | None" = None) -> PageRead:
    """The page's PageRead: the object itself, or a read of a fitz page (one read, kept on the returned object)."""
    return page if isinstance(page, PageRead) else PageRead.from_page(page, textpage)


class _OverBudget(BaseException):
    """Raised inside a table search that has used its time. A BaseException, so no `except Exception` in the search
    swallows it."""


TABLE_BUDGET_NOTE = "tables skipped: time limit"
TABLE_FAILED_NOTE = "tables skipped: search failed"


def budgeted(work, budget_s: float) -> tuple[object, str]:
    """Run work() in the calling thread, for at most budget_s seconds, and return (result, "") or (None, note).

    The search runs inside the caller's document lifetime: it has finished (or stopped) when this returns, so the caller
    may close the document at once and no search is left holding a page of a closed document. The time limit is enforced
    by a trace function that runs at each new Python call (find_tables is made of such calls); a failure is a note,
    never an exception. A call that never returns to Python cannot be stopped this way; that is the one limit."""
    deadline = time.monotonic() + budget_s

    def stop_at_deadline(frame, event, arg):  # called on every new call: cheap, and it is the only place a search can stop
        if time.monotonic() > deadline:
            raise _OverBudget()
        return None

    previous = sys.gettrace()
    failure = None
    sys.settrace(stop_at_deadline)
    try:
        value = work()
        note = ""
    except _OverBudget:
        value, note = None, TABLE_BUDGET_NOTE
    except SoftTimeLimitExceeded:  # the task's own time limit, not this page's: the task has to stop
        raise
    except Exception as exc:  # noqa: BLE001 - a failed search is a note on the page, never a failed upload
        value, note, failure = None, TABLE_FAILED_NOTE, exc
    finally:
        sys.settrace(previous)  # restored before anything is logged, so the log call is never stopped
    if failure is not None:
        log.warning("A page's table search failed: %s", failure, exc_info=failure)
    return value, note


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


def _visible_lines(page: "fitz.Page | PageRead") -> list[dict]:
    """Text lines in visible-page coordinates."""
    read = as_read(page)
    rot = read.rotation_matrix  # text coordinates are unrotated; map them to the visible sheet
    out = []
    for block in read.blocks:
        for line in block.get("lines", []):
            spans = []
            for sp in line.get("spans", []):
                text = fix_text(sp["text"], inline=True)
                if text.strip():
                    box = fitz.Rect(sp["bbox"]) * rot if read.rotation else fitz.Rect(sp["bbox"])
                    spans.append((sp["size"], text, box))
            if not spans:
                continue
            r = fitz.Rect(line["bbox"]) * rot if read.rotation else fitz.Rect(line["bbox"])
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


def sheet_context(document: "fitz.Document | list[PageRead] | dict[int, PageRead]") -> SheetContext:
    """Read once per PDF. Any trouble leaves the context empty: each page can still be read on its own. Takes the
    PageReads of the set (by page index) or a document."""
    try:
        seen: Counter = Counter()
        index: dict[str, str] = {}
        visible: dict[int, list[dict]] = {}
        pages = 0
        items = sorted(document.items()) if isinstance(document, dict) else list(enumerate(document))
        for i, page in items:
            if page is None:
                continue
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
    except SoftTimeLimitExceeded:
        raise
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


def _sheet_number(label: str, spans: list[tuple[float, str, float, float]]) -> str:
    """The largest number-like text of the title block, whole or printed in pieces. The PDF's own page label decides
    between candidates when it names one of them."""
    singles = [(size, t) for size, t, _, _ in spans if SHEET_NUMBER.match(t)]
    joined = joined_sheet_number(spans)
    candidates = [t for _, t in singles]
    if joined and (not singles or spans[0][0] > singles[0][0] * 1.25):
        candidates.insert(0, joined)  # a small tag or drawing reference never beats a much larger split number
    elif joined:
        candidates.append(joined)
    named = {_number_key(t) for t in re.split(r"[\s\x00]+|(?<=[A-Za-z])-(?=[A-Z]{1,2}-?\d)", label or "")
             if SHEET_NUMBER.match(t)}
    return next((c for c in candidates if _number_key(c) in named), candidates[0] if candidates else "")


def guess_sheet_info(page: "fitz.Page | PageRead", context: SheetContext | None = None,
                     textpage: "fitz.TextPage | None" = None) -> tuple[str, str]:
    """Sheet number and title from the title block (bottom-right). `context` (see sheet_context) says what the rest of
    the set shows; without it the page is read on its own.

    Title, most reliable first: the text under a printed title field name; the set's drawing list; the largest text of
    the title block that reads like a drawing title."""
    context = context or SheetContext()
    read = as_read(page, textpage)
    w = read.rect.width
    lines = context.lines.pop(read.index, None)  # read by sheet_context already
    if lines is None:
        lines = _visible_lines(read)
    corner = [line for line in lines if _in_corner(line, read)]
    spans = sorted(((size, t, r.x0, r.y0) for line in corner for size, t, r in line["spans"]
                    if r.x0 > w * 0.6 and r.y0 > read.rect.height * 0.6), key=lambda s: -s[0])
    number = _sheet_number(read.label, spans)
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
    return number[:50], split_glued_title(title)[:255]


def is_scanned(page: "fitz.Page | PageRead", text: str | None = None) -> bool:
    """A page with images but (almost) no text and no vector drawings is a scan."""
    read = as_read(page)
    text = page_text(read) if text is None else text
    return len(text.strip()) < 20 and not read.vector and bool(read.images)


def _render(page: "fitz.Page", out_path: str, max_px: int, dpi: float, thumb_path: str | None = None) -> tuple[int, int, float]:
    """Save the page as an image (no larger than max_px on its long side) and, when asked, its small thumbnail."""
    pw, ph = page.rect.width, page.rect.height
    if not pw or not ph:
        raise ValueError("This page has no size")
    zoom = dpi / 72
    if max(pw, ph) * zoom > max_px:
        zoom = max_px / max(pw, ph)
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    # Use Python's file handling so deeply nested Windows storage paths work too.
    with open(out_path, "wb") as output:
        output.write(pix.tobytes("png"))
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
ARGV_JOBS_CHARS = 30_000  # a longer job list (a big set on few processors) does not fit on a command line: sent on stdin


class PageRenderer:
    """Renders the pages of a PDF that still need an image, in background processes (RENDER_PROCS at once, each taking
    every RENDER_PROCS-th page). All pages are started at once, not a batch at a time, so the page analysis in this
    process takes each page as soon as it is ready and never waits for a batch to finish.

    Separate processes because the upload worker is a daemon process, which cannot start child processes with
    multiprocessing. A page that no process rendered (a failed process, a stalled one) is not returned by `take`, and the
    caller renders it itself."""

    def __init__(self, path: str, jobs: list[dict]):
        self._cond = threading.Condition()
        self._ready: dict[int, dict] = {}
        self._pending = {job["index"] for job in jobs}
        self._procs: list[subprocess.Popen] = []
        self._last_progress = time.monotonic()
        if not jobs:
            return
        for k in range(min(RENDER_PROCS, len(jobs))):
            chunk = jobs[k::RENDER_PROCS]
            indexes = {job["index"] for job in chunk}
            listed = json.dumps(chunk)  # ASCII, so non-ASCII paths pass through either way
            piped = len(listed) > ARGV_JOBS_CHARS
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-m", "app.services.documents.render_worker", path, "-" if piped else listed],
                    stdin=subprocess.PIPE if piped else None, stdout=subprocess.PIPE, text=True, encoding="utf-8",
                    errors="replace")
                if piped:
                    with proc.stdin:
                        proc.stdin.write(listed)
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
                    self._ready[item["index"]] = item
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

    def take(self, index: int) -> dict | None:
        """The page as its render process reported it, once it is done: {w, h, dpi, read (PageRead JSON), tables,
        table_note}. None when no process rendered it. The tables are None with a note when they were not found in time."""
        with self._cond:
            while index in self._pending:
                if time.monotonic() - self._last_progress > RENDER_STALL_S:
                    log.warning("Page renders stalled; the remaining pages are rendered in this process")
                    self._stop_locked()
                    break
                self._cond.wait(1.0)
            return self._ready.pop(index, None)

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
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        db.rollback()
        log.exception("Context indexing unavailable for PDF %s", file_id)
        return False


def _save_rendered_context(db, read: PageRead, sheet: Sheet, ocr_words: list[dict] | None,
                           ocr_pending: bool = False) -> bool:
    """Save one page's context row. `ocr_pending`: a scanned page whose OCR is queued; it is saved as waiting for that OCR
    (no OCR runs here). `ocr_words` given: the words of that OCR, used as they are."""
    sheet_id, file_id = sheet.id, sheet.file_id
    try:
        from app.core.context_db import ContextSessionLocal, init_context_database
        from app.services.context.extract import extract_page_context, page_context_metadata
        from app.services.context.models import ContextPage
        from app.services.context.store import save_page_context
        from app.services.documents.ocr_fallback import SCANNED_REASON

        try:
            if ocr_pending:
                payload = extract_page_context(read, sheet, ocr_words=[], allow_ocr=False)
                payload = {**payload, "status": "needs_ocr", "error": SCANNED_REASON}
            else:
                payload = extract_page_context(read, sheet, ocr_words=ocr_words, allow_ocr=False)
        except SoftTimeLimitExceeded:
            raise
        except Exception:
            log.exception("Could not extract context for sheet %s", sheet_id)
            payload = {**page_context_metadata(sheet), "status": "failed", "error": "PDF page context extraction failed."}
        # Keep the source document present until the separate context transaction is committed.
        if db.query(PlanFile.id).filter(PlanFile.id == file_id).with_for_update().scalar() is None:
            db.rollback()
            return False
        if not init_context_database():
            db.rollback()
            return False
        with ContextSessionLocal() as context:
            previous = context.get(ContextPage, sheet_id) if payload["status"] != PAGE_OK else None
            if previous is None or previous.status != PAGE_OK:
                save_page_context(context, document_id=file_id, **payload)
                context.commit()
        db.commit()
        return True
    except SoftTimeLimitExceeded:
        raise
    except Exception:
        db.rollback()
        log.exception("Could not write context for sheet %s. Remaining pages can be indexed separately.", sheet_id)
        return False


def _save_failed_page_context(db, f: PlanFile, index: int, page_id: str, error: str) -> bool:
    """A page that could not be read still gets its context row, with status failed and the reason, so every page of the
    PDF is accounted for in the saved context."""
    try:
        from app.core.context_db import ContextSessionLocal, init_context_database
        from app.services.context.store import save_page_context

        if not init_context_database():
            return False
        with ContextSessionLocal() as context:
            save_page_context(context, document_id=f.id, page_id=page_id, page_number=index + 1,
                              sheet_number=f"Page {index + 1}", title="", width=0, height=0, dpi=0, status="failed",
                              error=error[:1000], metadata={"tables": {"count": 0, "note": "page not read"}})
            context.commit()
        return True
    except SoftTimeLimitExceeded:
        raise
    except Exception:  # noqa: BLE001 - the context database may be down; the upload itself goes on
        log.exception("Could not save the failed context row for page %s of %s", index + 1, f.id)
        return False


def corner_waits(read: PageRead, text: str) -> bool:
    """A drawing with no text layer (outlined text) and no sheet number or title: its title block corner is read later,
    by a queued task (ocr_fallback.read_corner_page), never while the PDF renders."""
    return settings.ocr_enabled and len(text.strip()) < 20 and read.has_drawing()


def _add_page(db, f: PlanFile, page: "fitz.Page", read: PageRead, i: int, out_dir: str, start_order: int, planned: dict,
              rendered: dict | None, capture_context: bool) -> bool:
    """Save one page as a sheet: image, thumbnail, number, title, scale and its saved text. `read` is the page's one read
    (PageRead) and `rendered` the render process's report of the page image, when there is one. Returns whether context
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
        return _save_rendered_context(db, read, existing, None) if capture_context else False
    sid = planned.get(i) or uid()
    img = os.path.join(out_dir, f"{sid}.png")
    thumb = os.path.join(out_dir, f"{sid}_thumb.png")
    if rendered is not None and os.path.isfile(img) and os.path.isfile(thumb):
        width, height, dpi = rendered["w"], rendered["h"], rendered["dpi"]
    else:
        width, height, dpi = _render(page, img, settings.max_render_px, settings.render_dpi, thumb)

    from app.services.documents.ocr_fallback import CORNER_REASON, SCANNED_PENDING, SCANNED_REASON, read_state

    number, title = guess_sheet_info(read)  # the set-wide title is applied afterwards (_apply_set_titles)
    text = page_text(read)
    scanned = is_scanned(read, text)
    # A scanned page (no text layer) and a drawing whose title block is outlined are not read here: OCR of them takes
    # minutes, so each is saved as waiting and its OCR is queued once the render has finished (see
    # ocr_fallback.queue_scanned_pages). The upload never waits on OCR.
    waiting_reason = SCANNED_REASON if scanned else (
        CORNER_REASON if not (number or title) and corner_waits(read, text) else None)
    scale = detect_scale(text)
    sheet = Sheet(
        id=sid, project_id=f.project_id, file_id=f.id, page_index=i, number=number or f"Page {i + 1}", title=title,
        image_path=img, thumb_path=thumb, width=width, height=height, dpi=dpi,
        scale_text=scale[0] if scale else None, pixels_per_foot=dpi * scale[1] if scale else None,
        scale_source="detected" if scale else "none", sort_order=start_order + i,
    )
    db.add(sheet)
    if waiting_reason:
        db.add(WallPage(sheet_id=sid, ocr=read_state(SCANNED_PENDING, waiting_reason)))
    f.pages_done = max(f.pages_done, i + 1)
    db.commit()
    waiting = {"ocr_pending": True} if waiting_reason else {}
    return _save_rendered_context(db, read, sheet, None, **waiting) if capture_context else False


def refresh_page_after_corner(db, sheet: Sheet, words: list[dict] | None) -> None:
    """After the title-block corner of a page with no text layer was read: its number and title from those words (only
    where they are still the defaults), and its context row saved again. The page's full text is still unread, so the
    context row keeps the "needs OCR" status. Only this page's PDF page is read, never the whole PDF. The context is saved
    while the document is open: the page's tables are searched on it."""
    from app.services.documents.ocr_fallback import fill_identity

    plan = db.get(PlanFile, sheet.file_id)
    if plan is None or not os.path.isfile(plan.path):
        return
    if words:
        fill_identity(sheet, words)
    with fitz.open(plan.path) as document:
        read = PageRead.from_page(document[sheet.page_index])
        db.commit()
        _save_rendered_context(db, read, sheet, [])
    try:
        from app.services.documents.trade_processing import dispatch_trades_after_ocr

        dispatch_trades_after_ocr(db, plan.id)
    except Exception:  # noqa: BLE001
        log.exception("Could not check post-OCR trade dispatch for PDF %s", plan.id)


def refresh_page_after_ocr(db, sheet: Sheet, words: list[dict] | None) -> None:
    """After OCR has read one page, give it the number, title and scale its title block shows, and save its context row
    again from those words. Only this page is read (its PDF page, not a render of the whole PDF). `words` None or empty
    means the read found nothing: the context row then says so."""
    from app.services.documents.ocr_fallback import fill_identity

    plan = db.get(PlanFile, sheet.file_id)
    if plan is None or not os.path.isfile(plan.path):
        return
    if words:
        fill_identity(sheet, words)
        _, _, ocr_text = title_block_info(words, sheet.width, sheet.height)
        scale = detect_scale(ocr_text)
        if scale and sheet.scale_source == "none":
            sheet.scale_text, sheet.pixels_per_foot, sheet.scale_source = scale[0], sheet.dpi * scale[1], "detected"
    with fitz.open(plan.path) as document:
        read = PageRead.from_page(document[sheet.page_index])
        db.commit()
        _save_rendered_context(db, read, sheet, words or [])
    try:
        from app.services.documents.trade_processing import dispatch_trades_after_ocr

        dispatch_trades_after_ocr(db, plan.id)
    except Exception:  # noqa: BLE001
        log.exception("Could not check post-OCR trade dispatch for PDF %s", plan.id)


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


TOOK_TOO_LONG = "Reading this PDF took too long and was stopped. Split it into smaller parts and upload them."


def _apply_set_titles(db, file_id: str, reads: dict[int, PageRead], context: SheetContext, capture_context: bool) -> None:
    """Each page is saved as soon as it is rendered, with the title read from that page alone. Once every page has been
    read, a title the whole set reads differently (the drawing list, text repeated on every sheet) replaces it, and that
    page's context is saved again. A title that is no longer the page's own reading is left alone."""
    for i, read in sorted(reads.items()):
        try:
            alone = guess_sheet_info(read)[1]
            title = guess_sheet_info(read, context)[1]
            if title == alone:
                continue
            sheet = db.query(Sheet).filter_by(file_id=file_id, page_index=i).order_by(Sheet.created_at, Sheet.id).first()
            if sheet is None or sheet.title != alone:
                continue
            sheet.title = title
            db.commit()
            if capture_context:
                _save_rendered_context(db, read, sheet, None)
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # noqa: BLE001 - the page keeps the title read from the page itself
            db.rollback()
            log.exception("Could not apply the set's title to page %s of %s", i + 1, file_id)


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
        _, problem = check_pdf(f.path)  # refused at upload; a stored file that went bad since still ends with this message
        if problem:
            raise ValueError(problem)
        with fitz.open(f.path) as doc:
            f.page_count = doc.page_count
            db.commit()
            # Every page still missing starts rendering now, in background processes; the loop below saves each page as
            # soon as it is ready.
            have = {index: sid for sid, index in db.query(Sheet.id, Sheet.page_index).filter(Sheet.file_id == file_id)}
            planned: dict[int, str] = {k: uid() for k in range(doc.page_count) if k not in have}
            jobs = [{"index": k, "image": os.path.join(out_dir, f"{sid}.png"), "thumb": os.path.join(out_dir, f"{sid}_thumb.png"),
                     "max_px": settings.max_render_px, "dpi": settings.render_dpi, "tables": True}
                    for k, sid in planned.items()]
            renderer = PageRenderer(f.path, jobs)
            try:
                capture_context = _start_context_capture(db, f, doc)
                reads: dict[int, PageRead] = {}
                for i in range(doc.page_count):
                    # Each page is read once: by the render process that rendered it (text, pictures, links, labels and
                    # the tables it found within the time budget), or here when no process did. The wait for the render
                    # happens before the PDF's row is locked.
                    payload, failure = None, None
                    try:
                        payload = renderer.take(i) if i in planned else None
                        read = (PageRead.from_json(payload["read"]) if payload and payload.get("read")
                                else PageRead.from_page(doc[i]))
                        if payload:  # the tables the render process found (or the note saying why it did not)
                            read.tables, read.table_note = payload.get("tables"), payload.get("table_note") or ""
                        reads[i] = read
                    except SoftTimeLimitExceeded:
                        raise
                    except Exception as exc:  # noqa: BLE001 - one unreadable page must not lose the others
                        log.exception("Page %s of %s could not be read", i + 1, file_id)
                        failure = exc
                    f = db.query(PlanFile).filter_by(id=file_id).populate_existing().with_for_update().one_or_none()
                    if f is None or f.archived_at is not None:  # deleted (or replaced) while it was being processed: stop
                        return
                    try:
                        if failure is not None:
                            raise failure
                        capture_context = _add_page(db, f, doc[i], reads[i], i, out_dir, start_order, planned,
                                                    payload, capture_context)
                    except SoftTimeLimitExceeded:
                        raise
                    except Exception as exc:  # noqa: BLE001 - one damaged page must not lose the other pages
                        db.rollback()
                        log.exception("Page %s of %s could not be processed", i + 1, file_id)
                        unreadable.append(i + 1)
                        if capture_context:  # the page still gets its context row, saying it failed
                            _save_failed_page_context(db, f, i, planned.get(i) or have.get(i) or uid(), str(exc))
                # The drawing list and the text repeated on every title block need the whole set.
                _apply_set_titles(db, file_id, reads, sheet_context(reads), capture_context)
            finally:
                renderer.close()

        f = db.query(PlanFile).filter_by(id=file_id).populate_existing().with_for_update().one_or_none()
        if f is not None and f.archived_at is None:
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
            f.status = "failed"
            f.error = TOOK_TOO_LONG if isinstance(e, SoftTimeLimitExceeded) else str(e)[:1000] or type(e).__name__
            db.commit()
        raise
    finally:
        db.close()


# ---------- processing gate ----------
# A PDF is ready to open (its sheets can be read, floor plans opened and marked) only when every step below is done. The
# steps are the PDF's own work, in order: the pages rendered, each page's text saved in the document context, each sheet's
# number and title read, each page classified, and no scanned page still waiting for its OCR.
PROCESSING_STEPS = {
    "render": "Rendering pages",
    "page_text": "Saving page text",
    "title_block": "Reading sheet numbers and titles",
    "ocr": "Reading scanned pages with OCR",
}  # a trade's own steps carry their own labels; see app/trades/<trade>/processing.py
DONE, RUNNING, FAILED = "done", "running", "failed"


def _step(key: str, state: str, message: str) -> dict:
    return {"key": key, "label": PROCESSING_STEPS[key], "state": state, "message": message}


def _context_statuses(plan_id: str) -> dict[str, str] | None:
    """sheet id -> saved context status for this PDF; None when the context storage cannot be reached."""
    from app.core.context_db import ContextSessionLocal, init_context_database
    from app.services.context import store

    try:
        if not init_context_database():
            return None
        with ContextSessionLocal() as context:
            return store.page_statuses(context, plan_id)
    except Exception:  # noqa: BLE001 - an unreachable context database is a failed step, never a crash of the page
        log.exception("Could not read the saved page text of PDF %s", plan_id)
        return None


CONTEXT_STUCK_GRACE_S = 120  # a run still marked running this long after its hard time limit was killed by the worker


def _indexing_stuck(plan: PlanFile) -> bool:
    """True when the page-text indexing was started and has run past its hard time limit (plus a grace): the worker
    killed it, so nothing will finish it. A run that is merely queued has no start marker and is not stuck."""
    started = plan.context_index_started_at
    if started is None:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - started).total_seconds() > settings.context_task_hard_limit_s + CONTEXT_STUCK_GRACE_S


STUCK_GRACE_S = 1800  # work that should have started or finished this long ago, and has not, is treated as lost
RENDER_QUEUED_GRACE_S = 6 * 3600  # an upload the renderer never picked up
NOT_RUN = "Not run: the PDF could not be read."


def _older_than(moment: datetime | None, seconds: float) -> bool:
    if moment is None:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - moment).total_seconds() > seconds


def _last_saved(plan: PlanFile, sheets) -> datetime | None:
    """When the renderer last saved something of this PDF: its newest page, else the upload itself."""
    return max((sheet.created_at for sheet in sheets if sheet.created_at), default=plan.created_at)


def work_is_overdue(db: Session, plan: PlanFile) -> bool:
    """The pages were rendered long enough ago that work queued after the render has had its chance to start."""
    sheets = db.query(Sheet).filter(Sheet.file_id == plan.id).all()
    return _older_than(_last_saved(plan, sheets), STUCK_GRACE_S)


def _ocr_lost(until: str | None, overdue: bool) -> bool:
    """A page still waiting for an OCR task that will not come: its pending time lapsed, or it was never queued."""
    return datetime.fromisoformat(until) <= datetime.now(timezone.utc) if until else overdue


def _shown(numbers: list[int]) -> str:
    return ", ".join(map(str, numbers[:12])) + (" and more" if len(numbers) > 12 else "")


# OCR of scanned pages takes minutes per page on a CPU. It goes on in the background and never locks the PDF: the steps
# still say how many pages are left, and each page's text arrives when its read ends.
BACKGROUND_STEPS = ("title_block", "ocr")


def _trade_steps(db: Session, plan: PlanFile, shared: SharedProcessing) -> list[dict]:
    """The steps of every trade this PDF's project is bid on. One trade raising never hides another's progress, and
    never locks the PDF: its step is reported as failed instead."""
    from app.trades import registry

    project = db.get(Project, plan.project_id)
    out: list[dict] = []
    for module in registry.of_project(project):
        if module.processing_steps is None:
            continue
        try:
            out.extend(module.processing_steps(db, plan, shared))
        except Exception:  # noqa: BLE001 - the pages still open; the trade reports its own problem
            db.rollback()  # a failed query would otherwise break every later one in this request
            logging.getLogger(__name__).exception("Trade %s could not report its processing of PDF %s", module.key, plan.id)
            out.append({"key": f"{module.key}_steps", "label": f"{module.label} checks", "state": FAILED,
                        "message": f"{module.label} could not report its progress. The pages can still be opened."})
    return out


def processing_state(db: Session, plan: PlanFile) -> dict:
    """The PDF's processing gate: {"processing_done": bool, "steps": [{key, label, state, message}], "blocking": the
    message of the first step that keeps the PDF locked, or ""}. A step is done, running or failed. Only a running step
    (other than the OCR in BACKGROUND_STEPS) locks the PDF: a failed or stuck step is settled, shown as a warning, and the sheets open without its result. The
    one exception is a PDF whose render failed with nothing to open, which stays refused. Nothing here starts any work."""
    from app.services.documents.ocr_fallback import CORNER_REASON, SCANNED_PENDING

    sheets = {}
    for sheet in (db.query(Sheet.id, Sheet.page_index, Sheet.created_at).filter(Sheet.file_id == plan.id)
                  .order_by(Sheet.page_index, Sheet.created_at, Sheet.id)):
        sheets.setdefault(sheet.page_index, sheet)
    total = plan.page_count or len(sheets)
    pages = {sheet.id: index + 1 for index, sheet in sheets.items()}
    steps: list[dict] = []
    refused = False  # the render failed and nothing can be opened
    rendered = False  # the render is over: there are sheets to work on

    # 1. render: every page of the PDF is rendered and saved as a sheet. A page that could not be rendered is left out.
    saved_at = _last_saved(plan, sheets.values())
    stuck = (plan.status == "processing" and _older_than(saved_at, settings.render_task_hard_limit_s + STUCK_GRACE_S)
             or plan.status == "uploaded" and _older_than(saved_at, RENDER_QUEUED_GRACE_S))
    if plan.status == "failed":
        refused = True
        steps.append(_step("render", FAILED, plan.error or "The PDF could not be read."))
    elif stuck:
        refused = not sheets
        steps.append(_step("render", FAILED, f"Rendering stopped before it finished ({len(sheets)} of {total or '?'} pages "
                                             "saved). Upload the PDF again to read the rest."))
    elif plan.status != "ready":
        shown = f"{max(plan.pages_done or 0, len(sheets))} of {total}" if total else "the PDF"
        steps.append(_step("render", RUNNING, f"Rendering pages: {shown}"))
    elif len(sheets) < total:
        rendered, refused = bool(sheets), not sheets
        missing = [number for number in range(1, total + 1) if number - 1 not in sheets]
        steps.append(_step("render", FAILED, plan.error or f"Page(s) {_shown(missing)} could not be read and were left out."))
    else:
        rendered = True
        steps.append(_step("render", DONE, f"{total} pages rendered"))
    count = len(sheets)  # the later steps work on the pages that exist

    def after_render(key: str, waiting: str) -> None:
        if steps[0]["state"] == FAILED:
            steps.append(_step(key, FAILED, NOT_RUN))
        else:
            steps.append(_step(key, RUNNING, waiting))

    overdue = rendered and _older_than(saved_at, STUCK_GRACE_S)

    # 2. page_text: every page's context row is saved with a final status (ok, needs_ocr or no_text).
    if not rendered:
        after_render("page_text", "Waiting for the pages to render")
    else:
        statuses = _context_statuses(plan.id) if settings.context_database_url else None
        if statuses is None:
            steps.append(_step("page_text", FAILED, "The document context storage is not available."))
        else:
            failed = sorted(pages[sid] for sid, status in statuses.items() if sid in pages and status == "failed")
            saved = sum(1 for sid in pages if statuses.get(sid) in PAGE_FINAL)
            settled = saved + len(failed) >= count
            problem = None
            if not settled and _indexing_stuck(plan):
                problem = ("Page text indexing did not finish within its time limit and was stopped "
                           f"({saved} of {count} pages saved). Retry indexing.")
            elif not settled and plan.context_index_error:
                problem = f"{plan.context_index_error} {saved} of {count} pages saved; the rest are pending. Retry indexing."
            elif not settled and overdue and plan.context_index_started_at is None:
                problem = f"Page text indexing never ran ({saved} of {count} pages saved). Retry indexing."
            if failed and (settled or problem):
                steps.append(_step("page_text", FAILED, f"Page text could not be saved for page(s) {_shown(failed)}. "
                                                        "Retry indexing."))
            elif problem:
                steps.append(_step("page_text", FAILED, problem))
            elif not settled:
                steps.append(_step("page_text", RUNNING, f"Saving page text: {saved} of {count}"))
            else:
                steps.append(_step("page_text", DONE, f"Page text saved for all {count} pages"))

    waiting = (db.query(WallPage.sheet_id, WallPage.ocr["reason"].as_string().label("reason"),
                        WallPage.ocr["pending_until"].as_string().label("pending_until"))
               .join(Sheet, Sheet.id == WallPage.sheet_id)
               .filter(Sheet.file_id == plan.id, WallPage.ocr["status"].as_string() == SCANNED_PENDING).all())

    def ocr_step(key: str, rows: list, running: str, lost_text: str, done: str) -> None:
        lost = [row for row in rows if _ocr_lost(row.pending_until, overdue)]
        if len(rows) > len(lost):
            steps.append(_step(key, RUNNING, f"{running}: {len(rows) - len(lost)} left"))
        elif lost:
            numbers = sorted(pages[row.sheet_id] for row in lost if row.sheet_id in pages)
            steps.append(_step(key, FAILED, f"{lost_text} on page(s) {_shown(numbers)}: the OCR job was lost. "
                                            "The pages can be opened; retry OCR from the page list."))
        else:
            steps.append(_step(key, DONE, done))

    # 3. title_block: no sheet number or title is still waiting for its title block corner to be read.
    if not rendered:
        after_render("title_block", "Waiting for the pages to render")
    else:
        ocr_step("title_block", [row for row in waiting if row.reason == CORNER_REASON],
                 "Reading sheet numbers and titles", "Sheet numbers and titles were not read", "Sheet numbers and titles read")

    # 4. ocr: no scanned page is still waiting for its OCR.
    ocr_step("ocr", waiting, "Reading scanned pages with OCR", "Scanned text was not read", "No scanned page is waiting for OCR")

    # 5. Each trade this project is bid on adds its own steps for backward-compatible gate assertions,
    #    while trade_pipelines reports persisted, independent per-trade progress.
    shared_steps = list(steps)
    page_text_step = next((s for s in shared_steps if s["key"] == "page_text"), None)
    shared_done = bool(
        rendered and not refused and (page_text_step is None or page_text_step["state"] != RUNNING)
    )
    from app.services.documents.trade_processing import build_file_trade_pipelines

    project = db.get(Project, plan.project_id)
    trade_pipelines = build_file_trade_pipelines(
        db, project, plan, shared_done=shared_done, render_failed=steps[0]["state"] == FAILED, overdue=overdue
    )

    steps.extend(_trade_steps(db, plan, SharedProcessing(
        rendered=rendered, render_failed=steps[0]["state"] == FAILED, pages=pages, overdue=overdue)))
    # Classifying is shown before the OCR, the order estimators know.
    at = {step["key"]: index for index, step in enumerate(steps)}
    if "classify" in at:
        steps.insert(at["ocr"], steps.pop(at["classify"]))

    blocking = next((step["message"] for step in steps
                     if step["state"] == RUNNING and step["key"] not in BACKGROUND_STEPS
                     or refused and step["key"] == "render"), "")
    return {
        "processing_done": not blocking,
        "shared_done": shared_done,
        "shared_steps": shared_steps,
        "trade_pipelines": trade_pipelines,
        "steps": steps,
        "blocking": blocking,
    }


def require_processed(db: Session, sheet: Sheet) -> None:
    """Refuse a floor plan's sheet while its PDF is still being processed: 409 with the step not finished yet."""
    plan = db.get(PlanFile, sheet.file_id)
    if plan is None:
        return
    state = processing_state(db, plan)
    if not state["processing_done"]:
        raise HTTPException(409, f"Processing is not finished yet: {state['blocking']}")
