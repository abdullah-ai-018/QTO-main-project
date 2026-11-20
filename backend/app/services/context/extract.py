"""Extract searchable, source-grounded evidence from one rendered PDF page."""

from collections import defaultdict
import logging
import re

import fitz

from app.models import Sheet
from app.services.ai.wall_pipeline_providers import LEGEND_TAG, MATERIAL, _legend_candidates, tag_key
from app.services.documents.ocr import ocr_enabled, sheet_ocr
from app.services.documents.pdf_processing import TEXT_FLAGS, fix_text, printed_scales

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
DRAWING_NO = r"[A-Z]{1,3}\s*[-‑–—.]?\s*\d{2,4}(?:\.\d{1,3})?[A-Z]?"
REFERENCE = re.compile(
    rf"(?<!\w)(?:\b(?:(?:refer\s+to|see|on)\s+)?(?:sheet|drawing)\s+(?:no\.?\s*)?"
    rf"|\b(?:detail\s+)?\d{{1,4}}[A-Z]?\s*/\s*)(?P<sheet>{DRAWING_NO})(?![\w.-])", re.I,
)
WALL_PREFIX = re.compile(r"\b(?:wall|partition)\s+(?:type|tag)\s*[:#=]?\s*$", re.I)
WALL_CODE = re.compile(r"^WT\s*[-‑–—.]?\s*\d", re.I)
DIMENSION = re.compile(
    r"(?<![\w.])(?:\d+(?:\.\d+)?\s*['′](?:\s*-?\s*\d+(?:\s+\d+/\d+)?\s*[\"″])?"
    r"|\d+(?:\.\d+|\s+\d+/\d+|/\d+)?\s*(?:[\"″]|mm\b|cm\b|ft\b|inches?\b))(?!\w)", re.I,
)


def _box(rect: fitz.Rect, transform: fitz.Matrix) -> list[float]:
    return [round(value, 2) for value in rect * transform]


def _pdf_lines(page: fitz.Page, transform: fitz.Matrix) -> list[dict]:
    lines = []
    for block_index, block in enumerate(page.get_text("dict", flags=TEXT_FLAGS)["blocks"]):
        for line_index, line in enumerate(block.get("lines", [])):
            text = "".join(fix_text(span["text"], inline=True) for span in line["spans"]).replace("\x00", "").strip()
            if text:
                lines.append({"text": text, "box": _box(fitz.Rect(line["bbox"]), transform), "source": "pdf",
                              "block_index": block_index, "line_index": line_index})
    return lines


def _needs_ocr(page: fitz.Page, lines: list[dict]) -> bool:
    if not lines:
        return bool(page.get_contents())
    # Large embedded images may contain plan text even when the title block has a native text layer.
    image_threshold = page.rect.get_area() * 0.15
    return any((fitz.Rect(image["bbox"]) * page.rotation_matrix & page.rect).get_area() >= image_threshold
               for image in page.get_image_info())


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
        entities.extend({**base, "kind": kind, "value": match.group()}
                        for kind, pattern in (("dimension", DIMENSION), ("material", MATERIAL))
                        for match in pattern.finditer(text))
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
            target = "".join(match.group("sheet").split()).upper()
            if tag_key(target) != tag_key(sheet_number):
                references.append({**base, "kind": "printed_sheet_reference", "target_sheet_number": target,
                                   "evidence": {"text": text}})
    return entities, references


def page_context_metadata(sheet: Sheet) -> dict:
    """Page identity and output locations are available even if context extraction fails."""
    return {"page_id": sheet.id, "page_number": sheet.page_index + 1, "sheet_number": sheet.number,
            "title": sheet.title, "width": sheet.width, "height": sheet.height, "dpi": sheet.dpi,
            "image_path": sheet.image_path, "thumbnail_path": sheet.thumb_path,
            "scale": {"label": sheet.scale_text, "pixels_per_foot": sheet.pixels_per_foot,
                      "source": sheet.scale_source, "verified": sheet.scale_verified,
                      "evidence": sheet.scale_verification}}


def extract_page_context(page: fitz.Page, sheet: Sheet, *, ocr_words: list[dict] | None = None,
                         allow_ocr: bool = True) -> dict:
    """Return one page's context. All location coordinates are rendered-image pixels."""
    zoom = fitz.Matrix(sheet.dpi / 72, sheet.dpi / 72)
    transform = page.rotation_matrix * zoom
    pdf_lines = _pdf_lines(page, transform)
    status, error = "ready", None
    if _needs_ocr(page, pdf_lines):
        try:
            if ocr_words is None and allow_ocr and ocr_enabled():
                ocr_words = sheet_ocr(sheet.image_path, retry_empty=True)
            elif ocr_words is None:
                ocr_words = sheet_ocr(sheet.image_path, run=False)
        except Exception:
            log.exception("Context OCR failed for sheet %s", sheet.id)
            error = "OCR failed. Retry context indexing to extract image text."
        if not ocr_words:
            status, error = "needs_ocr", error or "No readable OCR text was available for this page."

    ocr_lines = _ocr_lines(ocr_words or [], pdf_lines)
    texts = [*pdf_lines, *ocr_lines]
    categories = _categories(sheet.title, texts)
    entities, references = _entities_and_references(sheet.number, texts, categories)
    for link in page.get_links():
        rect = link.get("from")
        if rect is None:
            continue
        # Extracted native link rectangles are already in rotated page coordinates.
        box = _box(rect, zoom)
        destination = link.get("page")
        if link["kind"] == fitz.LINK_GOTO and isinstance(destination, int) and destination >= 0:
            references.append({"kind": "pdf_page_link", "target_page_index": destination, "box": box,
                               "evidence": {"pdf_xref": link.get("xref")}})
        elif link["kind"] == fitz.LINK_URI and link.get("uri"):
            entities.append({"kind": "pdf_external_link", "value": link["uri"].replace("\x00", ""), "box": box,
                             "metadata": {"pdf_xref": link.get("xref")}})
    for annotation in page.annots() or ():
        content = (annotation.info.get("content") or "").replace("\x00", "").strip()
        if content:
            entities.append({"kind": "pdf_annotation", "value": content, "box": _box(annotation.rect, transform),
                             "metadata": {"pdf_xref": annotation.xref, "type": annotation.type[1]}})

    source = "pdf_and_ocr" if pdf_lines and ocr_lines else "pdf" if pdf_lines else "ocr" if ocr_lines else None
    return {**page_context_metadata(sheet), "text_source": source, "texts": texts, "categories": categories,
            "entities": entities, "references": references, "status": status, "error": error,
            "metadata": {"pdf_page_label": page.get_label(), "pdf_rotation": page.rotation,
                         "coordinate_space": "rendered_image_pixels"}}
