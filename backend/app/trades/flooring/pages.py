"""Step 2: which pages of a drawing set flooring works from, read from the PDF's own text (no AI, no cost).

A page is marked when it prints the title of a finish plan, of a floor plan, or the heading of a room finish schedule.
A title counts only when it is set as a title: clearly larger than the page's ordinary text, or with a scale printed
beside it. That keeps out drawing indexes ("A-101  FIRST FLOOR PLAN"), notes ("SEE FINISH SCHEDULE") and legends.
Demolition, ceiling, MEP, structural, site, roof, egress and zoning drawings are not flooring floor plans.
A scan with no text layer gives nothing here."""

import re
import statistics

from app.services.documents.search import page_lines
from app.trades.flooring.contract import FINISH_PLAN, FINISH_SCHEDULE, FLOOR_PLAN, PageInfo

FINISH_TITLE = re.compile(r"\b(?:(?:FINISH(?:ES)?|FLOORING)(?:\s+FLOOR(?:ING)?)?|FLOOR(?:ING)?\s+FINISH(?:ES)?)\s+PLANS?\b")
PLAN_TITLE = re.compile(r"\b(?:FLOOR|CELLAR|BASEMENT|CONSTRUCTION|MEZZANINE|PARTITION|DIMENSION(?:ED)?)\s+PLANS?\b")
# Drawings whose "plan" is not a plan of floors to be finished.
NOT_FLOORING = re.compile(
    r"\b(?:DEMO|DEMOLITION|CEILING|REFLECTED|RCP|LIGHTING|POWER|ELECTRICAL|MECHANICAL|HVAC|PLUMBING|SPRINKLER|"
    r"FIRE|ALARM|FRAMING|STRUCTURAL|FOUNDATION|SLAB|ROOF|SITE|EGRESS|LIFE\s+SAFETY|KEY|SECURITY|STAIRS?|SIGNAGE|"
    r"FURNITURE|EQUIPMENT|ZONING|AREA|DOORS?|WINDOWS?|ANCHOR|PIPING|DRAINAGE|GAS|DETAILS?)\b")
NOT_A_TITLE = re.compile(r"\b(?:NOTES?|LEGEND|SCHEDULE|SEE|REFER|SHOWN|PER|SHALL|WITH)\b|[;:]")
# Sheet numbers of other disciplines: a plan printed on them is theirs.
OTHER_SHEET = re.compile(r"^(?:E|M|P|S|F|C|L|T|G|Z|H|D|FA|FP|FAD|LP|EL|ME|PL|MP|EG|LS|AS)[-.\s]?\d")
SHEET_NUMBER = re.compile(r"^[A-Z]{1,3}[-.]?\d{1,4}(?:\.\d{1,2})?[A-Z]?$")
SCHEDULE_HEADING = re.compile(
    r"^(?:[A-Z0-9&/]+\s+){0,3}?FINISH(?:ES)?\s+(?:SCHEDULE|MATRIX)(?:\s+\d+\s+OF\s+\d+)?(?:\s*[-–(].*)?$")
NOT_ROOM_SCHEDULE = re.compile(r"\b(?:DOOR|WINDOW|HARDWARE|EXTERIOR|CANOPY|FACADE|FAÇADE|FURNITURE|SEE|REFER|PER|TO)\b")
TITLE_NUMBER = re.compile(r"^\(?\d{1,2}[A-Z]?\)?(?:\s*[=.)|]\s*|\s+(?![A-Z]{2}\b|FLOOR\b))")
SCALE_TEXT = re.compile(r"\bSCALE\b|\d\s*\"\s*=\s*\d+\s*['’]|\bN\.?T\.?S\b", re.I)
TITLE_RATIO = 1.3       # a title is at least this much taller than the page's ordinary text
MAX_TITLE_CHARS = 70


def _height(line: dict) -> float:
    if "height" in line:
        return line["height"]  # two lines joined: the box is as tall as both, the letters are not
    x0, y0, x1, y1 = line["box"]
    return min(x1 - x0, y1 - y0) or 1.0  # text running up the page is as tall as its box is wide


def _clean(text: str) -> str:
    return TITLE_NUMBER.sub("", " ".join(text.upper().split()))


def _scale_beside(line: dict, lines: list[dict]) -> bool:
    x0, y0, x1, y1 = line["box"]
    h = _height(line)
    return any(other is not line and SCALE_TEXT.search(other["text"]) and x0 - 3 * h <= other["box"][0] <= x1 + 10 * h
               and y0 - h <= other["box"][1] <= y1 + 4 * h for other in lines)


