"""Locate every printed wall-type tag callout on a floor plan.

The marks the estimator sees must sit ON the printed tag, so a located tag is the rectangle of the callout
itself, never a guessed wall run. Every catalog tag Jev extracted from the information pages is searched for:

1. ``text``: PDF text layer lines (exact positions).
2. ``ocr``: cached OCR lines, when the page has no text layer.
3. ``jev``: when neither finds a single callout (outlined text, scans without OCR), Jev boxes the tag symbols.

Jev then answers one yes/no question per located callout. The probability only sets ``confidence`` and
``requires_review``: a located tag is never dropped because of it.
"""

import re
from math import ceil

from PIL import Image

from app.core.config import settings
from app.services.ai import llm, vision_providers as vp, wall_pipeline_providers as wp

Box = list[float]

RIGHT_COLUMN = 0.78  # Notes and title-block column, ignored unless nothing else on the page matches.
MAX_CALLOUT_CHARS = 40  # Longer lines are notes or schedules, not a callout.
MAX_CALLOUT_WORDS = 4
NOTE_LINE_CHARS = 28  # A "long" text line, as found in note blocks and legends.
NOTE_NEIGHBORS = 3  # This many long lines around a candidate make it part of a notes or legend block.
REGION_PADDING = 6.0
MAX_VERIFY = 160  # Jev verification calls are bounded; the rest stay located and are flagged for review.
MAX_JEV_TAGS = 24
TEXT_CONFIDENCE = 0.9
OCR_CONFIDENCE = 0.75
_SEPARATOR = r"[\s\-‑–—]*"


def _tag_pattern(tag: str) -> re.Pattern | None:
    """Match the tag however the drawing prints its separators (WT-8, WT – 8, LTB. 1)."""
    key = wp.tag_key(tag)
    if not key:
        return None
    body = _SEPARATOR.join(re.escape(char) for char in key)
    return re.compile(rf"(?<![\w.\-]){body}(?![\w])(?![\-.]\d)", re.I)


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
                source: str, coverage: dict) -> list[dict]:
    patterns = [(tag, pattern) for tag in tags if (pattern := _tag_pattern(tag))]
    long_lines = [wp._center(line["box"]) for line in lines
                  if _valid_box(line.get("box")) and len((line.get("text") or "").strip()) > NOTE_LINE_CHARS]
    excluded = coverage["excluded"]
    main, right = [], []
    for line in lines:
        text, box = line.get("text") or "", line.get("box")
        if not text.strip() or not _valid_box(box):
            continue
        for tag, pattern in patterns:
            for match in pattern.finditer(text):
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
                item = {
                    "tag": tag, "detection_box": spot, "_verified": False,
                    "confidence": TEXT_CONFIDENCE if source == "text" else OCR_CONFIDENCE,
                    "requires_review": False,
                    "evidence": {"kind": "tag_callout", "source": source, "text": text, "line_box": box,
                                 "candidate_tag": tag,
                                 "mapping_reason": "The printed tag was found at this position on the floor plan."},
                }
                (right if center[0] > RIGHT_COLUMN * size[0] else main).append(item)
    if main:
        excluded["right_column"] += len(right)
        return main
    for item in right:
        item["requires_review"] = item["_force_review"] = True
        item["evidence"]["note"] = "Only found in the right-hand notes or title-block column."
    return right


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


def _verify(image: Image.Image, found: list[dict], usage: dict, coverage: dict) -> None:
    """Ask Jev whether each located callout is a real wall-type tag. The answer never removes a tag."""
    pending = [item for item in found if not item["_verified"]]
    cell = max(800, ceil(max(image.size) / 4))
    groups: dict[tuple[int, int], list[dict]] = {}
    for item in pending[:MAX_VERIFY]:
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
                "excluded": {"note_text": 0, "definition_rows": 0, "notes_or_legend_block": 0, "right_column": 0}}
    found: list[dict] = []
    if tags and lines and source in ("text", "ocr"):
        found = _dedupe(_from_lines(lines, tags, image.size, regions or [], source, coverage))
        coverage["tier"] = source
    if tags and not found:
        found = _dedupe(_from_jev(image, tags, usage, coverage))
        coverage["tier"] = "jev"
    if not tags:
        coverage["limited_regions"].append({"box": [0, 0, *image.size],
                                            "reason": "No wall tags were extracted from the information pages."})
    elif not found:
        coverage["limited_regions"].append({"box": [0, 0, *image.size],
                                            "reason": "No printed tag callout was located on this page."})
    _verify(image, found, usage, coverage)
    coverage["callouts_found"] = coverage["walls_found"] = coverage["walls_linked"] = len(found)
    for item in found:
        item.pop("_verified", None)
        item.pop("_force_review", None)
    return found, {**usage, "coverage": coverage}
