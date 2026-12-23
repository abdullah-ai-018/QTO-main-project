"""Words the PDF's text layer does not hold, read by OCR and put on the page for flooring's readers.

CAD drawings often draw their text as lines (SHX fonts) or as pictures, so room names, numbers and finish codes are not
in the text layer. The shared OCR reads the sheet image (cached per image), and every word the PDF's own text does not
already cover is written onto the OPEN page as invisible text. `page_lines` and `page.get_text("words")` then return it
at the place it is drawn, so the existing readers need no change. The document is never saved, and no drawing is added
or changed. The PDF's own text always wins over OCR."""

import logging

import fitz
from celery.exceptions import SoftTimeLimitExceeded

from app.core.config import settings
from app.services.documents.ocr import ocr_enabled, sheet_ocr, split_glued_title

log = logging.getLogger(__name__)

MIN_SCORE = 0.75       # below this a reading of stroked text is too often wrong to name a room by
MIN_SCORE_ONE = 0.9    # a single character is most often a stray line read as a letter
COVERED = 0.3          # share of an OCR word's box under PDF words from which the PDF already says it
FONT = "helv"
_PLAIN = str.maketrans({"\u2018": "'", "\u2019": "'", "\u2032": "'", "\u201c": '"', "\u201d": '"', "\u2033": '"',
                        "\u2013": "-", "\u2014": "-", "\u2212": "-"})


def add_ocr_text(page: fitz.Page, image_path: str, sheet_dpi: int) -> tuple[int, str]:
    """Add the OCR words of the sheet image that the page's text is missing. Returns (words added, note or "").

    `image_path` is the sheet's rendered image and `sheet_dpi` the dpi it was rendered at. Never raises for a page OCR
    cannot read (only the worker's own task time limit is passed on)."""
    try:
        read = sheet_ocr(image_path, run=True, timeout_s=settings.ocr_page_timeout_s)
        if read is None:
            why = "OCR is turned off on this server" if not ocr_enabled() else "the sheet image could not be read"
            return 0, _missing(why)
        added = _write(page, _missing_text(page, read, sheet_dpi), sheet_dpi)
    except SoftTimeLimitExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 - OCR only adds to the takeoff; its failure must not stop it
        log.warning("Flooring OCR failed (%s: %s)", type(exc).__name__, exc)
        return 0, _missing(getattr(exc, "reason", "") or "the OCR engine stopped with an error")
    if not added:
        return 0, ""
    return added, (f"OCR read {added} word{'s' if added != 1 else ''} that the PDF does not hold as text (drawn as lines "
                   "or pictures). Check the room names, numbers and finish codes read from them.")


def _missing(why: str) -> str:
    return (f"This page was not read by OCR ({why.rstrip('.')}). Room names or finish codes drawn as lines or pictures "
            "may be missed.")


def _missing_text(page: fitz.Page, read: list[dict], sheet_dpi: int) -> list[tuple[str, fitz.Rect]]:
    """[(text, box as displayed, in PDF points)] of what OCR read and the PDF's text does not cover."""
    turn = page.rotation_matrix
    have = []
    for w in page.get_text("words"):
        if w[4].strip("\ufffd "):  # a glyph with no meaning says nothing: OCR may read it
            box = fitz.Rect(w[:4]) * turn
            box.normalize()
            have.append((box, _key(w[4])))
    out = []
    for word in sorted(read, key=lambda w: -(w.get("score") or 1.0)):
        text = " ".join(split_glued_title(str(word.get("text", ""))).translate(_PLAIN).split())
        text = text.encode("latin-1", "ignore").decode("latin-1").strip()
        score = word.get("score")
        letters = sum(c.isalnum() for c in text)
        if not letters or (score is not None and score < (MIN_SCORE_ONE if letters == 1 else MIN_SCORE)):
            continue
        box = fitz.Rect(word["box"]) * (72 / sheet_dpi)
        if box.width <= 0 or box.height <= 0:
            continue
        kept = _uncovered(text, box, have)
        out += kept
        have += [(part, _key(piece)) for piece, part in kept]  # two readings of one place are added once
    return out


