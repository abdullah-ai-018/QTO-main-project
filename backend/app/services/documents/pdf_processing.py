"""Turn an uploaded PDF into sheets: page images, thumbnails, sheet number/title and scale guesses."""

import logging
import os
import re
from collections import Counter
from fractions import Fraction

import fitz  # PyMuPDF

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import PlanFile, Sheet, uid
from app.services.documents.ocr import sheet_ocr, title_block_info

log = logging.getLogger(__name__)
THUMB_PX = 400

# 1/8" = 1'-0"   3/16"=1'-0"   1 1/2" = 1'-0"   1" = 1'
ARCH_SCALE = re.compile(
    r"(\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)\s*(?:\"|”|''|in\b)\s*=\s*1\s*(?:'|’|ft\b)\s*(?:-?\s*0\s*(?:\"|”)?)?",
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
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            lines.append("".join(fix_text(sp["text"], inline=True) for sp in line.get("spans", [])))
    return "\n".join(lines)


def _to_inches(text: str) -> float:
    text = text.strip()
    if " " in text:
        whole, frac = text.split()
        return float(int(whole) + Fraction(frac))
    return float(Fraction(text)) if "/" in text else float(text)


def detect_scale(text: str) -> tuple[str, float] | None:
    """Return (label, paper inches per real foot) for the most common scale on the page."""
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
        found.append((f"1\" = {feet}'", 1 / feet))
    if not found:
        return None
    return Counter(found).most_common(1)[0][0]


def guess_sheet_info(page: "fitz.Page") -> tuple[str, str]:
    """Look in the title block (bottom-right) for the biggest sheet-number-like text and a title."""
    w, h = page.rect.width, page.rect.height  # visible (rotated) size
    rot = page.rotation_matrix  # text coordinates are unrotated; map them to the visible sheet
    spans = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                t = fix_text(span["text"], inline=True).strip()
                if not t:
                    continue
                r = fitz.Rect(span["bbox"]) * rot if page.rotation else fitz.Rect(span["bbox"])
                x0, y0 = r.x0, r.y0
                if x0 > w * 0.6 and y0 > h * 0.6:
                    spans.append((span["size"], t))
    spans.sort(key=lambda s: -s[0])
    number = next((t for _, t in spans if SHEET_NUMBER.match(t)), "")
    texts = [t for _, t in spans if t != number and len(t) > 4 and re.search(r"[A-Za-z]{3}", t)
             and not SHEET_NUMBER.match(t)]
    # Prefer text that reads like a drawing title over the (often larger) project name.
    title = next((t for t in texts if TITLE_WORDS.search(t)), texts[0] if texts else "")
    return number[:50], title[:255]


def is_scanned(page: "fitz.Page", text: str | None = None) -> bool:
    """A page with images but (almost) no text and no vector drawings is a scan."""
    text = page_text(page) if text is None else text
    return len(text.strip()) < 20 and not page.get_drawings() and bool(page.get_images())


def _render(page: "fitz.Page", out_path: str, max_px: int, dpi: float) -> tuple[int, int, float]:
    pw, ph = page.rect.width, page.rect.height
    zoom = dpi / 72
    if max(pw, ph) * zoom > max_px:
        zoom = max_px / max(pw, ph)
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    pix.save(out_path)
    return pix.width, pix.height, zoom * 72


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
        start_order = db.query(Sheet).filter(Sheet.project_id == f.project_id).count()

        with fitz.open(f.path) as doc:
            f.page_count = doc.page_count
            db.commit()
            for i, page in enumerate(doc):
                sid = uid()
                img = os.path.join(out_dir, f"{sid}.png")
                thumb = os.path.join(out_dir, f"{sid}_thumb.png")
                width, height, dpi = _render(page, img, settings.max_render_px, settings.render_dpi)
                _render(page, thumb, THUMB_PX, 1000)

                number, title = guess_sheet_info(page)
                text = page_text(page)
                if is_scanned(page, text):
                    # No text layer: read the sheet image with OCR (cached for wall tags and room names later).
                    try:
                        words = sheet_ocr(img)
                        if words:
                            o_num, o_title, text = title_block_info(words, width, height)
                            number, title = number or o_num, title or o_title
                    except Exception:  # noqa: BLE001 - OCR is a nice-to-have; never fail the upload on it
                        log.exception("OCR failed on page %s of %s", i + 1, f.filename)
                scale = detect_scale(text)
                db.add(Sheet(
                    id=sid,
                    project_id=f.project_id,
                    file_id=f.id,
                    page_index=i,
                    number=number or f"Page {i + 1}",
                    title=title,
                    image_path=img,
                    thumb_path=thumb,
                    width=width,
                    height=height,
                    dpi=dpi,
                    scale_text=scale[0] if scale else None,
                    pixels_per_foot=dpi * scale[1] if scale else None,
                    scale_source="detected" if scale else "none",
                    sort_order=start_order + i,
                ))
                f.pages_done = i + 1
                db.commit()

        f.status = "ready"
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
