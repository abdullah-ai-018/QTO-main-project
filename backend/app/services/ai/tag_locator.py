"""Locate every printed wall-type tag callout on a floor plan.

The marks the estimator sees must sit ON the printed tag, so a located tag is the rectangle of the callout
itself, never a guessed wall run. Every catalog tag Jev extracted from the information pages is searched for:

1. ``text``: PDF text layer lines (exact positions).
2. ``ocr``: cached OCR lines, when the page has no text layer.
3. ``jev``: when neither finds a single callout (outlined text, scans without OCR), Jev boxes the tag symbols.

Jev then answers one yes/no question per located callout. For a lettered tag the probability only sets ``confidence``
and ``requires_review``: a located tag is never dropped because of it. A bare number is dropped only when Jev finds
it below NUMBER_FLOOR (a room number or grid bubble is far more likely than a wall tag printed alone). Callouts left
out by a score are listed in ``coverage["below_floor"]``, so a rescan does not retire a mark over score noise.

A mark Jev alone reads from the picture has no printed text behind it, so on a page with readable text it is held to
more: Jev must be sure, the spot must not print something else, and beside tags the text does read, a tag that looks
like a symbol's lettering ("1C" and "IC") is not taken.
"""

import re
from math import ceil
from statistics import median

from PIL import Image

from app.services.ai import drawing_area, llm, vision_providers as vp, wall_pipeline_providers as wp

Box = list[float]

MAX_CALLOUT_CHARS = 40  # Longer lines are notes or schedules, not a callout.
MAX_CALLOUT_WORDS = 4
NOTE_LINE_CHARS = 28  # A "long" text line, as found in note blocks and legends.
NOTE_NEIGHBORS = 3  # This many long lines around a candidate make it part of a notes or legend block.
REGION_PADDING = 6.0
MAX_VERIFY = 160  # Jev verification calls are bounded; the rest stay located and are flagged for review.
MAX_JEV_TAGS = 24
MAX_NUMERIC_VERIFY = 160  # Numbered-tag candidates checked by Jev; an unchecked bare number is not marked.
NUMBER_FLOOR = 0.25  # A bare number Jev scores below this is a room number or grid bubble; above it, it is kept for review.
GRID_LETTER_RATIO = 1.3  # a lone letter taller than this many times the page's text height is a grid bubble
TEXT_CONFIDENCE = 0.9
OCR_CONFIDENCE = 0.75
_SEPARATOR = r"[\s\-‑–—]*"
# What may surround a numbered tag printed as a callout: "(3)", "#3", "TYPE 3", "WT 3".
_NUMERIC_WRAP = re.compile(
    r"^(?:\(|\[|#|type\s+|wall\s+type\s+|wt\.?\s*|ptn\.?\s*)?\s*(\d{1,3}[a-z]?|[a-z])\s*(?:\)|\])?(?:\s*(?:typ\.?|typical))?$", re.I)
# The heading of a list of keyed notes: "KEYNOTES", "KEY NOTES", "PLAN KEYNOTE LEGEND", "SHEET NOTES", "CODED NOTES".
KEYNOTE_HEADING = re.compile(r"\b(?:KEY[\s-]?NOTES?|KEYED\s+(?:PLAN\s+)?NOTES?|CODED\s+NOTES?|(?:PLAN|SHEET)\s+NOTES)\b", re.I)
KEYNOTE_ENTRY = re.compile(r"^\(?(\d{1,3})\)?(?:[.:)\-]?\s+(\S.*))?[.:)]?$")  # "3", "3.", "3  PROVIDE BLOCKING"
KEYNOTE_GAP = 8.0  # the list ends at a blank run of more than this many heading heights
# Words that make a tag a mention, not a callout: "SEE A1", "REFER TO 2A", "PER WT-3", "DETAIL 3".
_MENTION_BEFORE = re.compile(r"\b(?:see|refer(?:\s+to)?|ref\.?|per|detail|det\.?|section|sheet|note|notes|no\.?|at|to|and|of)\s*$", re.I)


def _numeric(tag: str) -> bool:
    """A bare tag: only digits ("1", "10") or a single letter ("A"). On a plan the same text is also a room number,
    grid bubble or detail mark, so such a tag is searched only where it is printed alone and Jev must find it possible."""
    key = wp.tag_key(tag)
    return key.isdigit() or (len(key) == 1 and key.isalpha())


