"""Find text on sheets: wall tags, notes, room names, details.

Each sheet's text lines are in sheet-image pixels. The lines saved when the PDF was processed (the context
database) answer a search at once. A sheet that is not saved there is read from its PDF text layer (garbled fonts
repaired), or from the OCR cache on a scan, and cached next to the sheet image. A search never runs OCR.
"""

import json
import logging
import os
import uuid

import fitz
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.services.documents.ocr import sheet_ocr
from app.services.documents.pdf_processing import PageRead, fix_text, page_dict

log = logging.getLogger(__name__)
MAX_HITS = 300


def _cache_path(image_path: str) -> str:
    return os.path.splitext(image_path)[0] + "_text.json"


def page_lines(page: "fitz.Page | PageRead", dpi: float) -> list[dict]:
    """[{text, box: [x0, y0, x1, y1]}] per PDF text line, in the sheet image's pixels (as seen on screen)."""
    m = page.rotation_matrix * fitz.Matrix(dpi / 72, dpi / 72)
    out = []
    # page_dict uses the text flags without pictures (decoding them doubles the time on a drawing sheet) and decodes
    # shifted fonts exactly as the upload's saved text does.
    # A PageRead holds the same blocks already: the page is not read again.
    for block in page.blocks if isinstance(page, PageRead) else page_dict(page).get("blocks", []):
        for line in block.get("lines", []):
            text = "".join(fix_text(sp["text"], inline=True) for sp in line.get("spans", [])).strip()
            if text:
                r = fitz.Rect(line["bbox"]) * m
                out.append({"text": text, "box": [round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)]})
    return out


def saved_lines(sheet_ids: list[str]) -> dict[str, list[dict]]:
    """{sheet id: lines} saved by upload processing, in the same sheet-image pixels. Empty when the context database
    is not configured or cannot be read; a sheet with no saved lines is left out."""
    from app.core.context_db import ContextSessionLocal, init_context_database
    from app.services.context.models import ContextText

    try:
        if not sheet_ids or not init_context_database():
            return {}
        with ContextSessionLocal() as context:
            rows = context.execute(select(ContextText.page_id, ContextText.text, ContextText.box)
                                   .where(ContextText.page_id.in_(sheet_ids),
                                          ContextText.kind.notin_(("word", "table_row")))
                                   .order_by(ContextText.page_id, ContextText.position))
            found: dict[str, list[dict]] = {}
            for page_id, text, box in rows:
                if box:
                    found.setdefault(page_id, []).append({"text": text, "box": box})
            return found
    except SQLAlchemyError as exc:
        log.warning("Search could not read the saved page text (%s)", type(exc).__name__)
        return {}


def sheet_lines(sheet, pdf_path: str, doc_cache: dict) -> list[dict]:
    path = _cache_path(sheet.image_path)
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    if pdf_path not in doc_cache:
        doc_cache[pdf_path] = fitz.open(pdf_path)
    lines = page_lines(doc_cache[pdf_path][sheet.page_index], sheet.dpi)
    if not lines:  # a scan: use the words OCR read at upload (never run OCR inside a search)
        lines = [{"text": w["text"], "box": w["box"]} for w in sheet_ocr(sheet.image_path, run=False) or []]
        if not lines:
            return []  # OCR may still be running; don't cache an empty answer
    # The cache is only a speed-up. Two searches at once each write their own temporary file, so neither can move
    # the other's file away (that failed the second search), and a failed write never fails the search.
    tmp = f"{path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "w") as fh:
            json.dump(lines, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return lines


def search_sheets(sheets: list, paths: dict[str, str], query: str) -> list[dict]:
    """Case-insensitive match of the query inside each text line (spaces collapsed). Hits in sheet order."""
    q = " ".join(query.lower().split())
    hits, docs = [], {}
    saved = saved_lines([s.id for s in sheets])
    try:
        for s in sheets:
            for ln in saved.get(s.id) or sheet_lines(s, paths[s.file_id], docs):
                if q in " ".join(ln["text"].lower().split()):
                    hits.append({"sheet_id": s.id, "number": s.number, "title": s.title, **ln})
                    if len(hits) >= MAX_HITS:
                        return hits
    finally:
        for d in docs.values():
            d.close()
    return hits
