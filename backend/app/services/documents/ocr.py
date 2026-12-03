"""Read text on scanned sheets with PaddleOCR (PP-OCRv5, Apache-2.0).

Vector PDFs carry their own text layer; scans do not, so without OCR a scanned sheet has no
sheet number, no scale, no wall tags and no room names. We OCR the rendered sheet image in
overlapping tiles (small plan text survives; PaddleOCR would otherwise shrink a big sheet to
4000 px), merge the tiles, and cache the words next to the sheet image.

Words are [x, y, text] in sheet-image pixels (centre of the text box), the same shape that
page_words() returns for vector sheets, so wall tags and room names work the same way.
"""

import json
import logging
import os
import threading
import time
from contextlib import contextmanager

import numpy as np

from app.core.config import settings

log = logging.getLogger(__name__)

TILE = 2000
OVERLAP = 240
MIN_SCORE = 0.6
CORNER = (0.6, 0.6)  # the title block corner: the part of the sheet right of 60% and below 60%
CORNER_MAX_SIDE = 1600  # the corner is small and its text is big, so it is read at a lower size than a whole sheet

_engine = None
_lock = threading.Lock()
_limit = threading.local()
OCR_ENGINES = ("paddle", "ocria", "auto")
_warned_engines: set[str] = set()


class OcrTimeout(RuntimeError):
    """OCR on one page used up its time; the words read so far are not kept (a half-read page misleads)."""


def ocr_enabled() -> bool:
    return settings.ocr_enabled


@contextmanager
def time_limit(seconds: float | None):
    """Stop OCR on this thread between tiles once `seconds` have passed (a tile in progress is allowed to finish)."""
    before = getattr(_limit, "deadline", None)
    _limit.deadline = time.monotonic() + seconds if seconds and seconds > 0 else None
    try:
        yield
    finally:
        _limit.deadline = before


def _check_time() -> None:
    deadline = getattr(_limit, "deadline", None)
    if deadline is not None and time.monotonic() > deadline:
        raise OcrTimeout("OCR ran out of time on this page")


def _get_engine():
    global _engine
    with _lock:
        if _engine is None:
            from paddleocr import PaddleOCR

            # MKL-DNN crashes PaddlePaddle on ARM (Apple silicon Docker); the plain CPU path is stable.
            _engine = PaddleOCR(
                use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
                text_detection_model_name="PP-OCRv5_mobile_det", text_recognition_model_name="PP-OCRv5_mobile_rec",
                enable_mkldnn=False, cpu_threads=settings.ocr_threads,
            )
        return _engine


def _tiles(w: int, h: int):
    step = TILE - OVERLAP
    for y in range(0, max(1, h - OVERLAP), step):
        for x in range(0, max(1, w - OVERLAP), step):
            yield x, y, min(w, x + TILE), min(h, y + TILE)


def ocr_engine_name() -> str:
    """The engine chosen by OCR_ENGINE: paddle, ocria or auto. An unknown value means paddle (with one warning)."""
    name = str(settings.ocr_engine or "paddle").strip().lower()
    if name not in OCR_ENGINES:
        if name not in _warned_engines:
            _warned_engines.add(name)
            log.warning("OCR_ENGINE=%r is not one of %s; using paddle", name, ", ".join(OCR_ENGINES))
        return "paddle"
    return name


def last_engine() -> str | None:
    """The engine that read the last sheet on this thread ("paddle" or "ocria"), or None."""
    return getattr(_limit, "engine", None)


