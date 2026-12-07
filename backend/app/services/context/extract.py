"""Extract searchable, source-grounded evidence from one rendered PDF page."""

from collections import defaultdict
from fractions import Fraction
import logging
import re

import fitz

from app.core.config import settings
from app.models import Sheet
from app.services.ai.wall_pipeline_providers import LEGEND_TAG, MATERIAL, _legend_candidates, tag_key
from app.services.documents.ocr import ocr_enabled, sheet_ocr
from app.services.context.store import PAGE_NEEDS_OCR, PAGE_NO_TEXT, PAGE_OK
from app.services.context.table_speed import fast_tables
from app.services.documents.pdf_processing import PageRead, as_read, budgeted, fix_text, printed_scales

log = logging.getLogger(__name__)
HEADINGS = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in (
    ("wall_schedule", r"\b(?:wall|partition)\s+(?:type\s+)?(?:schedule|types|assemblies|legend|details)\b"),
    ("floor_plan", r"\b(?:(?:floor|cellar|basement|roof)\s+plans?|level\s+\d+\s+plan)\b"),
    ("general_notes", r"\b(?:general|construction|architectural|partition|wall)\s+notes\b"),
    ("specifications", r"\b(?:technical\s+)?specifications\b"),
    ("door_schedule", r"\bdoor\s+schedule\b"),
    ("window_schedule", r"\bwindow\s+schedule\b"),
    ("finish_schedule", r"\b(?:room\s+)?finish(?:es)?\s+schedule\b"),
    ("detail", r"\b(?:construction\s+)?details?\b"),
    ("section", r"\b(?:building|wall|detail)\s+sections?\b"),
    ("elevation", r"\b(?:building|exterior|interior)\s+elevations?\b"),
    ("legend", r"\b(?:symbols?\s+)?legend\b"),
    ("sheet_index", r"\b(?:drawing|sheet)\s+index\b"),
))
# A drawing number: two or more digits ("A-300", "A101.1"), or one digit with a decimal ("A-5.1", "A1.0").
DRAWING_NO = r"[A-Z]{1,3}\s*[-‑–—.]?\s*(?:\d{2,4}(?:\.\d{1,3})?|\d\.\d{1,2})[A-Z]?"
REFERENCE = re.compile(
    rf"(?<!\w)(?:\b(?:(?:refer\s+to|see|on)\s+)?(?:sheets?|drawings?|dwgs?\.?)\s+(?:no\.?\s*)?"
    rf"|\b(?:detail\s+)?(?P<mark>\d{{1,4}}[A-Z]?)\s*/\s*)(?P<sheet>{DRAWING_NO})(?![\w.-])", re.I,
)
# "SEE SHEETS A-300, A-301 AND A-302": the numbers after the first. No space inside a number here, so words and sizes
# after "and" are not read as sheets.
MORE_SHEETS = re.compile(r"\s*(?:,|&|\band\b)\s*(?P<sheet>[A-Z]{1,3}[-‑–—.]?(?:\d{2,4}(?:\.\d{1,3})?|\d\.\d{1,2})[A-Z]?)(?![\w.-])",
                         re.I)
WALL_PREFIX = re.compile(r"\b(?:wall|partition)\s+(?:type|tag)\s*[:#=]?\s*$", re.I)
WALL_CODE = re.compile(r"^WT\s*[-‑–—.]?\s*\d", re.I)
SHEET_ONLY = re.compile(rf"^{DRAWING_NO}$")
SHORT_NUMBER = re.compile(r"^[A-Z]{1,3}\s*[-‑–—.]?\s*\d\.")  # "R2.5" can be a radius: a callout only beside a bubble number
SEE_SHEET = re.compile(rf"\b(?:see|refer\s+to|per)\s+(?:sheets?\s+|drawings?\s+|dwgs?\.?\s*)?(?P<sheet>{DRAWING_NO})(?![\w.-])",
                       re.I)
CALLOUT_MARK = re.compile(r"^(?:\d{1,2}|[A-Z])$")
FLOOR_LABEL = re.compile(
    r"^(?:(?:\d{1,2}(?:ST|ND|RD|TH)|FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH|GROUND|"
    r"MEZZ(?:ANINE)?\.?)\s*(?:FL(?:OOR)?\.?|LEVEL)?|LEVEL\s*\d{1,2}|CELLAR|BASEMENT|ROOF(?:\s*DECK)?|PENTHOUSE|"
    r"BULKHEAD)$", re.I)