def _floor(tag: str) -> float:
    """The lowest Jev score at which a bare tag is still marked. A single letter is also a grid bubble: it needs more."""
    key = wp.tag_key(tag)
    return wp.POSSIBLE if len(key) == 1 and key.isalpha() else NUMBER_FLOOR


def _numeric_callout(text: str, tag: str) -> bool:
    """A numbered tag counts as a callout only when its line is the number alone (or "(3)", "TYPE 3")."""
    found = _NUMERIC_WRAP.match(text.strip())
    return bool(found) and wp.tag_key(found.group(1)) == wp.tag_key(tag)


def _detail_bubble(box: Box, lines: list[dict]) -> bool:
    """A number printed over (or under) a sheet number is a detail or section reference ("3" over "A-302")."""
    height = max(box[3] - box[1], 1)
    center = (box[0] + box[2]) / 2
    return any(wp.SHEET_NUMBER.match(other["text"].strip()) and _valid_box(other.get("box"))
               and abs((other["box"][0] + other["box"][2]) / 2 - center) <= 2.5 * height
               and (-0.3 * height <= other["box"][1] - box[3] <= 1.6 * height or -0.3 * height <= box[1] - other["box"][3] <= 1.6 * height)
               for other in lines)


LONE_MARK = re.compile(r"^(?:[A-Z]|\d{1,2})$")  # a view letter or number of a marker
MARKER_REACH = 2.5  # the letters and numbers of one marker sit within this many text heights of its sheet number


def _gap(a: Box, b: Box) -> float:
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3], 0)


def _elevation_marker(box: Box, lines: list[dict], letter: bool = False) -> bool:
    """A letter or number beside a sheet number that has other lone letters and numbers around it too is a view of an
    elevation or section marker ("A", "B", "C", "D" around "A-8.0"), whichever side of the sheet number it is on.

    The views of one marker are named in one series. So a lettered callout is a view letter only when another lone
    letter is there too: a wall tag drawn beside a detail bubble ("4" over "A-8.0") with keynote numbers near it is
    still a wall tag."""
    for ref in lines:
        text = (ref.get("text") or "").strip()
        if not (_valid_box(ref.get("box")) and (wp.SHEET_NUMBER.match(text) or wp.SHEET_REFERENCE.match(text))):
            continue
        height = max(ref["box"][3] - ref["box"][1], 1)
        reach = MARKER_REACH * height
        if _gap(box, ref["box"]) > reach:
            continue
        others = [(line.get("text") or "").strip() for line in lines
                  if _valid_box(line.get("box")) and LONE_MARK.match((line.get("text") or "").strip())
                  and _gap(line["box"], ref["box"]) <= reach and _iou(line["box"], box) < .5]
        if len(others) >= 2 and (not letter or any(other.isalpha() for other in others)):
            return True
    return False


def _keynotes(lines: list[dict]) -> dict[str, str]:
    """The numbers of the keynote lists printed on this sheet, with what each note says.

    A plan that prints a "KEYNOTES" list marks its notes with the bare number (in a circle or hexagon, which the text
    layer cannot show). The list is the numbered lines under such a heading, at its left edge, up to the first wide gap.
    A "GENERAL NOTES" list is not one: it numbers sentences that the plan does not point to."""
    usable = [line for line in lines if _valid_box(line.get("box")) and (line.get("text") or "").strip()]
    notes: dict[str, str] = {}
    for head in usable:
        label = head["text"].strip()
        if len(label) > 50 or not KEYNOTE_HEADING.search(label):
            continue
        x0, y0, x1, y1 = head["box"]
        height = max(y1 - y0, 1)
        left = x0 - max(4 * height, x1 - x0)  # a centred title can start well right of its numbers
        column = sorted((line for line in usable if line is not head and left <= line["box"][0] <= x0 + 12 * height
                         and line["box"][1] >= y1 - 0.5 * height), key=lambda line: line["box"][1])
        bottom = y1
        for line in column:
            if line["box"][1] - bottom > KEYNOTE_GAP * height:
                break
            bottom = max(bottom, line["box"][3])
            found = KEYNOTE_ENTRY.match(line["text"].strip())
            if not found:
                continue
            box = line["box"]
            beside = [other["text"].strip() for other in usable if other is not line
                      and 0 <= other["box"][0] - box[2] <= 12 * height
                      and abs(wp._center(other["box"])[1] - wp._center(box)[1]) <= 0.8 * height]
            text = " ".join([found.group(2) or "", *beside]).strip()
            if text:  # a number with nothing said about it is not a note
                notes[found.group(1)] = text
    return notes


