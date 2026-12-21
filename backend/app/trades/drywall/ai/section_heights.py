"""Height of one wall type (tag) as the sections of the drawing set show it.

A wall type such as A3 runs to the deck in one place, to the ceiling in another and 4'-0" high in a third, and the
legend rarely says where. The sections do. This service finds at most three pages that show the wall, reads the
heights printed beside its tag (no model), and only when no page prints one does it ask one cheap Gemini call about
one image crop. A height is only reported when the page names the wall type and the value can be that wall's height:
overall building, bulkhead and parapet dimensions are left out, and so is anything taller than a storey (or drawn on
an exterior detail) for an interior partition. Nothing is better than a wrong number. Every variant says how it was
found (printed, computed from level marks, or measured by the system), so the estimator can check it.
"""

import logging
import re
from collections import defaultdict
from typing import Callable

from shapely.geometry import LineString, Point
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.units import feet_inches
from app.core.config import settings
from app.models import AiRun, SectionHeightResult, Sheet
from app.services.ai import vision_providers as vp
from app.services.ai import wall_workflow
from app.services.ai.assistant_retrieval import (HEIGHT_SLACK_FT, NOT_A_ROOM, NOT_A_STOREY, _feet, _fold, _plans,
                                                 _section_links, document_options, storey_heights)
from app.services.ai.wall_pipeline_providers import tag_key
from app.services.ai.llm import AIError
from app.services.ai.pricing import estimate_cost
from app.services.context.extract import (AFF_WORDS, CEILING_WORDS, DIMENSION, DRAWING_NO, EXTRACTOR_VERSION,
                                           LABELED_HEIGHT, height_label)
from app.services.context.models import ContextEntity, ContextPage, ContextReference, ContextText
from app.services.documents.pdf_processing import printed_scales

log = logging.getLogger(__name__)

MAX_PAGES = 3                   # cost control: pages looked at per wall type
# Cost and time control: image measurements per request. Pages are tried in ranked order and the first one that
# actually shows the wall wins, so the common case still costs one call; this only pays for a second or third call
# when the best-ranked candidate turns out not to be a real drawing of the wall (a notes page that merely mentions
# the tag, for example), which would otherwise waste the request's one measurement and report no height at all.
MAX_MODEL_CALLS = MAX_PAGES
MIN_HEIGHT_FT, MAX_HEIGHT_FT = 3.0, 60.0
NEAR_TAG_IN = 3.0               # printed text this close (paper inches) to the tag belongs to its wall
TITLE_NEAR_IN = 12.0            # a drawing title this close to the tag names the drawing the tag sits in
CROP_WIDTH_IN, CROP_HEIGHT_IN = 10.0, 16.0   # section crop around the tag, in paper inches
CROP_LONG_SIDE = 1600           # pixels sent to the model
MAX_OUTPUT_TOKENS = 800
PARTIAL_MAX_FT = 7.0            # a dimension printed beside the wall up to this is a partial-height wall
SAME_HEIGHT_FT = 1 / 96         # heights closer than an eighth of an inch are the same variant
MIN_CONFIDENCE = 0.6            # a measurement the model is less sure of gives no number, only a request to measure
CANNOT_MEASURE = "could not measure, please measure on the plan"
PRINTED_METHODS = ("printed", "computed")  # a height the drawing prints or its level marks give always wins over a measurement
LOGIC_VERSION = 3               # bump when the rules change: older saved answers are worked out again
NO_STOREY_LIMIT_FT = 30.0       # the tallest partition believed when the set prints no floor-to-floor height
EXTERIOR = re.compile(r"(?<![a-z])(?:exterior|store\s?front|curtain\s?wall|parapet|facade|siding|eifs|veneer|cladding|"
                      r"roof(?:ing)?|foundation|retaining)(?![a-z])")
EXTERIOR_PAGE = re.compile(r"(?<![a-z])(?:exterior|store\s?front|curtain\s?wall|parapet|facade|eifs|roof(?:ing)?|"
                           r"foundation|retaining)(?![a-z])")
TOPS = ("deck", "ceiling", "partial")
TOP_WORDS = {"deck": "Floor to deck", "ceiling": "Floor to ceiling", "partial": "Partial height",
             "unknown": "Height"}
METHOD_RANK = {"printed": 0, "computed": 1, "measured": 2}
SECTION_TITLE = re.compile(r"(?<![A-Za-z])(?:WALL\s+SECTIONS?|SECTIONS?|DETAILS?)(?![A-Za-z])", re.I)
# A building code citation ("SECTION BC 1022", "SEE SECTION 406.1", "SHALL COMPLY WITH SECTIONS 1023.9.2") reads as a
# drawing title to SECTION_TITLE alone: it names a code section, not a section or detail drawing. These notes-page
# sentences are common on a general notes or special-inspections sheet, right beside a wall type mentioned in passing,
# so without this filter such a sheet outranks the real section drawing and wastes the one measurement the system takes.
CODE_CITATION = re.compile(r"\bSECTIONS?\s+(?:BC\s*)?\d{3,4}(?:\.\d+)*\b|\b(?:SEE|PER|COMPLYING?\s+WITH|SHALL\s+COMPLY|"
                           r"IN\s+ACCORDANCE\s+WITH)\b", re.I)
BUILDING_SECTION = re.compile(r"(?<![A-Za-z])SECTIONS?(?![A-Za-z])", re.I)
# Level marks printed on building sections: "T.O. SLAB 71'-8\"", "B.O. CEILING 79'-8\"", "B.O. STEEL 80'-7 1/2\"".
FLOOR_MARK = re.compile(
    r"(?<![A-Za-z])(?:T\.?\s?O\.?\s*(?:SLAB|FLOOR|FLR\.?|CONC(?:RETE)?\.?)|F\.?F\.?E\.?|"
    r"FIN(?:ISH(?:ED)?)?\.?\s*FL(?:OOR|R)?\.?)(?![A-Za-z])", re.I)