def _sheet_number(lines: list[dict], width: float, height: float) -> str:
    corner = [l for l in lines if l["box"][0] > 0.8 * width and l["box"][1] > 0.8 * height
              and SHEET_NUMBER.match(l["text"].strip())]
    return max(corner, key=_height)["text"].strip() if corner else ""


def _schedule_columns(heading: dict, lines: list[dict]) -> bool:
    """Are the column headings of a room finish table (floor, base, wall) printed under this heading?"""
    x0, _, _, y1 = heading["box"]
    reach = 60 * _height(heading)
    found = set()
    for line in lines:
        lx, ly = line["box"][0], line["box"][1]
        if x0 - reach / 2 <= lx <= x0 + reach and y1 - 2 <= ly <= y1 + reach / 3:
            m = re.match(r"^(FLOOR(?:ING)?|BASE|WALLS?)(?:\s+(?:FINISH(?:ES)?|MATERIAL))?$", line["text"].strip().upper())
            if m:
                found.add(m.group(1)[:4])
    return len(found) >= 2


def _stacked_headings(lines: list[dict]) -> list[dict]:
    """A heading a title block breaks over two lines ("INTERIOR FINISH" / "SCHEDULE 1 OF 2"), joined into one."""
    tops = [l for l in lines if re.search(r"\bFINISH(?:ES)?$", l["text"].strip().upper())]
    unders = [l for l in lines if re.match(r"(?:SCHEDULE|MATRIX)\b", l["text"].strip().upper())]
    out = []
    for top in tops:
        x0, y0, x1, y1 = top["box"]
        h = _height(top)
        for under in unders:
            a0, b0, a1, b1 = under["box"]
            if 0.8 * h <= _height(under) <= 1.25 * h and a0 < x1 and x0 < a1 and -0.5 * h <= b0 - y1 <= 0.6 * h:
                out.append({"text": f'{top["text"].strip()} {under["text"].strip()}',
                            "box": [min(x0, a0), y0, max(x1, a1), b1], "height": max(h, _height(under))})
    return out


def _classify(lines: list[dict], width: float, height: float) -> tuple[list[str], str, str]:
    """(kinds, title, reason) for one page's text lines."""
    body = statistics.median(_height(l) for l in lines)
    number = _sheet_number(lines, width, height)
    found: dict[str, tuple[float, str, str]] = {}  # kind -> (text height, printed text, reason)

    def keep(kind: str, line: dict, reason: str) -> None:
        if kind not in found or _height(line) > found[kind][0]:
            found[kind] = (_height(line), re.sub(r"^\d{1,2}[A-Z]?\s*[=.)|]\s*", "", line["text"].strip()), reason)

    for line in lines + _stacked_headings(lines):
        text = _clean(line["text"])
        if not text or len(text) > MAX_TITLE_CHARS:
            continue
        large = _height(line) >= TITLE_RATIO * body
        if SCHEDULE_HEADING.match(text) and not NOT_ROOM_SCHEDULE.search(text):
            if large or _schedule_columns(line, lines):
                keep(FINISH_SCHEDULE, line, f'Heading "{line["text"].strip()}" is printed on the page')
            continue
        if "PLAN" not in text or text.endswith((".", ",")) or text.startswith(("AND ", "OR ")):
            continue  # the end of a sentence in a note
        finish = bool(FINISH_TITLE.search(text))
        if not finish and not PLAN_TITLE.search(text):
            continue
        # "FINISH PLAN @ WC ON 16TH FLOOR" is still a title; only words that make a note or a list disqualify it.
        if NOT_FLOORING.search(text) or NOT_A_TITLE.search(text) or (number and OTHER_SHEET.match(number)):
            continue
        if not large and not _scale_beside(line, lines):
            continue
        keep(FINISH_PLAN if finish else FLOOR_PLAN, line, f'Drawing title "{line["text"].strip()}" is printed on the page')

    kinds = [k for k in (FINISH_PLAN, FLOOR_PLAN, FINISH_SCHEDULE) if k in found]
    if not kinds:
        return [], "", ""
    reason = "; ".join(found[k][2] for k in kinds) + (f" (sheet {number})" if number else "")
    return kinds, found[kinds[0]][1], reason


def find_pages(document) -> list[PageInfo]:
    """The finish plan, floor plan and finish schedule pages of a PDF, in page order."""
    out = []
    for index, page in enumerate(document):
        lines = page_lines(page, 72)
        if not lines:
            continue
        kinds, title, reason = _classify(lines, page.rect.width, page.rect.height)
        if kinds:
            out.append(PageInfo(page_index=index, kinds=tuple(kinds), title=title, reason=reason))
    return out