def _tag_pattern(tag: str) -> re.Pattern | None:
    """Match the tag however the drawing prints its separators (WT-8, WT – 8, LTB. 1)."""
    key = wp.tag_key(tag)
    if not key:
        return None
    body = _SEPARATOR.join(re.escape(char) for char in key)
    # Not "A1/A-501" (a detail number over its sheet) and not "A1-1" or "A1.5" (another code).
    return re.compile(rf"(?<![\w.\-]){body}(?![\w])(?![\-.]\d)(?!\s*/)", re.I)


def _valid_box(box) -> bool:
    return (isinstance(box, (list, tuple)) and len(box) == 4 and all(isinstance(n, (int, float)) for n in box)
            and box[0] < box[2] and box[1] < box[3])


def _inside(point: tuple[float, float], box: Box, padding: float = 0) -> bool:
    return box[0] - padding <= point[0] <= box[2] + padding and box[1] - padding <= point[1] <= box[3] + padding


def _match_box(box: Box, text: str, start: int, end: int) -> Box:
    """Place the matched characters inside the line box by their share of the text."""
    if start == 0 and end >= len(text.rstrip()):
        return [round(n, 2) for n in box]
    width, height = box[2] - box[0], box[3] - box[1]
    first, last = start / len(text), end / len(text)
    if width >= height:
        return [round(box[0] + width * first, 2), box[1], round(box[0] + width * last, 2), box[3]]
    return [box[0], round(box[1] + height * first, 2), box[2], round(box[1] + height * last, 2)]


def _iou(a: Box, b: Box) -> float:
    inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union else 0.0


def _from_lines(lines: list[dict], tags: list[str], size: tuple[int, int], regions: list[Box],
                source: str, coverage: dict, panels: list[Box] | None = None) -> list[dict]:
    """``panels`` are the sheet's title block strips (drawing_area.title_panels); with none found, only a narrow strip
    at the right edge is left out."""
    panels = panels or [[drawing_area.EDGE_STRIP * size[0], 0, size[0], size[1]]]
    blocks = drawing_area.list_blocks(lines)
    patterns = [(tag, pattern) for tag in tags if (pattern := _tag_pattern(tag))]
    long_lines = [wp._center(line["box"]) for line in lines
                  if _valid_box(line.get("box")) and len((line.get("text") or "").strip()) > NOTE_LINE_CHARS]
    excluded = coverage["excluded"]
    heights = [line["box"][3] - line["box"][1] for line in lines if _valid_box(line.get("box"))]
    normal = median(heights) if heights else 0  # the height of ordinary text on this page
    main = []
    keynotes = _keynotes(lines) if any(wp.tag_key(tag).isdigit() for tag in tags) else {}
    for line in lines:
        text, box = line.get("text") or "", line.get("box")
        if not text.strip() or not _valid_box(box):
            continue
        for tag, pattern in patterns:
            numeric = _numeric(tag)
            if numeric and not _numeric_callout(text, tag):
                continue  # "101", "10'-0\"", "SEE 3/A-501": not a numbered wall tag
            if numeric and (_detail_bubble(box, lines) or _elevation_marker(box, lines, wp.tag_key(tag).isalpha())):
                excluded["detail_references"] = excluded.get("detail_references", 0) + 1
                continue  # "1" over "A-302": a section or detail reference, not a wall tag
            note = keynotes.get(wp.tag_key(tag)) if numeric else None
            if note is not None and not wp.WALL_ROW_WORDS.search(note):
                excluded["keynotes"] = excluded.get("keynotes", 0) + 1
                continue  # this sheet's keynote list says what "3" in a circle means: a note, not wall type 3
            if len(wp.tag_key(tag)) == 1 and normal and box[3] - box[1] > GRID_LETTER_RATIO * normal:
                excluded["grid_bubbles"] = excluded.get("grid_bubbles", 0) + 1
                continue  # a lone letter in larger type than the text around it is a grid bubble, not a wall tag
            for match in pattern.finditer(text):
                if _MENTION_BEFORE.search(text[:match.start()]):
                    excluded["note_text"] += 1
                    continue  # "SEE A1": a note that names the tag, not the tag printed on a wall
                stripped = text.strip()
                if len(stripped) > MAX_CALLOUT_CHARS or (
                        len(stripped.split()) > MAX_CALLOUT_WORDS and len(match.group()) < .4 * len(stripped)):
                    excluded["note_text"] += 1
                    continue
                spot = _match_box(box, text, match.start(), match.end())
                center = wp._center(spot)
                if any(_inside(center, region, REGION_PADDING) for region in regions):
                    excluded["definition_rows"] += 1
                    continue
                reach = max(spot[3] - spot[1], 1)
                around = sum(abs(x - center[0]) <= 60 * reach and abs(y - center[1]) <= 8 * reach
                             for x, y in long_lines if (x, y) != wp._center(box))
                if around >= NOTE_NEIGHBORS:
                    excluded["notes_or_legend_block"] += 1
                    continue
                if drawing_area.in_panel(spot, panels):
                    excluded["side_panel"] = excluded.get("side_panel", 0) + 1
                    continue  # the title block with its notes and legends, not a wall on the plan
                if drawing_area.list_row(spot, blocks, lines):
                    excluded["list_rows"] = excluded.get("list_rows", 0) + 1
                    continue  # a row of a notes, keynote or legend list: the tag with words beside it
                item = {
                    "tag": tag, "detection_box": spot, "_verified": False, "_numeric": numeric,
                    "confidence": TEXT_CONFIDENCE if source == "text" else OCR_CONFIDENCE,
                    "requires_review": False,
                    "evidence": {"kind": "tag_callout", "source": source, "text": text, "line_box": box,
                                 "candidate_tag": tag,
                                 "mapping_reason": "The printed tag was found at this position on the floor plan."},
                }
                if note is not None:  # the note of that number talks about a wall: it may be the tag, an estimator looks
                    item["requires_review"] = item["_force_review"] = True
                    item["evidence"]["note"] = f"The sheet's keynote list also has a note {tag}: {note[:120]}"
                main.append(item)
    return main