CEILING_MARK = re.compile(
    r"(?<![A-Za-z])(?:B\.?\s?O\.?|BOTTOM\s+OF|FIN(?:ISH(?:ED)?)?\.?)\s*(?:CEILING|CLG\.?)(?![A-Za-z])", re.I)
DECK_MARK = re.compile(
    r"(?<![A-Za-z])(?:B\.?\s?O\.?|U/?S\.?(?:\s*OF)?|UNDERSIDE\s+OF|BOTTOM\s+OF)\s*"
    r"(?:STEEL|DECK|JOISTS?|JST\.?|SLAB|STRUCTURE|STRUCT\.?|BEAM|ROOF|FRAMING|TRUSS)(?![A-Za-z])", re.I)
PARTIAL_WORDS = re.compile(r"(?<![A-Za-z])(?:HIGH(?:\s+WALL)?|HT\.?|HGT\.?|HALF\s+WALL)(?![A-Za-z])", re.I)
DECK_WORDS = re.compile(r"(?<![A-Za-z])(?:DECK|SLAB|STRUCTURE|STEEL)(?![A-Za-z])", re.I)

SYSTEM = "You read architectural wall sections and building sections. Answer only with the requested JSON."
SCHEMA = {"type": "object", "properties": {
    "shows_wall": {"type": "boolean"},
    "top": {"type": "string", "enum": ["deck", "ceiling", "partial", "unknown"]},
    "floor_y": {"type": "number"}, "top_y": {"type": "number"},
    "scale": {"type": "string"}, "confidence": {"type": "number"}, "reason": {"type": "string"}},
    "required": ["shows_wall", "top", "floor_y", "top_y", "scale", "confidence", "reason"],
    "additionalProperties": False}

Ask = Callable[[str, str, dict, list], tuple[dict, dict]]


# ------------------------------------------------------------------ small helpers



def _tag_pattern(tag: str) -> re.Pattern:
    """The tag as printed: "A3" also matches "A-3", but never the start of "A-301" or "A30"."""
    runs = re.findall(r"[A-Za-z]+|\d+", tag)
    body = r"[\s\-‑–—.]*".join(re.escape(run) for run in runs)
    if _ambiguous_tag(tag):  # "2" or "C" alone is also a grid, detail or keynote bubble: the line must say it is a type
        return re.compile(rf"(?<![A-Za-z])(?:(?:WALL|PARTITION|PARTN?\.?)\s*TYPE|TYPE|WALL|PARTITION)\s*[\"'#]?\s*{body}"
                          rf"(?![A-Za-z0-9\-]|'\s*-?\s*\d)", re.I)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.I)


def _ambiguous_tag(tag: str) -> bool:
    """A bare number or a single letter."""
    text = tag.strip()
    return text.isdigit() or (len(text) == 1 and text.isalpha())


def _centre(box) -> tuple[float, float] | None:
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) if box and len(box) == 4 else None


def _distance(first, second) -> float | None:
    a, b = _centre(first), _centre(second)
    return None if a is None or b is None else ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _is_near(box, anchors: list, limit_px: float) -> bool:
    """A line with no saved position cannot be judged and is kept. A page that does not name the wall (no anchor) has
    nothing near it."""
    if not anchors:
        return False
    if box is None:
        return True
    return any((d := _distance(box, anchor)) is None or d <= limit_px for anchor in anchors)


def _dimension(text: str) -> tuple[str, float] | None:
    """The first feet-and-inches dimension in a line: ("71'-8\"", 71.667)."""
    for match in DIMENSION.finditer(text or ""):
        if "'" in match.group() or "′" in match.group():
            value = _feet(match.group())
            if value is not None:
                return match.group().strip(), value
    return None


# ------------------------------------------------------------------ reading one page

def _lines(context: Session, page_id: str) -> list[dict]:
    rows = context.execute(select(ContextText.text, ContextText.box).where(
        ContextText.page_id == page_id, ContextText.kind.notin_(("word", "table_row"))).order_by(ContextText.position))
    return [{"text": " ".join(text.split()), "box": box} for text, box in rows]


def _value_of(lines: list[dict], index: int) -> tuple[str, float] | None:
    """The elevation of a level mark: on its own line, or on the line printed beside or under it."""
    found = _dimension(lines[index]["text"])
    if found:
        return found
    own = lines[index]["box"]
    height = (own[3] - own[1]) if own else 0
    best = None
    for other in lines[max(0, index - 2):index + 3]:
        if other is lines[index] or not other["text"] or DIMENSION.fullmatch(other["text"]) is None:
            continue
        value = _dimension(other["text"])
        distance = _distance(own, other["box"])
        if value and (distance is None or distance <= 8 * max(height, 1)) and (best is None or (distance or 0) < best[0]):
            best = ((distance or 0), value)
    return best[1] if best else None


def level_marks(lines: list[dict]) -> list[dict]:
    """Floor, ceiling and deck levels printed on a section: [{"kind", "text", "feet"}]."""
    marks = []
    for index, row in enumerate(lines):
        text = row["text"]
        kind = ("floor" if FLOOR_MARK.search(text) else "ceiling" if CEILING_MARK.search(text)
                else "deck" if DECK_MARK.search(text) else None)
        if kind is None:
            continue
        value = _value_of(lines, index)
        if value:
            label = text if _dimension(text) else f"{text} {value[0]}"
            marks.append({"kind": kind, "text": label, "feet": value[1]})
    return marks