def _key(text: str) -> str:
    return "".join(c for c in text.upper() if c.isalnum())


def _uncovered(text: str, box: fitz.Rect, have: list) -> list[tuple[str, fitz.Rect]]:
    """The runs of an OCR line's words that no known word covers. A word is placed in the line's box by its share of the
    characters, as `ocr.as_points` does."""
    upright = len(text) > 2 and box.height > box.width * 1.5  # text running up the sheet
    start_of, length = (box.y0, box.height) if upright else (box.x0, box.width)
    words, pos = [], 0
    for word in text.split():
        start = text.index(word, pos)
        pos = start + len(word)
        a, b = start / len(text), pos / len(text)
        if upright:  # read from the bottom up
            part = fitz.Rect(box.x0, start_of + length * (1 - b), box.x1, start_of + length * (1 - a))
        else:
            part = fitz.Rect(start_of + length * a, box.y0, start_of + length * b, box.y1)
        words.append((word, start, pos, part))
    runs, run = [], []
    for word, start, end, part in words:
        if _covered(word, part, have):
            if run:
                runs.append(run)
            run = []
        else:
            run.append((start, end, part))
    if run:
        runs.append(run)
    out = []
    for run in runs:
        rect = fitz.Rect(run[0][2])
        for _, _, part in run[1:]:
            rect |= part
        piece = text[run[0][0]:run[-1][1]]
        if _key(piece):
            out.append((piece, rect))
    return out


def _covered(word: str, part: fitz.Rect, have: list) -> bool:
    key, area, under = _key(word), part.get_area(), 0.0
    near = part + (-part.height, -part.height / 2, part.height, part.height / 2)
    for box, known in have:
        if not box.intersects(near):
            continue
        if key and key == known:  # the same word right beside it: the two boxes are only placed a little differently
            return True
        under += (box & part).get_area()
    return under >= COVERED * area


def _letter_box() -> tuple[float, float]:
    """How far above and below its baseline a letter's box is read back, per point of size. Measured, not assumed:
    MuPDF has a global setting, which some libraries switch on, that changes it."""
    with fitz.open() as probe:
        page = probe.new_page(width=300, height=300)
        page.insert_text((50, 100), "Hg", fontname=FONT, fontsize=100)
        box = page.get_text("dict")["blocks"][0]["lines"][0]["spans"][0]["bbox"]
    return (100 - box[1]) / 100, (box[3] - 100) / 100


def _write(page: fitz.Page, pieces: list[tuple[str, fitz.Rect]], sheet_dpi: int) -> int:
    """Write the pieces as invisible text, each filling its box as the page is displayed. Returns the words written."""
    if not pieces:
        return 0
    above, below = _letter_box()
    tall = above + below
    back = page.derotation_matrix
    shape = page.new_shape()
    count = 0
    for text, box in pieces:
        upright = len(text) > 2 and box.height > box.width * 1.5
        along, across = (box.height, box.width) if upright else (box.width, box.height)
        size = across / tall
        natural = fitz.get_text_length(text, fontname=FONT, fontsize=size)
        if size <= 0 or natural <= 0:
            continue
        # The baseline's start as displayed, then in the page's own (unrotated) coordinates.
        drop = below * size
        shown = fitz.Point(box.x1 - drop, box.y1) if upright else fitz.Point(box.x0, box.y1 - drop)
        at = shown * back
        angle = (page.rotation + (90 if upright else 0)) % 360
        stretch = along / natural
        scale = fitz.Matrix(stretch, 1) if angle in (0, 180) else fitz.Matrix(1, stretch)
        shape.insert_text(at, text, fontname=FONT, fontsize=size, rotate=angle, render_mode=3, morph=(at, scale))
        count += len(text.split())
    shape.commit()
    return count