FEET = re.compile(r"^(\d{1,3})\s*['′]")
MAX_FLOOR_FT = 40
CEILING_MIN_FT, CEILING_MAX_FT = 7, 20  # shorter vertical dimensions are door and window heights
CEILING_WORDS = re.compile(r"(?<![A-Za-z])(?:CLG\.?|CEILING|CLEAR\s+HEIGHT|CLR\.?\s*HT\.?)(?![A-Za-z])", re.I)
AFF_WORDS = re.compile(r"(?<![A-Za-z])A\.?\s?F\.?\s?F\.?(?![A-Za-z])", re.I)
SECTION_WIDTH_PX = 2200        # the drawn building of a section reaches this far right of its level marks
TITLE_BLOCK_SHARE = 0.75      # a sheet number printed in the bottom-right corner is the drawing's own title block
LEVEL_REACH_PX = 600           # a floor-to-floor dimension string stands this close to its level marks
MIN_LEVELS = 3
EXTRACTOR_VERSION = 12         # bump when extraction gains new information: older saved pages are indexed again
SPARSE_LINES = 25              # fewer text lines than this on a big drawing page means the text may be outlines
SPARSE_DRAWING_BYTES = 20_000
UNREADABLE_TITLE_LINES = 60
MAX_IMAGES = 30
MIN_IMAGE_SHARE = 0.02         # smaller pictures are logos and symbols, not drawings
MAX_TABLES, MAX_TABLE_ROWS = 12, 300  # every page's ruled tables are kept (up to these counts), within the time budget
# A height a drawing names by its two ends: "FLOOR TO DECK 12'-6\"", "F.F. TO F.F.", "DECK TO DECK", "CLG. TO CLG.",
# "FIN. FLR. TO U/S OF SLAB", "FLOOR TO HIGH ROOF". Each end is turned into one plain word for the estimator.
_END = (r"(?:(?P<{0}floor>F\.?\s?F\.?|FIN(?:ISH(?:ED)?)?\.?\s*FL(?:OOR|R)?\.?|FL(?:OOR|R)?\.?)|"
        r"(?P<{0}deck>(?:U/?S\.?\s*(?:OF\s*)?)?(?:DECK|SLAB|STRUCTURE)|T\.?O\.?\s*(?:DECK|SLAB|STEEL))|"
        r"(?P<{0}ceiling>CEILING|CLG\.?)|(?P<{0}roof>(?:HIGH|LOW|MAIN)?\s*ROOF))")
LABELED_HEIGHT = re.compile(r"(?<![A-Za-z])" + _END.format("a_") + r"\s*(?:TO|-|/|–)\s*" + _END.format("b_")
                            + r"(?![A-Za-z])", re.I)


def height_label(match: re.Match) -> str:
    """ "F.F. TO U/S OF SLAB" -> "floor to deck"; "HIGH ROOF" keeps its word."""
    def end(prefix: str) -> str:
        for name in ("floor", "deck", "ceiling", "roof"):
            value = match.group(prefix + name)
            if value:
                return " ".join(value.split()).lower() if name == "roof" else name
        return ""
    return f"{end('a_')} to {end('b_')}"


HEIGHT_WORDS = re.compile(
    r"(?<![A-Za-z])(?:HT\.?|HGT\.?|HEIGHT|HIGH|TALL|CLG\.?|CEILING|A\.?F\.?F\.?|"
    r"T\.?O\.?\s*(?:WALL|PARAPET|SLAB|STEEL|DECK|PLATE))(?![A-Za-z])", re.I)
ELEVATION = re.compile(
    r"(?<![A-Za-z])(?:EL|ELEV)\.?\s*[:=]?\s*[+\-±]?\d[\d.,]*(?:\s*['′]\s*-?\s*\d+(?:\s+\d+/\d+)?\s*[\"″]?)?", re.I)
FIRE_RATING = re.compile(r"(?<![\w.])\d(?:\.\d)?\s*-?\s*(?:HRS?|HOURS?)(?![A-Za-z])\.?", re.I)
DIMENSION = re.compile(
    r"(?<![\w.])(?:\d+(?:\.\d+)?\s*['′](?:\s*-?\s*\d+(?:\s+\d+/\d+)?\s*[\"″])?"
    r"|\d+(?:\.\d+|\s+\d+/\d+|/\d+)?\s*(?:[\"″]|mm\b|cm\b|ft\b|inches?\b))(?!\w)", re.I,
)


def _box(rect: fitz.Rect, transform: fitz.Matrix) -> list[float]:
    return [round(value, 2) for value in rect * transform]


def _image_boxes(read: PageRead) -> list[dict]:
    """Pictures on the page as {bbox, width, height}, from the page's read (PageRead.images)."""
    return [{"bbox": tuple(rect), "width": image["width"], "height": image["height"]}
            for image in read.images for rect in image["rects"]]


def _pdf_lines(read: PageRead, transform: fitz.Matrix) -> list[dict]:
    lines = []
    for block_index, block in enumerate(read.blocks):
        for line_index, line in enumerate(block.get("lines", [])):
            text = "".join(fix_text(span["text"], inline=True) for span in line["spans"]).replace("\x00", "").strip()
            if text:
                lines.append({"text": text, "box": _box(fitz.Rect(line["bbox"]), transform), "source": "pdf",
                              "block_index": block_index, "line_index": line_index})
    return lines


STACKED_NUMERATOR = re.compile(r"(?P<head>\d+\s*['′]\s*-\s*)(?P<digits>\d{2,3})$")
DENOMINATOR = re.compile(r'^(?P<den>\d{1,2})["″]$')