def ocr_image(img: np.ndarray) -> list[dict]:
    """img: RGB uint8. Returns [{text, score, box: [x0, y0, x1, y1]}] in image px.

    Engine chosen by OCR_ENGINE. ocria and auto read the whole image with OCRia-nano-1 first; PaddleOCR reads it when
    OCRia is not ready (auto, or ocria with a warning), raises, or finds no text. A time limit still stops the page.
    """
    engine = ocr_engine_name()
    _limit.engine = None
    if engine == "paddle":
        return paddle_image(img)
    from app.services.documents import ocria

    try:
        _check_time()
        words = ocria.ocr_image(img)
        if words:
            _limit.engine = "ocria"
            return words
        log.warning("OCRia-nano-1 found no text on this sheet; PaddleOCR reads it instead")
    except OcrTimeout:
        raise
    except ocria.OcriaUnavailable as exc:
        (log.warning if engine == "ocria" else log.info)("OCRia-nano-1 is not ready (%s); using PaddleOCR", exc)
    except Exception as exc:  # noqa: BLE001 - OCRia is optional; PaddleOCR always gets the page
        log.warning("OCRia-nano-1 failed (%s); using PaddleOCR", exc)
    return paddle_image(img)


def paddle_image(img: np.ndarray) -> list[dict]:
    """PaddleOCR on the image in overlapping tiles. img: RGB uint8. Returns [{text, score, box}] in image px."""
    _limit.engine = "paddle"
    if img.ndim == 2:
        img = np.stack([img] * 3, axis=-1)
    h, w = img.shape[:2]
    engine = _get_engine()
    found: list[dict] = []
    for x0, y0, x1, y1 in _tiles(w, h):
        _check_time()
        tile = img[y0:y1, x0:x1]
        if tile.size == 0 or tile.min() > 245:  # blank paper
            continue
        # Same input size every time: PaddlePaddle keeps a cache per input shape, so ragged edge
        # tiles would grow memory page after page. Pad with white paper instead.
        if tile.shape[0] != TILE or tile.shape[1] != TILE:
            padded = np.full((TILE, TILE, 3), 255, np.uint8)
            padded[: tile.shape[0], : tile.shape[1]] = tile
            tile = padded
        tile = np.ascontiguousarray(tile)
        with _lock:  # one inference at a time per process
            res = engine.predict(tile)
        if not res:
            continue
        r = res[0]
        for text, score, box in zip(r["rec_texts"], r["rec_scores"], r["rec_boxes"]):
            text = str(text).strip()
            if not text or float(score) < MIN_SCORE:
                continue
            bx = [float(box[0]) + x0, float(box[1]) + y0, float(box[2]) + x0, float(box[3]) + y0]
            found.append({"text": text, "score": round(float(score), 3), "box": [round(v, 1) for v in bx]})
    return _dedupe(found)


def ocr_scaled(img: np.ndarray, max_side: int | None = None, timeout_s: float | None = None) -> list[dict]:
    """OCR a copy of the image shrunk to `max_side` on its long side; the boxes come back in the ORIGINAL pixels.

    A 150 dpi plan sheet is about 5400 x 3600 px and takes minutes on a CPU. Plan text survives a shrink to about
    half (a 3/32 in note is still 7 px), so the sheet is read at max_side and the boxes are scaled back, which keeps
    every consumer (wall tags, search, the context store) working in sheet-image pixels.
    """
    h, w = img.shape[:2]
    scale = min(1.0, max_side / max(w, h)) if max_side and max_side > 0 else 1.0
    if scale < 1.0:
        import cv2

        img = cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    with time_limit(timeout_s):
        words = ocr_image(img)
    if scale < 1.0:
        words = [{**word, "box": [round(v / scale, 1) for v in word["box"]]} for word in words]
    return words


def corner_ocr(img: np.ndarray, timeout_s: float | None = None) -> list[dict]:
    """OCR only the title block corner (bottom right) of a sheet: small and quick. Boxes are in sheet pixels."""
    h, w = img.shape[:2]
    x0, y0 = int(w * CORNER[0]), int(h * CORNER[1])
    words = ocr_scaled(np.ascontiguousarray(img[y0:, x0:]), CORNER_MAX_SIDE, timeout_s)
    return [{**word, "box": [word["box"][0] + x0, word["box"][1] + y0, word["box"][2] + x0, word["box"][3] + y0]}
            for word in words]


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])  # noqa: E731
    return inter / min(area(a), area(b))