def _dedupe(found: list[dict]) -> list[dict]:
    result = []
    for item in sorted(found, key=lambda row: (wp.tag_key(row["tag"]), row["detection_box"][1], row["detection_box"][0])):
        if not any(wp.tag_key(item["tag"]) == wp.tag_key(prev["tag"])
                   and _iou(item["detection_box"], prev["detection_box"]) > .5 for prev in result):
            result.append(item)
    return result


def _from_jev(image: Image.Image, tags: list[str], usage: dict, coverage: dict) -> list[dict]:
    """Tag symbols only, never wall runs: one presence question per tag and tile, then one box per present tag."""
    width, height = image.size
    tile = max(900, ceil(max(width, height) / 4))
    tags = tags[:MAX_JEV_TAGS]
    found = []
    for top in range(0, height, tile):
        for left in range(0, width, tile):
            cell = [left, top, min(left + tile, width), min(top + tile, height)]
            crop = wp._region([cell[0] - 80, cell[1] - 80, cell[2] + 80, cell[3] + 80], image.size)
            png, asset, content = wp._png(image.crop(crop), 1280, jev=True)
            coverage["regions_checked"] += 1
            present = {}
            for start in range(0, len(tags), vp.JEV_BATCH):
                chunk = tags[start:start + vp.JEV_BATCH]
                questions = {f"p{start + i}": wp._noul(
                    f"Is the small printed wall-type tag callout labelled {tag!r} visible in this floor plan? "
                    "Wall lines, room numbers, grid bubbles, dimensions and notes are not tag callouts.")
                    for i, tag in enumerate(chunk)}
                answers = wp._call(usage, vp.ask_jev, "Look only for printed wall-type tag callouts.", questions, png)
                for i in range(len(chunk)):
                    probability = wp._prob(answers[f"p{start + i}"].get("noul"), "Jev", usage)
                    if probability >= wp.POSSIBLE:
                        present[start + i] = probability
            order = sorted(present)
            for start in range(0, len(order), vp.JEV_BATCH):
                chunk = order[start:start + vp.JEV_BATCH]
                questions = {f"b{index}": wp._box(
                    f"Box tightly around only the small printed tag callout labelled {tags[index]!r}. "
                    "Exclude the wall lines, leader line and surrounding text.") for index in chunk}
                answers = wp._call(usage, vp.ask_jev, "Locate only printed wall-type tag callouts.", questions, png)
                for index in chunk:
                    answer = answers[f"b{index}"]
                    box = wp._read_box(answer, crop, asset, content, usage)
                    box_confidence = wp._prob(answer.get("confidence"), "Jev", usage)
                    if not _inside(wp._center(box), cell):
                        continue  # The neighbouring tile owns this callout.
                    confidence = min(present[index], box_confidence)
                    found.append({
                        "tag": tags[index], "detection_box": box, "_verified": True, "confidence": confidence,
                        "requires_review": confidence < wp.CONFIRMED,
                        "evidence": {"kind": "tag_callout", "source": "jev", "candidate_tag": tags[index],
                                     "presence_probability": present[index], "box_confidence": box_confidence,
                                     "search_region": crop,
                                     "mapping_reason": "Jev located the printed tag symbol on the floor plan."},
                    })
    return found