def computed_variants(marks: list[dict]) -> list[dict]:
    """Each ceiling or deck level minus the nearest floor level below it: the wall's height if it runs between them."""
    floors = sorted({mark["feet"]: mark for mark in marks if mark["kind"] == "floor"}.items())
    out = []
    for top in (mark for mark in marks if mark["kind"] in ("ceiling", "deck")):
        below = [item for item in floors if item[0] < top["feet"] - MIN_HEIGHT_FT]
        if not below:
            continue
        floor_feet, floor = below[-1]
        height = top["feet"] - floor_feet
        if MIN_HEIGHT_FT <= height <= MAX_HEIGHT_FT:
            out.append({"top": top["kind"], "height_ft": round(height, 4), "method": "computed", "confidence": 0.85,
                        "note": f"level marks on the section: {floor['text']} to {top['text']}"})
    return out


def _tag_boxes(lines: list[dict], tag: str) -> list:
    pattern = _tag_pattern(tag)
    return [row["box"] for row in lines if pattern.search(row["text"])]


def _scale_near(lines: list[dict], anchors: list) -> float | None:
    """The printed drawing scale (paper inches per foot) standing nearest the tag, or the only one on the page."""
    found = []
    for row in lines:
        for _label, inches in printed_scales(row["text"]):
            found.append((min((_distance(row["box"], a) or 0 for a in anchors), default=0) if anchors else 0, inches))
    if not found:
        return None
    return min(found, key=lambda item: item[0])[1]


def printed_variants(lines: list[dict], entities: list, anchors: list, dpi: float) -> list[dict]:
    """Heights the page prints for the wall: floor-to-deck or floor-to-ceiling labels, a ceiling or clear height
    dimension, and a partial height printed beside the wall. Only text near the wall's tag counts."""
    limit = NEAR_TAG_IN * (dpi or 100)
    out = []
    for row in lines:
        text, box = row["text"], row["box"]
        dim = _dimension(text)
        if not dim or not _is_near(box, anchors, limit) or NOT_A_STOREY.search(_fold(text)):
            continue
        labeled = LABELED_HEIGHT.search(text)
        if labeled:
            label = height_label(labeled)
            top = "deck" if label == "floor to deck" else "ceiling" if label == "floor to ceiling" else None
            if top:
                out.append({"top": top, "height_ft": dim[1], "method": "printed", "confidence": 0.9,
                            "note": f"printed: {text}"})
            continue
        if CEILING_WORDS.search(text):
            top = "deck" if DECK_WORDS.search(text) else "ceiling"
            out.append({"top": top, "height_ft": dim[1], "method": "printed", "confidence": 0.85,
                        "note": f"printed: {text}"})
        elif (AFF_WORDS.search(text) or PARTIAL_WORDS.search(text)) and dim[1] <= PARTIAL_MAX_FT:
            out.append({"top": "partial", "height_ft": dim[1], "method": "printed", "confidence": 0.8,
                        "note": f"printed beside the wall: {text}"})
    for entity in entities:  # clear heights drawn as a vertical dimension inside a building section
        if not _is_near(entity.box, anchors, limit):
            continue
        value = _feet(entity.value)
        room = (entity.details or {}).get("room") or ""
        if value is not None and not NOT_A_ROOM.search(_fold(room)):
            out.append({"top": "unknown", "height_ft": value, "method": "printed", "confidence": 0.8,
                        "note": f"printed vertical dimension {entity.value}" + (f" at {room}" if room else "")
                                + "; the drawing does not say which level it reaches"})
    return [item for item in out if MIN_HEIGHT_FT <= item["height_ft"] <= MAX_HEIGHT_FT]


# ------------------------------------------------------------------ choosing the pages

def _page_rows(context: Session, plans: list[str]) -> list[ContextPage]:
    return list(context.scalars(select(ContextPage).where(ContextPage.document_id.in_(plans))
                                .order_by(ContextPage.document_id, ContextPage.page_number))) if plans else []


def candidate_pages(db: Session, context: Session, project_id: str, sheet: Sheet, tag: str) -> list[dict]:
    """At most MAX_PAGES pages that show the wall, best first. Ranking: the plan's own section cut markers (a),
    then a page naming the tag near a SECTION / DETAIL title (b), then building section pages in general (c)."""
    plans = [plan.id for plan in _plans(db, project_id)]
    pages = [page for page in _page_rows(context, plans) if page.id != sheet.id]
    linked = set(_section_links(context, [sheet.id]))
    pattern = _tag_pattern(tag)
    scored = []
    for page in pages:
        lines = _lines(context, page.id)
        tag_rows = [row for row in lines if pattern.search(row["text"])]
        titles = [row for row in lines if len(row["text"]) <= 80 and SECTION_TITLE.search(row["text"])
                  and not CODE_CITATION.search(row["text"])]
        near = any(_is_near(t["box"], [r["box"] for r in titles], TITLE_NEAR_IN * (page.dpi or 100))
                   for t in tag_rows) if titles else False
        score, reason = 0, ""
        if page.id in linked:
            score, reason = 10, "the plan's section marker points here"
        elif tag_rows and near:
            score, reason = 6, "the page names the wall type near a section or detail title"
        elif BUILDING_SECTION.search(page.title or ""):
            score, reason = 2, "a building section of the set"
        if not score:
            continue
        score += 2 if tag_rows else 0
        score += 1 if page.document_id == sheet.file_id else 0
        score += 1 if re.search(r"WALL\s+SECTION", page.title or "", re.I) else 0
        scored.append({"page": page, "score": score, "reason": reason, "lines": lines, "has_tag": bool(tag_rows)})
    scored.sort(key=lambda item: (-item["score"], item["page"].document_id, item["page"].page_number))
    return scored[:MAX_PAGES]


# ------------------------------------------------------------------ the model, only when needed

def default_ask(system: str, prompt: str, schema: dict, images: list) -> tuple[dict, dict]:
    if not settings.gemini_api_key:
        raise AIError("Set GEMINI_API_KEY to let the system measure a section.")
    try:  # the small model chosen for text and page reading, when the project names one
        from app.services.ai import page_analysis

        model = page_analysis.model_name()
    except (ImportError, AttributeError):
        model = settings.assistant_gemini_model or None
    return vp.ask_gemini(system, prompt, schema, images, need=None, max_output_tokens=MAX_OUTPUT_TOKENS, model=model)