def _dedupe(words: list[dict]) -> list[dict]:
    """Text in a tile overlap is read twice; keep the copy with the higher score."""
    out: list[dict] = []
    for w in sorted(words, key=lambda w: -w["score"]):
        if not any(_iou(w["box"], o["box"]) > 0.5 for o in out):
            out.append(w)
    out.sort(key=lambda w: (w["box"][1], w["box"][0]))
    return out


# ------------------------------------------------------------------ per-sheet cache

def cache_path(image_path: str) -> str:
    return os.path.splitext(image_path)[0] + "_ocr.json"


def save_cache(image_path: str, words: list[dict]) -> None:
    path = cache_path(image_path)
    tmp = f"{path}.{os.getpid()}.tmp"  # the analysis and indexing workers may read one sheet at the same time
    with open(tmp, "w") as fh:
        json.dump(words, fh)
    os.replace(tmp, path)


def reread_sheet(image_path: str, timeout_s: float | None) -> list[dict]:
    """Read the sheet again now, with a time limit. The cache file is replaced only when the new read finds words, so
    a read that finds nothing (or runs out of time) never throws away the words already saved."""
    import cv2

    img = cv2.imread(image_path, cv2.IMREAD_COLOR)
    if img is None:
        raise OSError("the sheet image is missing")
    words = ocr_scaled(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), settings.ocr_max_side_px, timeout_s)
    if words:
        save_cache(image_path, words)
    return words


def sheet_ocr(image_path: str, run: bool = True, *, retry_empty: bool = False,
              timeout_s: float | None = None) -> list[dict] | None:
    """OCR words for a sheet image, from cache or (if run) by reading it now. No time limit unless `timeout_s` is given:
    scanned pages read at upload must finish, only the optional fallback is budgeted."""
    path = cache_path(image_path)
    if os.path.exists(path):
        retry = retry_empty and run and ocr_enabled()
        try:
            with open(path) as fh:
                words = json.load(fh)
        except (OSError, ValueError):
            if not retry:
                raise
        else:
            if words or not retry:
                return words
    if not run or not ocr_enabled():
        return None
    import cv2

    img = cv2.imread(image_path, cv2.IMREAD_COLOR)
    if img is None:
        return None
    words = ocr_scaled(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), settings.ocr_max_side_px, timeout_s)
    save_cache(image_path, words)
    return words


def as_points(words: list[dict] | None) -> list[tuple[float, float, str]]:
    """OCR lines -> [(x, y, word)], like page_words() for vector sheets.

    OCR returns whole text lines ("A1 CONF 114"). Split each line into words and place every word
    at its share of the box width, by character position (fine for plan fonts, which are near
    monospace), so a tag sitting next to a room name is still found on its own.
    """
    out = []
    for w in words or []:
        x0, y0, x1, y1 = w["box"]
        text = w["text"]
        cy, n = (y0 + y1) / 2, max(1, len(text))
        pos = 0
        for word in text.split():
            start = text.index(word, pos)
            pos = start + len(word)
            cx = x0 + (x1 - x0) * (start + len(word) / 2) / n
            out.append((cx, cy, word))
    return out


def title_block_info(words: list[dict], width: int, height: int) -> tuple[str, str, str]:
    """(sheet number, title, all title-block text) from OCR words in the bottom-right corner."""
    from app.services.documents.pdf_processing import SHEET_NUMBER, TITLE_WORDS

    corner = [w for w in words if w["box"][0] > width * 0.6 and w["box"][1] > height * 0.6]
    corner.sort(key=lambda w: -(w["box"][3] - w["box"][1]))  # tallest text first
    number = next((w["text"].replace(" ", "") for w in corner if SHEET_NUMBER.match(w["text"].replace(" ", ""))), "")
    texts = [w["text"] for w in corner if len(w["text"]) > 4 and not SHEET_NUMBER.match(w["text"].replace(" ", ""))]
    title = next((t for t in texts if TITLE_WORDS.search(t)), texts[0] if texts else "")
    return number[:50], title[:255], " ".join(w["text"] for w in words)