SYMBOL_LOOKALIKE = re.compile(r"^[10][a-z]$")  # "1C", "1D", "0D" are drawn like the lettering "IC", "ID", "OD"
PRINTED_SHARE = .3  # printed text fills at least this much of a box when the box is on that text


def _prints_other(box: Box, tag: str, lines: list[dict]) -> bool:
    """Does the page text print something else exactly where the picture was read as `tag`?"""
    area = max((box[2] - box[0]) * (box[3] - box[1]), 1)
    pattern = _tag_pattern(tag)
    for line in lines:
        text, other = (line.get("text") or "").strip(), line.get("box")
        if not text or not _valid_box(other) or not _inside(wp._center(other), box):
            continue
        if (other[2] - other[0]) * (other[3] - other[1]) >= PRINTED_SHARE * area and not (pattern and pattern.search(text)):
            return True
    return False


def _picture_marks(items: list[dict], lines: list[dict], source: str | None, text_reads: bool,
                   coverage: dict, panels: list[Box]) -> list[dict]:
    """The picture-only marks worth showing. A page without text (a scan) keeps them all, flagged by their scores.
    A mark inside a title block strip that was actually found on the sheet is never shown."""
    inside = [item for item in items if drawing_area.in_panel(item["detection_box"], panels)]
    if inside:
        coverage["excluded"]["side_panel"] += len(inside)
        items = [item for item in items if item not in inside]
    if source not in ("text", "ocr") or not lines:
        return items
    kept = []
    for item in items:
        evidence = item["evidence"]
        unsure = source == "text" and min(evidence["presence_probability"], evidence["box_confidence"]) < wp.CONFIRMED
        lookalike = text_reads and SYMBOL_LOOKALIKE.match(wp.tag_key(item["tag"]))
        if unsure or lookalike or _prints_other(item["detection_box"], item["tag"], lines):
            coverage["excluded"]["unsupported_picture_marks"] = coverage["excluded"].get("unsupported_picture_marks", 0) + 1
        else:
            kept.append(item)
    return kept