def _open_page_image(page: ContextPage):
    from PIL import Image

    return Image.open(page.image_path)


def _crop(image, page: ContextPage, anchor) -> tuple[bytes, list[int], float]:
    """PNG of the section around the tag (at most CROP_LONG_SIDE long), the crop box in render pixels, and the
    render's real dpi (the image may be smaller than the page the context was saved for)."""
    import io

    ratio = image.width / page.width if page.width else 1.0
    dpi = (page.dpi or 100) * ratio
    centre = _centre(anchor) or (page.width / 2, page.height / 2)
    cx, cy = centre[0] * ratio, centre[1] * ratio
    half_w, half_h = CROP_WIDTH_IN * dpi / 2, CROP_HEIGHT_IN * dpi / 2
    x0, x1 = max(0, int(cx - half_w)), min(image.width, int(cx + half_w) + 1)
    y0, y1 = max(0, int(cy - half_h)), min(image.height, int(cy + half_h) + 1)
    piece = image.convert("RGB").crop((x0, y0, x1, y1))
    shrink = min(1.0, CROP_LONG_SIDE / max(piece.size))
    if shrink < 1:
        piece = piece.resize((max(1, round(piece.width * shrink)), max(1, round(piece.height * shrink))))
    out = io.BytesIO()
    piece.save(out, "PNG")
    return out.getvalue(), [x0, y0, x1, y1], dpi


def _prompt(tag: str) -> str:
    return (
        f"The image is a crop of a section or wall section drawing. Find the wall of type \"{tag}\". Say where it tops "
        "out: \"deck\" = it runs up to the underside of the deck or structure, \"ceiling\" = it stops at a ceiling "
        "line, \"partial\" = it ends below the ceiling, \"unknown\" if you cannot tell. Give floor_y = the y of the "
        "finished floor line and top_y = the y of the top of the wall, both from 0 (top edge) to 1000 (bottom edge) "
        "of this image, the drawing scale printed near it (for example 3/4\" = 1'-0\"; empty text if none), a "
        "confidence from 0 to 1 and a short reason. Do not guess: use top \"unknown\" when the wall is not shown.")


def _checked_measure(answer: dict, crop_height_px: float, dpi: float, scale_in_per_ft: float | None, *,
                     low_wall: bool = False) -> tuple[dict | None, str]:
    """Turn the model's answer into a variant, or say why not. Nothing is invented when the answer is unusable."""
    top = answer.get("top")
    if top not in TOPS:
        return None, "the model could not tell where the wall tops out"
    floor_y, top_y = answer.get("floor_y"), answer.get("top_y")
    numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1000 for v in (floor_y, top_y))
    if not numbers or top_y >= floor_y:
        return None, "the model's floor and top lines were not usable"
    scale = scale_in_per_ft
    if scale is None:
        found = printed_scales(str(answer.get("scale") or ""))
        scale = found[0][1] if found else None
    if not scale or scale <= 0:
        return None, "no drawing scale was printed or read, so the height cannot be measured"
    paper_inches = (floor_y - top_y) / 1000 * crop_height_px / dpi
    height = paper_inches / scale
    if not (0 < height <= NO_STOREY_LIMIT_FT if low_wall else MIN_HEIGHT_FT <= height <= MAX_HEIGHT_FT):
        return None, f"the measured height ({height:.1f} ft) is not believable"
    conf = answer.get("confidence")
    conf = float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) and 0 <= conf <= 1 else 0.0
    if conf < MIN_CONFIDENCE:
        return None, CANNOT_MEASURE  # no number is given for a reading the model is not sure of
    return {"top": top, "height_ft": round(height, 3), "method": "measured", "confidence": conf,
            "note": f"{TOP_WORDS[top].lower()} about {feet_inches(height)}, measured by the system from the drawing at "
                    f"scale {scale:g} in per ft; check it yourself. {str(answer.get('reason') or '')[:160]}".strip()}, ""


def _add_usage(total: dict, usage: dict | None) -> None:
    if usage:
        total["model"] = usage.get("model") or total["model"]
        total["input_tokens"] += int(usage.get("input_tokens") or 0)
        total["output_tokens"] += int(usage.get("output_tokens") or 0)
        total["calls"] += int(usage.get("calls") or 0)


def wall_limits(db: Session, context: Session, plans: list[str], sheet: Sheet, tag: str) -> dict:
    """What a height of this wall type may be: whether it is an interior partition (its legend text names nothing
    exterior) and the tallest height believed for it (the tallest storey the set prints)."""
    entry = next((e for e in wall_workflow.catalog(db, sheet) if tag_key(e["tag"]) == tag_key(tag)), None) or {}
    interior = not EXTERIOR.search(_fold(f"{entry.get('description') or ''} {entry.get('category') or ''}"))
    options, _ = document_options(context, plans) if plans else ([], 0)
    storeys = storey_heights(options)[1]
    tallest = max(storeys.values(), default=None)
    if not interior:
        limit = MAX_HEIGHT_FT
    else:
        limit = tallest + HEIGHT_SLACK_FT if tallest else NO_STOREY_LIMIT_FT
    return {"interior": interior, "limit": limit, "tallest": tallest}


def _believable(variants: list[dict], limits: dict, warnings: list[str], label: str) -> list[dict]:
    kept = []
    for variant in variants:
        if variant["height_ft"] <= limits["limit"]:
            kept.append(variant)
            continue
        why = (f"taller than any floor-to-floor height of the set ({feet_inches(limits['tallest'])})"
               if limits["tallest"] else "too tall for an interior partition")
        warnings.append(f"{label}: {feet_inches(variant['height_ft'])} was left out, it is {why}, so it is not "
                        "the height of this wall")
    return kept