def _join_stacked_fractions(read: PageRead, lines: list[dict], transform: fitz.Matrix) -> list[dict]:
    """Rebuild inch fractions that CAD drew as a small stacked pair: 84'-10 3/4" is exported as "84'-103" plus a
    separate 4" printed on top of its end, which no reader can tell from 103 and 4 inches."""
    words = [(fitz.Rect(word[:4]), word[4]) for word in read.words]
    denominators = [(rect, DENOMINATOR.match(text)) for rect, text in words if DENOMINATOR.match(text)]
    if not denominators:
        return lines
    stacks = [(rect, text, match) for rect, text in words if (match := STACKED_NUMERATOR.search(text))]
    rewritten, dropped = {}, []
    for rect, den in denominators:
        overlaps = [(((other & rect).get_area()), other, text, match) for other, text, match in stacks]
        area, other, text, match = max(overlaps, key=lambda item: item[0], default=(0, None, "", None))
        if match is None or area < 0.3 * rect.get_area():
            continue
        digits, denominator = match.group("digits"), int(den.group("den"))
        inches, numerator = (digits[:2], digits[2]) if len(digits) == 3 else (digits[0], digits[1])
        if int(inches) > 11 or not 0 < int(numerator) < denominator:
            continue
        rewritten[text] = text[:match.start("digits")] + f'{inches} {numerator}/{denominator}"'
        dropped.append((den.string, _box(rect, transform)))
    if not rewritten:
        return lines
    joined = []
    for row in lines:
        if any(row["text"] == text and _overlaps(row["box"], box) for text, box in dropped):
            continue
        tail = row["text"].rsplit(None, 1)[-1] if row["text"].split() else ""
        if tail in rewritten:
            row = {**row, "text": row["text"][:len(row["text"]) - len(tail)] + rewritten[tail]}
        joined.append(row)
    return joined


def _needs_ocr(read: PageRead, lines: list[dict], sheet: Sheet | None = None) -> bool:
    """True when the PDF's own text layer cannot be trusted to hold everything printed on the page."""
    if not lines:  # no text layer: a drawing or picture has text to read, a blank page has none
        return read.has_drawing()
    # Large embedded images may contain plan text even when the title block has a native text layer.
    image_threshold = read.rect.get_area() * 0.15
    if any((fitz.Rect(image["bbox"]) * read.rotation_matrix & read.rect).get_area() >= image_threshold
           for image in _image_boxes(read)):
        return True
    # Text exported as outlines (curves) leaves almost no text layer on a page full of vector drawing.
    if len(lines) >= UNREADABLE_TITLE_LINES:
        return False
    drawing_size = read.contents
    if drawing_size < SPARSE_DRAWING_BYTES:  # a mostly empty page or a plain text page is fully read already
        return False
    # A drawing page with little text, or whose sheet number could not be read, is probably missing title block text.
    number = (sheet.number if sheet is not None else "") or ""
    return len(lines) < SPARSE_LINES or not number or number.startswith("Page ")


def _overlaps(first: list[float], second: list[float]) -> bool:
    a, b = fitz.Rect(first), fitz.Rect(second)
    return (a & b).get_area() > 0.5 * min(a.get_area(), b.get_area())


def _ocr_lines(words: list[dict], pdf_lines: list[dict]) -> list[dict]:
    pdf_boxes = defaultdict(list)
    for row in pdf_lines:
        pdf_boxes[" ".join(row["text"].lower().split())].append(row["box"])
    lines = []
    for index, word in enumerate(words):
        text = word["text"].replace("\x00", "").strip()
        if text and not any(_overlaps(word["box"], box) for box in pdf_boxes[" ".join(text.lower().split())]):
            lines.append({"text": text, "box": word["box"], "source": "ocr", "confidence": word.get("score"),
                          "line_index": index})
    return lines


def _categories(title: str, lines: list[dict]) -> list[dict]:
    evidence = {}
    for index, text in [(None, title), *((i, row["text"]) for i, row in enumerate(lines))]:
        # Short headings can describe a section. Long body notes remain searchable without labelling the whole page.
        if not text or len(text) > 100 or REFERENCE.search(text):
            continue
        for kind, heading in HEADINGS:
            if kind not in evidence and heading.search(text):
                evidence[kind] = {"kind": kind, "text_index": index, "evidence": {"text": text}}
    return list(evidence.values())