def _verify(image: Image.Image, found: list[dict], usage: dict, coverage: dict) -> None:
    """Ask Jev whether each located callout is a real wall-type tag. The answer never removes a tag."""
    pending = [item for item in found if not item["_verified"]]
    lettered = [item for item in pending if not item.get("_numeric")][:MAX_VERIFY]
    numbered = [item for item in pending if item.get("_numeric")][:MAX_NUMERIC_VERIFY]
    cell = max(800, ceil(max(image.size) / 4))
    groups: dict[tuple[int, int], list[dict]] = {}
    for item in lettered + numbered:
        x, y = wp._center(item["detection_box"])
        groups.setdefault((int(x // cell), int(y // cell)), []).append(item)
    try:
        for (column, row), items in groups.items():
            crop = wp._region([column * cell - 100, row * cell - 100, (column + 1) * cell + 100,
                               (row + 1) * cell + 100], image.size)
            png, _, _ = wp._png(image.crop(crop), 1280, jev=True)
            for start in range(0, len(items), vp.JEV_BATCH):
                chunk = items[start:start + vp.JEV_BATCH]
                questions = {}
                for i, item in enumerate(chunk):
                    x, y = wp._center(item["detection_box"])
                    nx, ny = (x - crop[0]) / (crop[2] - crop[0]), (y - crop[1]) / (crop[3] - crop[1])
                    questions[f"c{i}"] = wp._noul(
                        f"Near x={nx:.3f}, y={ny:.3f} as image fractions from the top left, is the text "
                        f"{item['tag']!r} the printed wall-type tag callout for wall type {item['tag']} on this floor "
                        "plan, and not a room number, grid line, dimension, detail reference or note?")
                answers = wp._call(usage, vp.ask_jev, "Verify only text visibly printed in the drawing.",
                                   questions, png)
                for i, item in enumerate(chunk):
                    probability = wp._prob(answers[f"c{i}"].get("noul"), "Jev", usage)
                    item["confidence"] = round(probability, 4)
                    item["requires_review"] = probability < wp.CONFIRMED or item.get("_force_review", False)
                    item["evidence"]["jev_tag_probability"] = probability
                    item["_verified"] = True
    except llm.AIError as exc:
        coverage["verification_warning"] = f"Jev could not finish verifying tag callouts: {exc}"[:300]
    for item in pending:
        if not item["_verified"]:
            item["requires_review"] = True
            item["evidence"]["note"] = "Jev did not verify this tag callout."


def locate_tags(image: Image.Image, lines: list[dict], catalog: list[dict], source: str | None = None,
                regions: list[Box] | None = None) -> tuple[list[dict], dict]:
    """Return ([{tag, detection_box, confidence, requires_review, evidence}], usage) for every printed callout.

    ``lines`` are text lines in page-image pixels, ``source`` says where they came from ("text" or "ocr"),
    and ``regions`` are boxes (such as this sheet's own legend rows) where a tag is a definition, not a callout.
    """
    usage = wp._usage()
    tags = list(dict.fromkeys(entry["tag"] for entry in catalog if entry.get("tag")))
    coverage = {"scope": [0, 0, *image.size], "tier": None, "source": source, "callouts_found": 0,
                "regions_checked": 0, "limited_regions": [],
                "excluded": {"note_text": 0, "definition_rows": 0, "notes_or_legend_block": 0, "side_panel": 0}}
    found: list[dict] = []
    panels = drawing_area.title_panels(image, lines) if tags else []
    if tags and lines and source in ("text", "ocr"):
        found = _dedupe(_from_lines(lines, tags, image.size, regions or [], source, coverage, panels))
        coverage["tier"] = source
    if tags and not found:
        found = _dedupe(_picture_marks(_from_jev(image, tags, usage, coverage), lines, source, False, coverage, panels))
        coverage["tier"] = "jev"
    elif tags and found:
        # A page where the text layer found some tags can still hide others (outlined text, a tag drawn as a symbol).
        # Every lettered tag the text did not find is searched for on the image as well, so no tag is left unmarked.
        seen = {wp.tag_key(item["tag"]) for item in found}
        missing = [tag for tag in tags if wp.tag_key(tag) not in seen and not _numeric(tag)]
        coverage["missing_on_text"] = missing
        if missing:
            try:
                extra = [item for item in _picture_marks(_from_jev(image, missing, usage, coverage), lines, source, True,
                                                         coverage, panels)
                         if not any(_inside(wp._center(item["detection_box"]), region, REGION_PADDING) for region in regions or [])]
            except llm.AIError as exc:  # the text found the other tags: keep them, say which ones could not be searched
                extra = []
                coverage["search_warning"] = f"Jev could not search this page for {', '.join(missing)[:200]}: {exc}"[:300]
            found = _dedupe(found + extra)
    if not tags:
        coverage["limited_regions"].append({"box": [0, 0, *image.size],
                                            "reason": "No wall tags were extracted from the information pages."})
    elif not found:
        coverage["limited_regions"].append({"box": [0, 0, *image.size],
                                            "reason": "No printed tag callout was located on this page."})
    _verify(image, found, usage, coverage)
    # Only wall tags are marked. Jev's answer decides: a callout Jev says is not a wall-type tag (a note reference, a
    # detail mark, a room or grid number) is left out. A bare number must also be verified: unverified, it is too
    # likely a room number or grid bubble. A lettered tag Jev could not check stays, flagged for review.
    # A lettered tag printed in the drawing and named in the wall-type list is marked: Jev's yes/no answer is too noisy
    # on small callouts to remove one (it scored real ones low), so it only sets the confidence and the review flag.
    # A bare number is also a room number, grid bubble or detail mark: it is marked when Jev finds it above NUMBER_FLOOR,
    # and flagged for review unless Jev is sure (CONFIRMED). Unverified bare numbers are not marked.
    kept, numbers, coverage["below_floor"] = [], 0, []
    for item in found:
        if item.get("_numeric") and (not item["_verified"] or item["confidence"] < _floor(item["tag"])):
            numbers += 1
            coverage["below_floor"].append({"tag": item["tag"], "box": item["detection_box"], "floor": _floor(item["tag"]),
                                            "probability": item["confidence"] if item["_verified"] else None})
        else:
            kept.append(item)
    coverage["excluded"]["numbers_not_wall_tags"] = numbers
    coverage["excluded"]["not_wall_tags"] = 0
    found = kept
    coverage["callouts_found"] = coverage["walls_found"] = coverage["walls_linked"] = len(found)
    for item in found:
        item.pop("_verified", None)
        item.pop("_force_review", None)
        item.pop("_numeric", None)
    return found, {**usage, "coverage": coverage}