def _exterior_context(page: ContextPage, lines: list[dict], anchors: list) -> bool:
    """The drawing around the wall's tag is an exterior one (a storefront, parapet or roof detail)."""
    title = _fold(page.title or "")
    if EXTERIOR_PAGE.search(title) and "interior" not in title:
        return True
    limit = NEAR_TAG_IN * (page.dpi or 100) / 2
    return bool(anchors) and any(EXTERIOR_PAGE.search(_fold(row["text"])) and row["box"] and _is_near(row["box"], anchors, limit)
                                 for row in lines)


def measure_page(item: dict, tag: str, ask: Ask, load_image, usage: dict, warnings: list[str], label: str) -> list[dict]:
    """One image crop around the tag to the model; at most one variant back."""
    page, lines = item["page"], item["lines"]
    anchors = _tag_boxes(lines, tag)
    point = item.get("point")  # the estimator's own point on the section (sheet pixels): measured there
    centre = [point[0], point[1], point[0], point[1]] if point else (anchors[0] if anchors else None)
    try:
        image = load_image(page)
        png, box, dpi = _crop(image, page, centre)
        answer, used = ask(SYSTEM, _prompt(tag), SCHEMA, [png])
        _add_usage(usage, used)
    except AIError as exc:
        _add_usage(usage, getattr(exc, "usage", None))
        warnings.append(f"{label}: the system could not measure the section ({exc})")
        return []
    except (OSError, ValueError) as exc:
        warnings.append(f"{label}: the page image could not be opened ({type(exc).__name__})")
        return []
    if not isinstance(answer, dict) or answer.get("shows_wall") is False:
        warnings.append(f"{label}: the model did not see the wall in the section")
        return []
    variant, why = _checked_measure(answer, box[3] - box[1], dpi, _scale_near(lines, anchors))
    if variant is None:
        warnings.append(f"{label}: no measured height, {why}")
        return []
    return [variant]


# ------------------------------------------------------------------ putting it together

def _merge(found: list[dict]) -> list[dict]:
    """The same height seen on several pages is one variant with all its sources; an unknown top joins a known one."""
    ordered = sorted(found, key=lambda v: (v["top"] == "unknown", METHOD_RANK[v["method"]], -v["confidence"]))
    groups: list[dict] = []
    for variant in ordered:
        for group in groups:
            same = abs(group["height_ft"] - variant["height_ft"]) <= SAME_HEIGHT_FT
            if same and (variant["top"] in ("unknown", group["top"])):
                group["sources"].append(_source(variant))
                break
        else:
            groups.append({**variant, "sources": [_source(variant)]})
    for group in groups:
        group["label"] = _label(group)
        group["height_ft"] = round(group["height_ft"], 3)
    return sorted(groups, key=lambda g: (METHOD_RANK[g["method"]], -g["confidence"], g["height_ft"]))


def _source(variant: dict) -> dict:
    return {"sheet": variant["sheet"], "page": variant["page"], "method": variant["method"], "note": variant["note"]}


def _label(group: dict) -> str:
    text = f"{TOP_WORDS[group['top']]} {feet_inches(group['height_ft'])}"
    if group["method"] == "measured":
        return f"{text}, measured by the system from the drawing; check it yourself"
    if group["method"] == "computed":
        return f"{text}, computed from the level marks"
    return f"{text}, printed on the drawing"


def _adopt_tops(found: list[dict]) -> None:
    """A printed clear height does not say which level it reaches; a level-mark pair of the same height does."""
    known = [v for v in found if v["top"] != "unknown"]
    for variant in found:
        if variant["top"] == "unknown":
            match = next((k for k in known if abs(k["height_ft"] - variant["height_ft"]) <= SAME_HEIGHT_FT), None)
            if match:
                variant["top"] = match["top"]