def _entities_and_references(sheet_number: str, lines: list[dict], categories: list[dict]) -> tuple[list[dict], list[dict]]:
    entities, references = [], []
    definitions = {}
    if any(item["kind"] == "wall_schedule" for item in categories):
        # Reuse the app's printed schedule-row parser without running an AI provider.
        for definition in _legend_candidates(lines):
            match = definition["lines"][0]
            definitions[id(match)] = definition

    for index, row in enumerate(lines):
        text, box = row["text"], row["box"]
        base = {"text_index": index, "box": box, "confidence": row.get("confidence")}
        entities.extend({**base, "kind": kind, "value": match.group().strip()}
                        for kind, pattern in (("dimension", DIMENSION), ("material", MATERIAL),
                                              ("elevation", ELEVATION), ("fire_rating", FIRE_RATING))
                        for match in pattern.finditer(text))
        if CEILING_WORDS.search(text) or AFF_WORDS.search(text):
            # A note such as "... UNDER CEILING @ 8'-0" A.F.F. IN BATHROOM" wraps over lines: keep the line before it.
            line = f"{lines[index - 1]['text'].strip()} {text}" if index and AFF_WORDS.search(text) else text
            entities.extend({**base, "kind": "ceiling_height", "value": match.group().strip(), "metadata": {"line": line}}
                            for match in DIMENSION.finditer(text) if "'" in match.group())
        labeled = LABELED_HEIGHT.search(text)
        if labeled:
            # The value is on the same line, or on the line printed right under the label.
            near = text if any("'" in m.group() for m in DIMENSION.finditer(text)) else (
                lines[index + 1]["text"] if index + 1 < len(lines) else "")
            entities.extend({**base, "kind": "labeled_height", "value": match.group().strip(),
                             "metadata": {"line": f"{text} {near}".strip() if near != text else text,
                                          "label": height_label(labeled)}}
                            for match in DIMENSION.finditer(near) if "'" in match.group())
        if HEIGHT_WORDS.search(text):
            # A dimension printed on a line that talks about height is a height. The whole line travels with it.
            entities.extend({**base, "kind": "height", "value": match.group().strip(), "metadata": {"line": text}}
                            for match in DIMENSION.finditer(text))
        for label, scale in printed_scales(text):
            entities.append({**base, "kind": "scale", "value": label, "metadata": {"paper_inches_per_foot": scale}})
        definition = definitions.get(id(row))
        if definition:
            entities.append({**base, "kind": "wall_definition", "value": definition["tag"],
                             "metadata": {"definition_text": definition["text"],
                                          "source_boxes": [line["box"] for line in definition["lines"]]}})
        else:
            for match in LEGEND_TAG.finditer(text):
                tag = match.group()
                if WALL_CODE.match(tag) or WALL_PREFIX.search(text[:match.start()]):
                    entities.append({**base, "kind": "wall_tag", "value": tag})
                    references.append({**base, "kind": "wall_type_reference",
                                       "target_entity_kind": "wall_definition", "target_entity_value": tag,
                                       "evidence": {"text": text}})
        for match in REFERENCE.finditer(text):
            for number in _named_sheets(match, text):
                target = "".join(number.split()).upper()
                if tag_key(target) != tag_key(sheet_number):
                    mark = match.group("mark")  # "3/A-300": drawing 3 on sheet A-300
                    references.append({**base, "kind": "printed_sheet_reference", "target_sheet_number": target,
                                       "label": f"{mark.upper()}/{target}" if mark else None,
                                       "evidence": {"text": text}})
    return entities, references


def _named_sheets(match: re.Match, text: str) -> list[str]:
    """The sheet a reference names, and the others listed after it."""
    numbers, end = [match.group("sheet")], match.end()
    if not match.groupdict().get("mark"):
        while more := MORE_SHEETS.match(text, end):
            numbers.append(more.group("sheet"))
            end = more.end()
    return numbers


