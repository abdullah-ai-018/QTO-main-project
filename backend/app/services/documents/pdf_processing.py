"""Turn an uploaded PDF into sheets: page images, thumbnails, sheet number/title and scale guesses."""

import json
import logging
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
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


def page_text(page: "fitz.Page") -> str:
    """All text on a page, one line per PDF text line, with garbled spans repaired span by span."""
    lines = []
    for block in page.get_text("dict", flags=TEXT_FLAGS).get("blocks", []):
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


def guess_sheet_info(page: "fitz.Page") -> tuple[str, str]:
    """Look in the title block (bottom-right) for the biggest sheet-number-like text and a title."""
    w, h = page.rect.width, page.rect.height  # visible (rotated) size
    rot = page.rotation_matrix  # text coordinates are unrotated; map them to the visible sheet
    spans = []
    for block in page.get_text("dict", flags=TEXT_FLAGS).get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                t = fix_text(span["text"], inline=True).strip()
                if not t:
                    continue
                r = fitz.Rect(span["bbox"]) * rot if page.rotation else fitz.Rect(span["bbox"])
                x0, y0 = r.x0, r.y0
                if x0 > w * 0.6 and y0 > h * 0.6:
                    spans.append((span["size"], t, x0, y0))
    spans.sort(key=lambda s: -s[0])
    number = next((t for _, t, _, _ in spans if SHEET_NUMBER.match(t)), "") or joined_sheet_number(spans)
    texts = [t for _, t, _, _ in spans if t != number and len(t) > 4 and re.search(r"[A-Za-z]{3}", t)
             and not SHEET_NUMBER.match(t)]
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
            if doc.needs_pass or doc.is_encrypted:
                return 0, "This PDF is password protected. Remove the password and upload it again."
            if doc.page_count < 1:
                return 0, "This PDF has no pages."
            if doc.page_count > settings.max_pdf_pages:
                return doc.page_count, f"This PDF has {doc.page_count} pages; the limit is {settings.max_pdf_pages}. Split it and upload the parts."
            doc.load_page(0)  # a damaged page tree fails here, not in the middle of processing
            return doc.page_count, ""
    except Exception:  # noqa: BLE001 - any parse failure means the file is not a usable PDF
        return 0, "This file could not be read as a PDF. It may be damaged."


RENDER_BATCH = 8  # pages rendered together, then saved one by one so the progress still moves page by page
RENDER_PROCS = max(1, min(4, os.cpu_count() or 1))


def _prerender(path: str, jobs: list[dict]) -> dict[int, tuple[int, int, float]]:
    """Render pages in several processes at once (a big plan set takes minutes one page at a time). Any trouble
    returns less, and the caller renders what is missing itself."""
    if len(jobs) < 2 or RENDER_PROCS < 2:
        return {}
    chunks = [jobs[k::RENDER_PROCS] for k in range(RENDER_PROCS)]

    def run(chunk: list[dict]) -> dict:
        if not chunk:
            return {}
        try:
            done = subprocess.run([sys.executable, "-m", "app.services.documents.render_worker", path, json.dumps(chunk)],
                                  capture_output=True, text=True, timeout=900)
            return json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else {}
        except (OSError, subprocess.SubprocessError, ValueError):
            log.warning("A parallel page render failed; those pages are rendered one by one")
            return {}

    merged: dict[int, tuple[int, int, float]] = {}
    with ThreadPoolExecutor(RENDER_PROCS) as pool:
        for part in pool.map(run, chunks):
            merged.update({int(k): (v[0], v[1], v[2]) for k, v in part.items()})
    return merged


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


def _save_rendered_context(db, page: fitz.Page, sheet: Sheet, ocr_words: list[dict] | None) -> bool:
    sheet_id, file_id = sheet.id, sheet.file_id
    try:
        from app.core.context_db import ContextSessionLocal
        from app.services.context.extract import extract_page_context, page_context_metadata
        from app.services.context.models import ContextPage
        from app.services.context.store import save_page_context

        try:
            payload = extract_page_context(page, sheet, ocr_words=ocr_words, allow_ocr=False)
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


def _add_page(db, f: PlanFile, page: "fitz.Page", i: int, out_dir: str, start_order: int, planned: dict, rendered: dict,
              capture_context: bool) -> bool:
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
    if i in rendered and os.path.isfile(img) and os.path.isfile(thumb):
        width, height, dpi = rendered[i]
    else:
        width, height, dpi = _render(page, img, settings.max_render_px, settings.render_dpi, thumb)

    number, title = guess_sheet_info(page)
    text = page_text(page)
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
    return _save_rendered_context(db, page, sheet, words) if capture_context else False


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
            capture_context = _start_context_capture(db, f, doc)
            planned: dict[int, str] = {}
            rendered: dict[int, tuple[int, int, float]] = {}
            ahead = None  # the next batch, being rendered in other processes while this one is saved

            def batch_jobs(start: int) -> tuple[dict[int, str], list[dict]]:
                have = {x for (x,) in db.query(Sheet.page_index).filter(Sheet.file_id == file_id)}
                chosen = {k: uid() for k in range(start, min(start + RENDER_BATCH, doc.page_count)) if k not in have}
                return chosen, [{"index": k, "image": os.path.join(out_dir, f"{sid}.png"),
                                 "thumb": os.path.join(out_dir, f"{sid}_thumb.png"),
                                 "max_px": settings.max_render_px, "dpi": settings.render_dpi} for k, sid in chosen.items()]

            with ThreadPoolExecutor(1) as renderer:
                for i in range(doc.page_count):
                    if i % RENDER_BATCH == 0:
                        if ahead is None:
                            planned, jobs = batch_jobs(i)
                            rendered = _prerender(f.path, jobs)
                        else:
                            planned, waiting = ahead
                            rendered = waiting.result()
                        ahead = None
                        if i + RENDER_BATCH < doc.page_count:
                            later, jobs = batch_jobs(i + RENDER_BATCH)
                            ahead = (later, renderer.submit(_prerender, f.path, jobs))
                    f = db.query(PlanFile).filter_by(id=file_id).populate_existing().with_for_update().one_or_none()
                    if f is None:  # the file was deleted while it was being processed
                        return
                    try:
                        capture_context = _add_page(db, f, doc[i], i, out_dir, start_order, planned, rendered, capture_context)
                    except Exception:  # noqa: BLE001 - one damaged page must not lose the other pages
                        db.rollback()
                        log.exception("Page %s of %s could not be processed", i + 1, file_id)
                        unreadable.append(i + 1)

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