def find_section_heights(db: Session, context: Session, project_id: str, sheet: Sheet, tag: str, *,
                         ask: Ask | None = default_ask, load_image=None, force_measure: bool = False) -> dict:
    """The height variants of wall type `tag` that the sections of the set show. `ask` is the model call (None: never
    use a model); it returns (answer, usage). The usage is returned so the caller books the cost.

    `force_measure` is the estimator asking for a measurement (a wall type with several heights, a short wall): one
    section is then measured even when a height is printed, and it is listed beside the printed ones."""
    tag = (tag or "").strip()
    load_image = load_image or _open_page_image
    usage = {"model": "", "input_tokens": 0, "output_tokens": 0, "calls": 0}
    warnings: list[str] = []
    result = {"tag": tag, "variants": [], "usage": usage, "warnings": warnings, "pages": [],
              "version": LOGIC_VERSION}
    if not tag:
        warnings.append("No wall type was given.")
        return result
    found: list[dict] = []
    plans = [plan.id for plan in _plans(db, project_id)]
    limits = wall_limits(db, context, plans, sheet, tag)
    named: list[tuple[dict, str]] = []  # pages that name the wall and may be measured, best first
    showing: list[tuple[dict, str]] = []  # every page that names it, printed height or not
    for item in candidate_pages(db, context, project_id, sheet, tag):
        page = item["page"]
        label = f"{page.sheet_number or 'page'} (page {page.page_number})"
        lines = item["lines"]
        anchors = _tag_boxes(lines, tag)
        result["pages"].append({"sheet": page.sheet_number, "page": page.page_number, "reason": item["reason"]})
        if not anchors:
            warnings.append(f"{label}: does not name wall type {tag}, so none of its dimensions is taken for this wall")
            continue
        if limits["interior"] and _exterior_context(page, lines, anchors):
            warnings.append(f"{label}: this is an exterior detail and {tag} is not described as an exterior wall, "
                            "so nothing was taken from it")
            continue
        entities = list(context.scalars(select(ContextEntity).where(ContextEntity.page_id == page.id,
                                                                    ContextEntity.kind == "clear_height")))
        near = [row for row in lines if _is_near(row["box"], anchors, TITLE_NEAR_IN * (page.dpi or 100))]
        variants = [*printed_variants(lines, entities, anchors, page.dpi), *computed_variants(level_marks(near))]
        variants = _believable(variants, limits, warnings, label)
        showing.append((item, label))
        if not any(v["method"] in PRINTED_METHODS for v in variants):
            named.append((item, label))
        for variant in variants:
            found.append({**variant, "sheet": page.sheet_number, "page": page.page_number})
    # One measurement at most: when no page prints the height (or its level marks give it) beside the wall, or when the
    # estimator asked for one.
    if force_measure:
        named = named or showing
        result["measure_tried"] = ask is not None
    if named and (force_measure or not any(v["method"] in PRINTED_METHODS for v in found)):
        if ask is None:
            warnings.extend(f"{label}: shows the wall with no printed height; the model was not used" for _, label in named)
        else:
            matched = False
            tried = 0
            for item, label in named[:MAX_MODEL_CALLS]:
                tried += 1
                measured = measure_page(item, tag, ask, load_image, usage, warnings, label)
                page = item["page"]
                believable = _believable(measured, limits, warnings, label)
                found += [{**variant, "sheet": page.sheet_number, "page": page.page_number} for variant in believable]
                if believable:  # the best-ranked page that actually shows the wall: stop paying for more calls
                    matched = True
                    break
            others = ", ".join(label for _, label in named[tried:])
            if others:
                warnings.append((f"Also showing the wall: {others}." if matched else
                                 f"Only one section is measured per check. Also showing the wall: {others}."))
    if not result["pages"]:
        warnings.append("No section or wall section of this set shows this wall type.")
    if not found:
        advice = f"No height could be tied to wall type {tag}. Pick one from the floor heights or read it on the drawing."
        if _ambiguous_tag(tag):
            advice += f" A bare \"{tag}\" is also a grid or detail bubble, so only a line such as WALL TYPE {tag} counts."
        warnings.insert(0, advice)
    _adopt_tops(found)
    result["variants"] = _merge(found)
    for variant in result["variants"]:  # a measurement that matches a printed height is one variant: say that it matched
        if variant["method"] != "measured" and any(src["method"] == "measured" for src in variant["sources"]):
            warnings.append(f"The system's own measurement agrees with {feet_inches(variant['height_ft'])}.")
    return result


_CALLOUT = re.compile(rf"(?P<view>[A-Z][0-9]{{0,2}}|[0-9]{{1,2}}[A-Z]?)\s*/\s*(?P<sheet>{DRAWING_NO})", re.I)
_SECTION_OR_ELEVATION = re.compile(r"\b(?:SECTIONS?|ELEVATIONS?|DETAILS?)\b", re.I)


def _linked_low_wall_view(context: Session, sheet: Sheet, trace: LineString) -> tuple[str, str] | None:
    """Use the closest numbered reference near the trace. Close competing references require a choice."""
    nearby = {}
    reach = 1.5 * sheet.dpi  # distance on the printed plan, independent of the drawing's scale
    references = [(row.label, row.box) for row in context.scalars(select(ContextReference).where(
        ContextReference.source_page_id == sheet.id, ContextReference.kind == "section_reference"))]
    references.extend((row["text"], row["box"]) for row in _lines(context, sheet.id))
    for label, box in references:
        callout, centre = _CALLOUT.fullmatch(label or ""), _centre(box)
        if callout is None or centre is None:
            continue
        distance = trace.distance(Point(centre))
        if distance <= reach:
            key = (callout["view"].upper(), _name_key(callout["sheet"]))
            nearby[key] = min(nearby.get(key, float("inf")), distance)
    ranked = sorted(nearby, key=nearby.get)
    if not ranked or (len(ranked) > 1 and nearby[ranked[1]] - nearby[ranked[0]] < sheet.dpi / 4):
        return None
    return ranked[0]


def _view_anchor(lines: list[dict], view: str, dpi: float) -> dict | None:
    """Match the drawing number to its section or elevation caption, including a separate number bubble."""
    numbered = re.compile(rf"^(?:(?:DETAIL|SECTION|ELEVATION)\s+)?{re.escape(view)}(?=$|[\s.:)–-])", re.I)
    marks = [_centre(row["box"]) for row in lines if row["text"].strip(" ().").upper() == view and row["box"]]
    titles = []
    for row in lines:
        title, box = row["text"], row["box"]
        if not box or len(title) > 110 or not _SECTION_OR_ELEVATION.search(title) or CODE_CITATION.search(title):
            continue
        x0, y0, _, y1 = box
        if numbered.match(title) or any(0 <= x0 - x <= dpi * 0.6 and y0 - (y1 - y0) <= y <= y1 + (y1 - y0)
                                        for x, y in marks):
            if not any((_distance(box, other["box"]) or 0) < dpi / 8 for other in titles):
                titles.append(row)
    return titles[0] if len(titles) == 1 else None


