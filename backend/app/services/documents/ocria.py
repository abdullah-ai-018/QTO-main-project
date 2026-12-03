"""OCRia-nano-1 as an OCR engine for sheet images (LlamaIndex, run through the LiteParse package).

OCR_ENGINE=ocria or auto reads a sheet with this module first (see `ocr.ocr_image`); PaddleOCR is the fallback.

LICENCE WARNING: the OCRia-nano-1 weights are under the OCRia-nano-1 Model License (modified Open RAIL-M). Free only for
organisations under $2M gross revenue AND under $2M total funding, and not for a document parsing or OCR product that
competes with LlamaParse or LlamaCloud. Nothing in this module downloads the weights. The owner pulls them once with
`lit models pull ocria-nano` after reading and accepting that licence. Until then `ocr_image` raises OcriaUnavailable.

The package is optional and imported lazily, so the backend starts without it (requirements-ocria.txt).
Output has the same shape as PaddleOCR's: [{"text", "score", "box": [x0, y0, x1, y1]}] in sheet-image pixels.
"""

import logging
import os
import tempfile
import threading

import numpy as np

log = logging.getLogger(__name__)

MODEL_NAME = "ocria-nano"
MIN_SCORE = 0.6  # the same floor PaddleOCR words must clear (ocr.MIN_SCORE)

_engine = None
_load_lock = threading.Lock()
_parse_lock = threading.Lock()  # one parse at a time per process


class OcriaUnavailable(RuntimeError):
    """OCRia cannot run here: the liteparse package is missing, or its model weights were not pulled."""


def _get_engine():
    """The LiteParse parser set to OCRia-nano-1. Built once per process; never downloads anything."""
    global _engine
    with _load_lock:
        if _engine is None:
            try:
                from liteparse import LiteParse, models
            except ImportError as exc:
                raise OcriaUnavailable("the liteparse package is not installed (pip install -r requirements-ocria.txt)") from exc
            if not any(m.name == MODEL_NAME and m.complete for m in models.list()):
                raise OcriaUnavailable("the OCRia-nano-1 weights are not pulled (lit models pull ocria-nano, after the licence is accepted)")
            _engine = LiteParse(ocr_backend=MODEL_NAME, output_format="json", quiet=True)
            log.info("OCRia-nano-1 loaded")
        return _engine


def words_from_result(result, width: int, height: int) -> list[dict]:
    """Map LiteParse text items to sheet-image pixels.

    LiteParse reports boxes in its own page space (top-left origin, page width and height as `ParsedPage.width` and
    `height`, 72 DPI for a PDF). An image is read as one page, so the scale is the image size over the page size, which
    holds whatever DPI LiteParse used.
    """
    words: list[dict] = []
    if not result.pages:
        return words
    page = result.pages[0]
    if not page.width or not page.height:
        raise ValueError("OCRia returned a page with no size")
    sx, sy = width / page.width, height / page.height
    for item in page.text_items:
        text = (item.text or "").strip()
        if not text:
            continue
        score = 1.0 if item.confidence is None else float(item.confidence)  # native text has no score
        if score < MIN_SCORE:
            continue
        box = [item.x * sx, item.y * sy, (item.x + item.width) * sx, (item.y + item.height) * sy]
        words.append({"text": text, "score": round(score, 3), "box": [round(v, 1) for v in box]})
    words.sort(key=lambda w: (w["box"][1], w["box"][0]))
    return words


def ocr_image(img: np.ndarray) -> list[dict]:
    """OCR one whole image (RGB or grey uint8). Raises OcriaUnavailable when the engine is not ready."""
    from PIL import Image

    if img.ndim == 2:
        img = np.stack([img] * 3, axis=-1)
    h, w = img.shape[:2]
    engine = _get_engine()
    fd, path = tempfile.mkstemp(suffix=".png", prefix="ocria_")
    os.close(fd)
    try:
        Image.fromarray(np.ascontiguousarray(img[..., :3])).save(path, compress_level=1)
        with _parse_lock:
            result = engine.parse(path)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if getattr(result, "page_errors", None):
        log.warning("OCRia reported %d page error(s)", len(result.page_errors))
    return words_from_result(result, w, h)