def _centre(box: list[float]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _callouts(lines: list[dict], sheet: Sheet) -> list[dict]:
    """Section and detail markers: a drawing number printed alone next to a bubble number ("1" over "A-301").

    Floor plans do not print heights. They cut sections, and each cut names the sheet that draws it, so the cut
    marker is the link from a plan to the page where its floor heights are written.
    """
    own, width, height = tag_key(sheet.number or ""), sheet.width or 0, sheet.height or 0
    found, seen = [], set()
    for index, row in enumerate(lines):
        text = " ".join(row["text"].split())
        if len(text) > 12 or not SHEET_ONLY.match(text) or tag_key("".join(text.split())) == own:
            continue
        x, y = _centre(row["box"])
        if width and height and x > width * TITLE_BLOCK_SHARE and y > height * TITLE_BLOCK_SHARE:
            continue
        reach = 3 * (row["box"][3] - row["box"][1]) + 60
        marks = sorted(((_centre(other["box"])[0] - x) ** 2 + (_centre(other["box"])[1] - y) ** 2, other["text"].strip())
                       for other in lines if other is not row and CALLOUT_MARK.match(other["text"].strip()))
        marker = next((value for distance, value in marks[:1] if distance <= reach ** 2), "")
        if not marker and SHORT_NUMBER.match(text):
            continue
        target = "".join(text.split()).upper()
        key = (target, round(x / 20), round(y / 20))
        if key not in seen:
            seen.add(key)
            found.append({"kind": "section_reference", "text_index": index, "box": row["box"],
                          "target_sheet_number": target, "label": f"{marker}/{target}" if marker else target,
                          "evidence": {"text": text, "marker": marker}})
    return found


# Levels a section prints with an elevation ("T.O. SLAB 71'-8\"", "B.O. STEEL 80'-7 1/2\""): where the floor is, where the
# structure above starts, where the ceiling is. The height of a room is the difference of two of them, so a drawing that
# never prints "floor to deck" still gives it, and it holds for a one-storey building as well as for a tall one.
_LEVEL_FLOOR = re.compile(r"^(?:T\.?\s?O\.?\s*(?:SLAB|FLOOR|FLR|CONC(?:RETE)?)|(?:FIN(?:ISH(?:ED)?)?\.?\s*)?(?:FLR|FLOOR)\.?|F\.?\s?F\.?|FFE)(?![A-Za-z])", re.I)
_LEVEL_DECK = re.compile(
    r"^(?:B\.?\s?O\.?\s*(?:STEEL|DECK|ROOF\s*DECK|SLAB|STRUCT(?:URE)?|JOIST|BEAM|FRAMING|ROOF)|"
    r"U/?S\.?\s*(?:OF\s*)?(?:STEEL|DECK|ROOF\s*DECK|SLAB|STRUCT(?:URE)?|ROOF)|"
    r"UNDERSIDE\s+OF\s+(?:STEEL|DECK|SLAB|STRUCTURE|ROOF))(?![A-Za-z])", re.I)
_LEVEL_CEILING = re.compile(r"^(?:B\.?\s?O\.?\s*(?:CEILING|CLG)|U/?S\.?\s*(?:OF\s*)?(?:CEILING|CLG)|(?:CLG|CEILING)\.?\s*(?:EL\.?|ELEV\.?))(?![A-Za-z])", re.I)
_ELEVATION_FT_IN = re.compile(r"(?<![\w.])(\d{1,4})\s*['′]\s*-?\s*(\d{1,2})(?:\s+(\d{1,2})/(\d{1,2}))?\s*[\"″]?")
_ELEVATION_DECIMAL = re.compile(r"(?<![\w.])(\d{1,4}\.\d{1,3})\s*['′]")
LEVEL_MIN_FT, LEVEL_MAX_FT = 6, 45  # a room is at least this tall and at most this tall: the rest is not a room height


def _elevation_inches(text: str) -> Fraction | None:
    """The elevation printed in a text, in inches: 71'-8\" -> 860, 80'-7 1/2\" -> 967.5, 36.04' -> 432.48."""
    found = _ELEVATION_FT_IN.search(text)
    if found:
        feet, inches, numerator, denominator = found.groups()
        extra = Fraction(int(numerator), int(denominator)) if numerator and int(denominator) else Fraction(0)
        if int(inches) < 12:
            return Fraction(int(feet) * 12 + int(inches)) + extra
    found = _ELEVATION_DECIMAL.search(text)
    return Fraction(found.group(1)) * 12 if found else None


def _format_inches(total: Fraction) -> str:
    """Feet and inches to the nearest sixteenth: 107.5 inches -> 8'-11 1/2\"."""
    sixteenths = round(total * 16)
    feet, rest = divmod(sixteenths, 16 * 12)
    inches, part = divmod(rest, 16)
    fraction = ""
    if part:
        numerator, denominator = part, 16
        while numerator % 2 == 0:
            numerator, denominator = numerator // 2, denominator // 2
        fraction = f" {numerator}/{denominator}"
    return f"{feet}'-{inches}{fraction}\""


def _level_marks(lines: list[dict]) -> list[tuple[str, int, dict, Fraction, str]]:
    """(kind, line index, line, elevation in inches, the mark as printed) for every floor, deck and ceiling level mark.
    The elevation is on the label's own line or on the line printed under it."""
    marks = []
    for index, row in enumerate(lines):
        text = " ".join(row["text"].split())
        if len(text) > 40 or "=" in text or re.search(r"PLAN|SCALE", text, re.I):
            continue  # a drawing title and its scale (FLOOR PLAN 1/2" = 1'-0") is not a level mark
        kind = ("floor" if _LEVEL_FLOOR.match(text) else "deck" if _LEVEL_DECK.match(text)
                else "ceiling" if _LEVEL_CEILING.match(text) else None)
        if not kind:
            continue
        near = [text]
        height = max(row["box"][3] - row["box"][1], 1)
        near += [" ".join(other["text"].split()) for other in lines
                 if other is not row and -0.5 * height <= other["box"][1] - row["box"][3] <= 1.5 * height
                 and abs(_centre(other["box"])[0] - _centre(row["box"])[0]) <= 8 * height
                 and len(other["text"].strip()) <= 14]
        for candidate in near:
            elevation = _elevation_inches(candidate if candidate is not text else text)
            if elevation is not None and elevation > 0:
                printed = text if candidate is text else f"{text} {candidate}"
                marks.append((kind, index, row, elevation, printed))
                break
    return marks


def _level_heights(lines: list[dict]) -> list[dict]:
    """Floor to deck and floor to ceiling, worked out from the elevations a section prints (no model, no guessing).

    Each deck or ceiling mark is paired with the nearest floor mark below it. The result is marked as worked out so the
    estimator checks it on the drawing: the drawing itself does not print it."""
    marks = _level_marks(lines)
    floors = [mark for mark in marks if mark[0] == "floor"]
    found, seen = [], set()
    for kind, index, row, elevation, printed in marks:
        if kind == "floor":
            continue
        below = [floor for floor in floors if 0 < elevation - floor[3] and LEVEL_MIN_FT * 12 <= elevation - floor[3] <= LEVEL_MAX_FT * 12]
        if not below:
            continue
        floor = max(below, key=lambda mark: mark[3])  # the nearest floor under it
        value = _format_inches(elevation - floor[3])
        key = (kind, value, floor[4], printed)
        if key in seen:
            continue
        seen.add(key)
        name = "floor to deck" if kind == "deck" else "floor to ceiling"
        found.append({"kind": "computed_height", "value": value, "text_index": index, "box": row["box"],
                      "metadata": {"label": name, "from_level": floor[4], "to_level": printed,
                                   "line": f"{printed} minus {floor[4]} = {value}", "computed": True}})
    return found



def _floor_heights(lines: list[dict]) -> list[dict]:
    """Level marks (1ST FL., 2ND FL., ROOF) on a section sheet and the height printed between each pair.

    The floor-to-floor dimensions form one vertical string beside the level marks. The string whose dimensions sit
    between the most pairs of marks is used, and a pair with no single dimension between it is left out.
    """
    levels = [(index, " ".join(row["text"].split()), row["box"]) for index, row in enumerate(lines)
              if len(row["text"].strip()) <= 22 and FLOOR_LABEL.match(" ".join(row["text"].split()).rstrip("."))]
    dims = [(index, row["text"].strip(), row["box"]) for index, row in enumerate(lines)
            if DIMENSION.fullmatch(row["text"].strip()) and (row["box"][3] - row["box"][1]) > (row["box"][2] - row["box"][0])]
    columns: dict[int, list] = {}
    for item in levels:
        columns.setdefault(round(_centre(item[2])[0] / 120), []).append(item)
    entities = []
    for members in columns.values():
        if len(members) < MIN_LEVELS:
            continue
        marks = sorted(members, key=lambda item: -_centre(item[2])[1])  # bottom of the building first
        right = max(item[2][2] for item in marks)
        strings: dict[int, list] = {}
        for dim in dims:
            x = _centre(dim[2])[0]
            if right - 60 <= x <= right + LEVEL_REACH_PX:
                strings.setdefault(round(x / 30), []).append(dim)
        best_pairs, best_key = [], None
        for key, column in sorted(strings.items()):
            pairs = []
            for low, high in zip(marks, marks[1:]):
                # A string longer than one storey (74'-10 3/4" on an elevation) spans many floors and is no floor height.
                between = [dim for dim in column if _centre(high[2])[1] < _centre(dim[2])[1] < _centre(low[2])[1]
                           and (FEET.match(dim[1]) is None or int(FEET.match(dim[1]).group(1)) <= MAX_FLOOR_FT)]
                if len(between) == 1:
                    pairs.append((low, high, between[0]))
            if len(pairs) > len(best_pairs):
                best_pairs, best_key = pairs, key
        # Other tall dimensions drawn inside the same floor are the second kind of height: floor to ceiling,
        # clear height, slab depth. The drawing does not say which, so each is kept as a candidate to verify.
        main_value = {(low[0], high[0]): dim[1] for low, high, dim in best_pairs}
        for low, high in zip(marks, marks[1:]):
            seen = {main_value.get((low[0], high[0]))}
            for key, column in strings.items():
                for dim in column:
                    if key == best_key or dim[1] in seen:
                        continue
                    feet = FEET.match(dim[1])
                    if (feet and CEILING_MIN_FT <= int(feet.group(1)) <= CEILING_MAX_FT
                            and _centre(high[2])[1] < _centre(dim[2])[1] < _centre(low[2])[1]):
                        seen.add(dim[1])
                        entities.append({"kind": "floor_dimension", "value": dim[1], "text_index": dim[0], "box": dim[2],
                                         "metadata": {"from_level": low[1], "to_level": high[1],
                                                      "meaning": "another vertical dimension between these level marks; "
                                                                 "may be the ceiling height, not confirmed"}})
        # Clear heights drawn inside the building: up to the underside of the deck or slab, or up to a ceiling. The room
        # name printed beside each one says where it is measured.
        words = [(index, " ".join(row["text"].split()), row["box"]) for index, row in enumerate(lines)
                 if 2 < len(row["text"].strip()) <= 30 and re.fullmatch(r"[A-Za-z][A-Za-z &/.\-]*", row["text"].strip())
                 and not FLOOR_LABEL.match(row["text"].strip().rstrip("."))]
        for low, high in zip(marks, marks[1:]):
            seen_clear = set()
            for dim in dims:
                x, y = _centre(dim[2])
                feet = FEET.match(dim[1])
                if not (feet and CEILING_MIN_FT <= int(feet.group(1)) <= MAX_FLOOR_FT
                        and right + LEVEL_REACH_PX < x <= right + SECTION_WIDTH_PX
                        and _centre(high[2])[1] < y < _centre(low[2])[1]):
                    continue
                near = sorted(((_centre(w[2])[0] - x) ** 2 + (_centre(w[2])[1] - y) ** 2, w[1]) for w in words)
                room = next((name for distance, name in near[:1] if distance <= 450 ** 2), "")
                if (dim[1], room) in seen_clear:
                    continue
                seen_clear.add((dim[1], room))
                entities.append({"kind": "clear_height", "value": dim[1], "text_index": dim[0], "box": dim[2],
                                 "metadata": {"from_level": low[1], "to_level": high[1], "room": room,
                                              "meaning": "vertical dimension inside the building section between these "
                                                         "level marks: clear height up to the underside of the deck or slab, "
                                                         "or up to a ceiling"}})
        entities.extend({"kind": "floor_level", "value": item[1], "text_index": item[0], "box": item[2]} for item in marks)
        entities.extend({"kind": "floor_height", "value": dim[1], "text_index": dim[0], "box": dim[2],
                         "metadata": {"from_level": low[1], "to_level": high[1],
                                      "meaning": "height between these two level marks on the section"}}
                        for low, high, dim in best_pairs)
    return entities


NO_TABLES_NOTE = "no tables"


def _tables(page: fitz.Page, transform: fitz.Matrix) -> list[dict]:
    """Ruled tables (schedules, legends) as rows: [{"rows": [{text, box, cells}], "box", "header"}]. The search is slow on
    CAD pages, so callers run it within a time budget (page_tables). A failure of the search itself is raised to that
    caller, which records it as a note on the page."""
    with fast_tables():
        return _found_tables(page, transform)


def _found_tables(page: fitz.Page, transform: fitz.Matrix) -> list[dict]:
    found = page.find_tables().tables[:MAX_TABLES]
    tables = []
    for table in found:
        try:
            grid = table.extract()
            boxes = [row.bbox for row in table.rows]
        except Exception:  # noqa: BLE001
            continue
        rows = []
        for cells, rect in zip(grid, boxes):
            cleaned = [" ".join(str(cell or "").replace("\x00", "").split()) for cell in cells]
            if any(cleaned):
                rows.append({"text": " | ".join(cleaned), "box": _box(fitz.Rect(rect), transform), "cells": cleaned})
        if len(rows) >= 2 and max(len(row["cells"]) for row in rows) >= 2:
            tables.append({"rows": rows[:MAX_TABLE_ROWS], "box": _box(fitz.Rect(table.bbox), transform),
                           "header": rows[0]["cells"]})
    return tables


def _images(read: PageRead, transform: fitz.Matrix, page_number: int) -> list[dict]:
    """Pictures big enough to hold drawing content: where they sit, so OCR text can be tied to them."""
    area, found = read.rect.get_area(), []
    for info in _image_boxes(read):
        rect = fitz.Rect(info["bbox"])
        if rect.get_area() >= area * MIN_IMAGE_SHARE and len(found) < MAX_IMAGES:
            found.append({"name": f"p{page_number}-image-{len(found) + 1}", "box": _box(rect, transform),
                          "pixels": [info.get("width"), info.get("height")]})
    return found


def _inside(box: list[float], outer: list[float]) -> bool:
    centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    return outer[0] <= centre[0] <= outer[2] and outer[1] <= centre[1] <= outer[3]


def page_context_metadata(sheet: Sheet) -> dict:
    """Page identity and output locations are available even if context extraction fails."""
    return {"page_id": sheet.id, "page_number": sheet.page_index + 1, "sheet_number": sheet.number,
            "title": sheet.title, "width": sheet.width, "height": sheet.height, "dpi": sheet.dpi,
            "image_path": sheet.image_path, "thumbnail_path": sheet.thumb_path,
            "scale": {"label": sheet.scale_text, "pixels_per_foot": sheet.pixels_per_foot,
                      "source": sheet.scale_source, "verified": sheet.scale_verified,
                      "evidence": sheet.scale_verification}}


def page_tables(page: fitz.Page, transform: fitz.Matrix, budget_s: float) -> tuple[list | None, str]:
    """The page's ruled tables and the note that goes with them. Every page is searched. The result is:
    (tables, "") when tables were found, ([], "no tables") when the search found none, and (None, note) when the search
    stopped at its time limit or failed. It runs to the end (or its limit) before it returns, inside the page's document,
    and it never raises."""
    tables, note = budgeted(lambda: _tables(page, transform), budget_s)
    if note:
        return None, note
    return tables, "" if tables else NO_TABLES_NOTE


def _page_tables(read: PageRead, transform: fitz.Matrix) -> tuple[list | None, str]:
    """The page's tables when no render process found them: searched here within the time budget, on the page this
    process holds. A page read from a render process reports its own tables (or why it has none)."""
    if read.source is None:
        return None, "tables skipped: not read"
    return page_tables(read.source, transform, settings.table_time_budget_s)


def extract_page_context(page: "fitz.Page | PageRead", sheet: Sheet, *, ocr_words: list[dict] | None = None,
                         allow_ocr: bool = False, tables: list | None = None) -> dict:
    """Return one page's context. All location coordinates are rendered-image pixels. `page` is the page's PageRead (one
    read of the page, see pdf_processing.PageRead) or a fitz page, which is read here once. `tables` are the page's
    tables when the caller has them already (computed with the same transform). OCR runs inline only with allow_ocr=True
    (no caller does that any more: indexing queues OCR on the OCR queue); otherwise a cached read is used and a page
    without one is saved as needs_ocr."""
    read = as_read(page)
    zoom = fitz.Matrix(sheet.dpi / 72, sheet.dpi / 72)
    transform = read.rotation_matrix * zoom
    if tables is not None:
        read.tables, read.table_note = tables, ("" if tables else NO_TABLES_NOTE)
    pdf_lines = _join_stacked_fractions(read, _pdf_lines(read, transform), transform)
    status, error = PAGE_OK, None
    if _needs_ocr(read, pdf_lines, sheet):
        try:
            if ocr_words is None and allow_ocr and ocr_enabled():
                ocr_words = sheet_ocr(sheet.image_path, retry_empty=True)
            elif ocr_words is None:
                ocr_words = sheet_ocr(sheet.image_path, run=False)
        except Exception:
            log.exception("Context OCR failed for sheet %s", sheet.id)
            error = "OCR failed. Retry context indexing to extract image text."
        if not ocr_words:
            status, error = PAGE_NEEDS_OCR, error or "No readable OCR text was available for this page."

    ocr_lines = _ocr_lines(ocr_words or [], pdf_lines)
    texts = [*pdf_lines, *ocr_lines]
    categories = _categories(sheet.title, texts)
    entities, references = _entities_and_references(sheet.number, texts, categories)
    references.extend(_callouts(texts, sheet))
    entities.extend(_floor_heights(texts))
    entities.extend(_level_heights(texts))
    for index, row in enumerate(texts):
        for match in SEE_SHEET.finditer(row["text"]):
            for number in _named_sheets(match, row["text"]):
                target = "".join(number.split()).upper()
                if tag_key(target) != tag_key(sheet.number or ""):
                    references.append({"kind": "printed_sheet_reference", "text_index": index, "box": row["box"],
                                       "target_sheet_number": target, "evidence": {"text": row["text"]}})
    images = _images(read, transform, sheet.page_index + 1)
    for image in images:
        entities.append({"kind": "image", "value": image["name"], "box": image["box"],
                         "metadata": {"pixels": image["pixels"]}})
    for index, row in enumerate(texts):
        owner = next((image for image in images if row["source"] == "ocr" and _inside(row["box"], image["box"])), None)
        if owner is not None:  # OCR text read out of a picture stays linked to that picture
            references.append({"kind": "text_in_image", "text_index": index, "box": row["box"],
                               "target_entity_kind": "image", "target_entity_value": owner["name"],
                               "evidence": {"text": row["text"]}})
    # Every page's ruled tables are kept: found by the render process within the time budget, or here when it did not.
    if read.tables is None and not read.table_note:
        read.tables, read.table_note = _page_tables(read, transform)
    tables_found = read.tables or []
    for number, table in enumerate(tables_found, 1):
        first = len(texts)
        texts.extend({"text": row["text"], "box": row["box"], "source": "pdf", "kind": "table_row",
                      "block_index": number, "line_index": index} for index, row in enumerate(table["rows"]))
        entities.append({"kind": "table", "value": f"table {number}", "box": table["box"], "text_index": first,
                         "metadata": {"rows": len(table["rows"]), "columns": len(table["header"]),
                                      "header": table["header"], "cells": [row["cells"] for row in table["rows"]]}})
    for link in read.links:
        if "from" not in link:
            continue
        # Extracted native link rectangles are already in rotated page coordinates.
        box = _box(fitz.Rect(link["from"]), zoom)
        destination = link.get("page")
        if link.get("kind") == fitz.LINK_GOTO and isinstance(destination, int) and destination >= 0:
            references.append({"kind": "pdf_page_link", "target_page_index": destination, "box": box,
                               "evidence": {"pdf_xref": link.get("xref")}})
        elif link.get("kind") == fitz.LINK_URI and link.get("uri"):
            entities.append({"kind": "pdf_external_link", "value": link["uri"].replace("\x00", ""), "box": box,
                             "metadata": {"pdf_xref": link.get("xref")}})
    for annotation in read.annots:
        content = (annotation["content"] or "").replace("\x00", "").strip()
        if content:
            entities.append({"kind": "pdf_annotation", "value": content, "box": _box(fitz.Rect(annotation["rect"]), transform),
                             "metadata": {"pdf_xref": annotation["xref"], "type": annotation["type"]}})
    if not texts and status == PAGE_OK:
        # A page with no text at all is saved as such (text_source is None), never dropped.
        status, error = PAGE_NO_TEXT, "No text on this page: no text layer and no OCR text."

    source = "pdf_and_ocr" if pdf_lines and ocr_lines else "pdf" if pdf_lines else "ocr" if ocr_lines else None
    table_note = read.table_note
    return {**page_context_metadata(sheet), "text_source": source, "texts": texts, "categories": categories,
            "entities": entities, "references": references, "status": status, "error": error,
            "metadata": {"pdf_page_label": read.label, "pdf_rotation": read.rotation,
                         "coordinate_space": "rendered_image_pixels", "extractor_version": EXTRACTOR_VERSION,
                         "ocr_ran": bool(ocr_words), "text_lines": len(pdf_lines), "ocr_lines": len(ocr_lines),
                         "tables": {"count": len(tables_found), "note": table_note,
                                    "budget_s": settings.table_time_budget_s},
                         "fonts_decoded": sorted(read.shifted_fonts)}}