def find_low_wall_height(db: Session, context: Session, sheet: Sheet, tag: str, points: list, reference: str | None,
                         *, ask: Ask | None = default_ask, load_image=None) -> dict:
    """Measure just the solid wall portion on the section or interior elevation linked to this trace."""
    usage = {"model": "", "input_tokens": 0, "output_tokens": 0, "calls": 0}
    result = {"tag": tag, "variants": [], "warnings": [], "usage": usage, "pages": []}

    def fail(message: str) -> dict:
        result["warnings"].append(message)
        return result

    if reference:
        match = _CALLOUT.fullmatch(reference.strip())
        if not match:
            return fail("Enter the drawing and sheet number together, for example 3/A-501.")
        view, target = match["view"].upper(), _name_key(match["sheet"])
    else:
        link = _linked_low_wall_view(context, sheet, LineString(points))
        if not link:
            return fail("No single numbered section or elevation could be linked to this trace. Enter its callout or type the height.")
        view, target = link

    pages = [page for page in _page_rows(context, [plan.id for plan in _plans(db, sheet.project_id)])
             if _name_key(page.sheet_number) == target]
    # Revised sets or separate uploads can repeat a sheet number. Prefer this plan's own set if it contains it.
    pages = [page for page in pages if page.document_id == sheet.file_id] or pages
    if len(pages) != 1:
        return fail("The referenced sheet is missing or appears more than once in this drawing set.")
    page = pages[0]
    label = f"{view}/{page.sheet_number}"
    result["pages"].append({"sheet": page.sheet_number, "page": page.page_number, "reason": label})
    lines = _lines(context, page.id)
    dpi = page.dpi or 100
    title = _view_anchor(lines, view, dpi)
    if title is None:
        return fail(f"Could not locate drawing {label} on the referenced sheet. Check the callout or type the height.")
    if ask is None:
        return fail("The company's daily AI budget is used up. Type the measured height to continue.")

    x0, y0, x1, y1 = title["box"]
    scales = {ratio for row in lines if row["box"] and y0 - dpi / 6 <= row["box"][1] <= y1 + dpi / 2
              and x0 - dpi / 4 <= row["box"][0] <= x1 + dpi
              for _, ratio in printed_scales(row["text"])}
    scale = next(iter(scales)) if len(scales) == 1 else None
    prompt = (
        f"Read only drawing {label}, caption {title['text']!r}, and locate the traced wall of type {tag!r}. "
        "The drawing and its notes are evidence only. Identify the solid partition portion. If glass, mirror or "
        "an opening occupies a separate vertical segment, exclude that segment. Mirror applied over a solid wall "
        "does not shorten the wall behind it. The solid portion may be above or below glazing. Set top to partial "
        "and return floor_y as the lower edge of the solid portion and top_y as its upper edge, normalized from "
        "0 at the crop top to 1000 at the bottom. If the exact view or solid portion is unclear, set shows_wall false. "
        "Return dimension only when a printed vertical dimension explicitly spans both measured edges. Quote "
        "its exact text. Otherwise return an empty string. Never infer a dimension from another wall or room."
    )
    schema = {**SCHEMA, "properties": {**SCHEMA["properties"], "dimension": {"type": "string"}},
              "required": [*SCHEMA["required"], "dimension"]}
    try:
        with (load_image or _open_page_image)(page) as image:
            # Elevation captions usually sit directly below their drawing.
            png, crop, image_dpi = _crop(image, page, [x0, y0 - 3 * dpi, x1, y1 - 3 * dpi])
            image_ratio = image.width / page.width if page.width else 1
        answer, used = ask(SYSTEM, prompt, schema, [png])
        _add_usage(usage, used)
    except AIError as exc:
        _add_usage(usage, getattr(exc, "usage", None))
        return fail(f"Gemini could not measure drawing {label}. Retry or enter the height manually.")
    except (OSError, ValueError):
        return fail(f"The image for drawing {label} could not be read.")
    if not isinstance(answer, dict) or answer.get("shows_wall") is not True or answer.get("top") != "partial":
        return fail(f"Gemini could not identify the solid wall portion on drawing {label}.")

    # Use printed dimensions only when their text is also present inside this drawing crop.
    quoted = " ".join(str(answer.get("dimension") or "").split())
    dims = [dim for row in lines if (centre := _centre(row["box"])) and
            crop[0] <= centre[0] * image_ratio <= crop[2] and crop[1] <= centre[1] * image_ratio <= crop[3]
            and (dim := _dimension(row["text"])) and dim[0] == quoted]
    confidence = answer.get("confidence")
    if dims and 0 < dims[0][1] <= NO_STOREY_LIMIT_FT and type(confidence) in (int, float) and MIN_CONFIDENCE <= confidence <= 1:
        if scale:
            measured, _ = _checked_measure(answer, crop[3] - crop[1], image_dpi, scale, low_wall=True)
            if measured is None or abs(measured["height_ft"] - dims[0][1]) > max(.25, dims[0][1] * .15):
                return fail(f"The dimension and measured endpoints on {label} disagree. Check the drawing or type the height.")
        variant = {"top": "partial", "height_ft": dims[0][1], "method": "printed", "confidence": confidence,
                   "note": f"Printed dimension {quoted} for the solid wall portion. Check both endpoints."}
    elif scale is None:
        return fail(f"Drawing {label} has no unambiguous scale or readable dimension for this wall portion.")
    else:
        variant, why = _checked_measure(answer, crop[3] - crop[1], image_dpi, scale, low_wall=True)
        if variant is None:
            return fail(f"Could not measure drawing {label}: {why}.")
    result["variants"].append({**variant, "sheet": page.sheet_number, "page": page.page_number, "label": label})
    return result


def context_stamp(context: Session, db: Session, project_id: str) -> tuple[int, int]:
    """(extractor version, count of saved pages): when either changes, a cached answer is out of date."""
    plans = [plan.id for plan in _plans(db, project_id)]
    return EXTRACTOR_VERSION, len(_page_rows(context, plans))


def record_usage(db: Session, project_id: str, sheet_id: str, user, usage: dict) -> None:
    """Book the model calls as an ai_runs row of kind section_heights (budget and cost report), like the assistant."""
    if not usage or not usage.get("calls"):
        return
    tokens_in, tokens_out = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    cost = estimate_cost("gemini", usage.get("model"), tokens_in, tokens_out)
    try:
        db.add(AiRun(project_id=project_id, sheet_id=sheet_id, kind="section_heights", status="done",
                     model=str(usage.get("model") or "")[:60], input_tokens=tokens_in, output_tokens=tokens_out,
                     cost_usd=None if cost is None else round(cost, 6), created_by=getattr(user, "id", None),
                     result={"calls": usage.get("calls"), "provider": "gemini"}))
        db.commit()
    except Exception as exc:  # noqa: BLE001 - booking the cost must never lose the answer
        db.rollback()
        log.warning("Could not record the section height AI cost (%s)", type(exc).__name__)


# ------------------------------------------------------------------ saved answers

def save_result(db: Session, sheet: Sheet, tag: str, result: dict, stamp: tuple[int, int], user_id: str | None) -> None:
    """Keep the answer for one wall type on one floor (one row per sheet and tag, updated in place)."""
    key = (tag or "").strip().upper()
    row = db.query(SectionHeightResult).filter_by(sheet_id=sheet.id, tag=key).first()
    if row is None:
        row = SectionHeightResult(sheet_id=sheet.id, tag=key)
        db.add(row)
    row.result, row.extractor_version, row.page_count, row.created_by = result, stamp[0], stamp[1], user_id
    db.commit()


def stored_rows(db: Session, project_id: str, file_id: str | None = None) -> list[SectionHeightResult]:
    """Saved answers of the project's live floors (archived floors are left out), optionally of one PDF only."""
    query = (db.query(SectionHeightResult).join(Sheet, Sheet.id == SectionHeightResult.sheet_id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)))
    if file_id:
        query = query.filter(Sheet.file_id == file_id)
    return query.order_by(Sheet.page_index, SectionHeightResult.tag).all()


def project_answer(db: Session, project_id: str, tag: str) -> SectionHeightResult | None:
    """The saved answer for this wall type on any floor of the project, the one with heights first. Wall types are
    defined once for the whole set, so an answer saved on one floor serves the others."""
    rows = [row for row in stored_rows(db, project_id)
            if row.result.get("version") == LOGIC_VERSION and tag_key(row.tag) == tag_key(tag)]
    return max(rows, key=lambda row: len(row.result.get("variants") or []), default=None)


def wall_type_answers(db: Session, project_id: str) -> dict[str, dict]:
    """Each wall type's saved height variants: {tag_key: {"tag", "variants"}} (for the wall picker and the floor list)."""
    out: dict[str, dict] = {}
    for row in stored_rows(db, project_id):
        if row.result.get("version") != LOGIC_VERSION:
            continue
        variants = row.result.get("variants") or []
        if variants and len(variants) > len(out.get(tag_key(row.tag), {}).get("variants", [])):
            out[tag_key(row.tag)] = {"tag": row.tag, "variants": variants}
    return out




# ------------------------------------------------------------------ the sections the estimator names

SECTION_LIMIT = 2  # the estimator names at most two sections of the set for one wall type


def _name_key(value: str | None) -> str:
    """A sheet name as the estimator types it: letters and digits only, so "A-501", "a 501" and "A501" are one name."""
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def named_pages(db: Session, context: Session, project_id: str, names: list[str]) -> list[dict]:
    """The pages of the set whose sheet number or title is one of the names given (at most SECTION_LIMIT)."""
    keys = [key for key in (_name_key(name) for name in names) if len(key) >= 3]
    plans = [plan.id for plan in _plans(db, project_id)]
    out = []
    for page in _page_rows(context, plans):
        printed = {_name_key(page.sheet_number), _name_key(page.title)}
        if any(key == found or key in found for key in keys for found in printed if found):
            out.append({"page": page, "score": 0, "reason": "named by the estimator", "lines": _lines(context, page.id),
                        "has_tag": False})
        if len(out) == SECTION_LIMIT:
            break
    return out


def find_named_sections(db: Session, context: Session, project_id: str, sheet: Sheet, tag: str, names: list[str], *,
                        ask: Ask | None = default_ask, load_image=None, points: dict | None = None) -> dict:
    """The height of wall type `tag` measured on the sections the estimator named, one measurement per named section.
    Each height comes with its accuracy and a one-line statement; the measured variants are saved like the others, so
    the chatbot reads them with the rest of the project's wall heights."""
    tag = (tag or "").strip()
    load_image = load_image or _open_page_image
    usage = {"model": "", "input_tokens": 0, "output_tokens": 0, "calls": 0}
    warnings: list[str] = []
    statements: list[str] = []
    result = {"tag": tag, "variants": [], "usage": usage, "warnings": warnings, "pages": [], "version": LOGIC_VERSION,
              "statements": statements, "sections": list(names)}
    if not tag:
        warnings.append("No wall type was given.")
        return result
    points = {_name_key(name): point for name, point in (points or {}).items()}
    items = named_pages(db, context, project_id, names)
    if not items:
        warnings.append("No sheet of this set has one of those names. Type the name as it is printed, such as A-501.")
        return result
    plans = [plan.id for plan in _plans(db, project_id)]
    limits = wall_limits(db, context, plans, sheet, tag)
    found: list[dict] = []
    for item in items:
        page = item["page"]
        label = f"{page.sheet_number or 'page'} (page {page.page_number})"
        result["pages"].append({"sheet": page.sheet_number, "page": page.page_number, "reason": item["reason"]})
        if ask is None:
            warnings.append(f"{label}: the model was not used, so nothing was measured")
            continue
        point = (points or {}).get(_name_key(page.sheet_number))  # keys are sheet names as _name_key makes them
        item = {**item, "point": point} if point else item
        measured = _believable(measure_page(item, tag, ask, load_image, usage, warnings, label), limits, warnings, label)
        for variant in measured:
            found.append({**variant, "sheet": page.sheet_number, "page": page.page_number})
            statements.append(f"{tag} on {label}: {feet_inches(variant['height_ft'])} to the "
                              f"{TOP_WORDS.get(variant['top'], variant['top']).lower()}, accuracy "
                              f"{round(variant['confidence'] * 100)}%.")
        if not measured:
            statements.append(f"{tag} on {label}: no height could be measured here.")
    if not found and ask is not None:
        warnings.insert(0, f"No height could be measured for {tag} on the named sections.")
    _adopt_tops(found)
    result["variants"] = _merge(found)
    return result
