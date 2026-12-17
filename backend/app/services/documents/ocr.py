"""Read text on scanned sheets with PaddleOCR (PP-OCRv5, Apache-2.0), with OCRia-nano-1 (see ocria.py) as the second
engine for a page PaddleOCR cannot read.

Vector PDFs carry their own text layer; scans do not, so without OCR a scanned sheet has no
sheet number, no scale, no wall tags and no room names. We OCR the rendered sheet image in
overlapping tiles (small plan text survives; PaddleOCR would otherwise shrink a big sheet to
4000 px), merge the tiles, and cache the words next to the sheet image.

Words are [x, y, text] in sheet-image pixels (centre of the text box), the same shape that
page_words() returns for vector sheets, so wall tags and room names work the same way.
"""

import gc
import json
import logging
import os
import platform
import threading
import time
from contextlib import contextmanager, nullcontext

import numpy as np
from celery.exceptions import SoftTimeLimitExceeded

from app.core.config import settings
from app.services.documents import ocr_attempts

log = logging.getLogger(__name__)

TILE = 2000
OVERLAP = 240
MIN_SCORE = 0.6
CORNER = (0.6, 0.6)  # the title block corner: the part of the sheet right of 60% and below 60%
CORNER_MAX_SIDE = 1600  # the corner is small and its text is big, so it is read at a lower size than a whole sheet

_engine = None
_lock = threading.Lock()
_limit = threading.local()
PADDLE_THEN_OCRIA = "paddle_then_ocria"  # the default: PaddleOCR reads the page, OCRia-nano-1 when it fails
OCR_ENGINES = (PADDLE_THEN_OCRIA, "paddle", "ocria", "auto")
_warned_engines: set[str] = set()


class OcrTimeout(RuntimeError):
    """OCR on one page used up its time; the words read so far are not kept (a half-read page misleads)."""


class OcrFailed(RuntimeError):
    """No engine could read the page. `reason` is the plain text the estimator sees."""

    def __init__(self, reason: str, timed_out: bool = False):
        super().__init__(reason)
        self.reason, self.timed_out = reason, timed_out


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


def _seconds_left() -> float | None:
    deadline = getattr(_limit, "deadline", None)
    return None if deadline is None else deadline - time.monotonic()


@contextmanager
def _paddle_budget(seconds: float):
    """PaddleOCR's share of the page: its own budget, never past the page's limit (which stays in place for OCRia)."""
    left = _seconds_left()
    share = seconds if seconds and seconds > 0 else None
    if left is not None:
        share = max(0.0, left) if share is None else min(share, max(0.0, left))
    with time_limit(share) if share is not None else nullcontext():
        if share is not None and share <= 0:
            raise OcrTimeout("OCR ran out of time on this page")
        yield


def mkldnn_supported() -> bool:
    return platform.machine().lower() in ("x86_64", "amd64")


def _get_engine():
    global _engine
    with _lock:
        if _engine is None:
            from paddleocr import PaddleOCR

            # MKL-DNN reads a dense sheet several times faster on Intel and AMD (a 2000 px tile: about 2 minutes against
            # more than 7 on a laptop CPU). It crashes PaddlePaddle on ARM (Apple silicon Docker), so it stays off there.
            _engine = PaddleOCR(
                use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
                text_detection_model_name="PP-OCRv5_mobile_det", text_recognition_model_name="PP-OCRv5_mobile_rec",
                enable_mkldnn=mkldnn_supported(), cpu_threads=settings.ocr_threads,
            )
        return _engine


def _tiles(w: int, h: int):
    step = TILE - OVERLAP
    for y in range(0, max(1, h - OVERLAP), step):
        for x in range(0, max(1, w - OVERLAP), step):
            yield x, y, min(w, x + TILE), min(h, y + TILE)


def ocr_engine_name() -> str:
    """The engine order chosen by OCR_ENGINE: paddle_then_ocria (default), paddle, ocria or auto. An unknown value means
    the default (with one warning)."""
    name = str(settings.ocr_engine or PADDLE_THEN_OCRIA).strip().lower().replace(" ", "_").replace("-", "_")
    if name not in OCR_ENGINES:
        if name not in _warned_engines:
            _warned_engines.add(name)
            log.warning("OCR_ENGINE=%r is not one of %s; using %s", settings.ocr_engine, ", ".join(OCR_ENGINES),
                        PADDLE_THEN_OCRIA)
        return PADDLE_THEN_OCRIA
    return name


def first_engine() -> str:
    """The engine that gets a page first."""
    return "ocria" if ocr_engine_name() in ("ocria", "auto") else "paddle"


def second_engine_budget_s() -> int:
    """Extra seconds one page may take for OCRia after PaddleOCR used up the page's own time limit."""
    return settings.ocr_ocria_timeout_s if ocr_engine_name() == PADDLE_THEN_OCRIA else 0


def last_engine() -> str | None:
    """The engine that read the last sheet on this thread ("paddle" or "ocria"), or None."""
    return getattr(_limit, "engine", None)


def ocr_image(img: np.ndarray) -> list[dict]:
    """img: RGB uint8. Returns [{text, score, box: [x0, y0, x1, y1]}] in image px.

    Engine order chosen by OCR_ENGINE. The default reads with PaddleOCR and, when that raises, runs out of time or finds
    nothing, with OCRia-nano-1 on its own time budget. ocria and auto read with OCRia first and PaddleOCR second.
    Raises OcrFailed when no engine could read the page (OcrTimeout when the order stops at a time limit).
    """
    engine = ocr_engine_name()
    _limit.engine = None
    attempt = ocr_attempts.current()
    if attempt is not None and attempt.exhausted:
        raise OcrFailed("OCR stopped the worker several times on this page, so it was skipped")
    if engine == PADDLE_THEN_OCRIA:
        return _paddle_then_ocria(img)
    if engine == "paddle":
        if _crashed("paddle"):
            raise OcrFailed("PaddleOCR stopped the worker on this page")
        return _run("paddle", img)
    return _ocria_then_paddle(img, engine)


def _crashed(name: str) -> bool:
    attempt = ocr_attempts.current()
    return attempt is not None and name in attempt.crashed


def _hard_limit(call, seconds: float):
    """Run one engine call, but give up on it after `seconds` no matter what it is doing.

    The page's time limit is only checked between tiles, so one engine call that hangs (a parser stuck in a native
    call) used to stall the whole OCR pass for as long as it hung. The call runs on its own thread here; when it runs
    out of time the page is given up (OcrTimeout), and the engine is discarded so its next call starts clean. The thread
    itself is left to finish in the background, and its answer is thrown away."""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

    deadline = getattr(_limit, "deadline", None)

    def on_its_thread():
        _limit.deadline = deadline  # the page's time limit is per thread: hand it to the thread that does the work
        return call()

    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr-call")
    future = pool.submit(on_its_thread)
    try:
        return future.result(timeout=max(1.0, seconds))
    except FutureTimeout as exc:
        raise OcrTimeout("OCR ran out of time on this page") from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _run(name: str, img: np.ndarray) -> list[dict]:
    """Call one engine, noting it on disk first so a crash that kills this process is not repeated."""
    _check_time()
    attempt = ocr_attempts.current()
    with attempt.running(name) if attempt is not None else nullcontext():
        if name == "paddle":
            try:
                words = _hard_limit(lambda: paddle_image(img), settings.ocr_paddle_budget_s + 60)
            except OcrTimeout:
                _release_paddle()
                raise
        else:
            from app.services.documents import ocria

            left = _seconds_left()
            try:
                words = _hard_limit(lambda: ocria.ocr_image(img), left if left is not None else settings.ocr_ocria_timeout_s)
            except OcrTimeout:
                ocria.abandon()
                raise
    _limit.engine = name
    return words


def _release_paddle() -> None:
    """Drop the PaddleOCR model after it failed (it may be out of memory), so the second engine has the room."""
    global _engine
    with _lock:
        _engine = None
    gc.collect()


def _paddle_then_ocria(img: np.ndarray) -> list[dict]:
    from app.services.documents import ocria

    failures: list[str] = []
    timed_out = paddle_empty = False
    if _crashed("paddle"):
        failures.append("PaddleOCR stopped the worker on this page")
    else:
        try:
            with _paddle_budget(settings.ocr_paddle_budget_s):
                words = _run("paddle", img)
            if words:
                return words
            paddle_empty = True
            failures.append("PaddleOCR found no text")
        except SoftTimeLimitExceeded:  # the task itself is out of time: there is none left for a second engine
            raise
        except OcrTimeout:
            timed_out = True
            failures.append("PaddleOCR ran out of time")
        except Exception as exc:  # noqa: BLE001 - any failure, out of memory included, hands the page to OCRia
            log.warning("PaddleOCR failed (%s: %s)", type(exc).__name__, exc)
            failures.append("PaddleOCR ran out of memory" if isinstance(exc, MemoryError)
                            else "PaddleOCR stopped with an error")
            _release_paddle()
    if _crashed("ocria"):
        failures.append("OCRia-nano-1 stopped the worker on this page")
    else:
        log.info("OCRia-nano-1 reads this page: %s", failures[-1])
        try:
            with time_limit(settings.ocr_ocria_timeout_s):  # its own budget, whatever PaddleOCR used
                words = _run("ocria", img)
            if words or paddle_empty:  # two engines found nothing: the page has no text, which is not a failure
                return words
            failures.append("OCRia-nano-1 found no text")
        except SoftTimeLimitExceeded:
            raise
        except OcrTimeout:
            timed_out = True
            failures.append("OCRia-nano-1 ran out of time")
        except ocria.OcriaUnavailable as exc:
            log.warning("OCRia-nano-1 is not ready (%s)", exc)
            if paddle_empty:
                _limit.engine = "paddle"
                return []
            failures.append("OCRia-nano-1 is not set up on this server")
        except Exception as exc:  # noqa: BLE001 - both engines failed; the page says so
            log.warning("OCRia-nano-1 failed (%s: %s)", type(exc).__name__, exc)
            failures.append("OCRia-nano-1 stopped with an error")
    raise OcrFailed("; ".join(failures), timed_out)


def _ocria_then_paddle(img: np.ndarray, engine: str) -> list[dict]:
    from app.services.documents import ocria

    if not _crashed("ocria"):
        try:
            words = _run("ocria", img)
            if words:
                return words
            log.warning("OCRia-nano-1 found no text on this sheet; PaddleOCR reads it instead")
        except (OcrTimeout, SoftTimeLimitExceeded):
            raise
        except ocria.OcriaUnavailable as exc:
            (log.warning if engine == "ocria" else log.info)("OCRia-nano-1 is not ready (%s); using PaddleOCR", exc)
        except Exception as exc:  # noqa: BLE001 - OCRia is optional here; PaddleOCR always gets the page
            log.warning("OCRia-nano-1 failed (%s); using PaddleOCR", exc)
    if _crashed("paddle"):
        raise OcrFailed("PaddleOCR stopped the worker on this page")
    return _run("paddle", img)


def paddle_image(img: np.ndarray) -> list[dict]:
    """PaddleOCR on the image in overlapping tiles. img: RGB uint8. Returns [{text, score, box}] in image px."""
    if img.ndim == 2:
        img = np.stack([img] * 3, axis=-1)
    h, w = img.shape[:2]
    engine = _get_engine()
    found: list[dict] = []
    tiles = [box for box in _tiles(w, h)
             if (piece := img[box[1]:box[3], box[0]:box[2]]).size and piece.min() <= 245]  # blank paper is skipped
    for done, (x0, y0, x1, y1) in enumerate(tiles):
        _check_time()
        tile = img[y0:y1, x0:x1]
        # Same input size every time: PaddlePaddle keeps a cache per input shape, so ragged edge
        # tiles would grow memory page after page. Pad with white paper instead.
        if tile.shape[0] != TILE or tile.shape[1] != TILE:
            padded = np.full((TILE, TILE, 3), 255, np.uint8)
            padded[: tile.shape[0], : tile.shape[1]] = tile
            tile = padded
        tile = np.ascontiguousarray(tile)
        started = time.monotonic()
        with _lock:  # one inference at a time per process
            res = engine.predict(tile)
        left = _seconds_left()
        remaining = len(tiles) - done - 1
        if left is not None and remaining and (time.monotonic() - started) * remaining > left:
            # This pace will not finish the page in time: stop now and let the second engine read it.
            raise OcrTimeout("PaddleOCR would not finish this page in time")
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


def engine_path(image_path: str) -> str:
    return os.path.splitext(image_path)[0] + "_ocr_engine.json"


def _write_json(path: str, data) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"  # the analysis and indexing workers may read one sheet at the same time
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def save_cache(image_path: str, words: list[dict], engine: str | None = None) -> None:
    """Save the words, and beside them which engine read them (the word list itself keeps its shape)."""
    _write_json(cache_path(image_path), words)
    if engine:
        _write_json(engine_path(image_path), {"engine": engine})
    elif os.path.exists(engine_path(image_path)):
        os.remove(engine_path(image_path))  # it described other words


def cached_engine(image_path: str) -> str | None:
    """The engine that read the cached words, or None (a cache written before this was recorded)."""
    try:
        with open(engine_path(image_path)) as fh:
            return json.load(fh).get("engine")
    except (OSError, ValueError, AttributeError):
        return None


def _read_image(image_path: str, img: np.ndarray, timeout_s: float | None) -> list[dict]:
    """OCR a loaded sheet image (BGR) at the working size, noting on disk which engine is reading it."""
    import cv2

    _limit.engine = None
    with ocr_attempts.page_attempt(image_path):
        return ocr_scaled(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), settings.ocr_max_side_px, timeout_s)


def reread_sheet(image_path: str, timeout_s: float | None) -> list[dict]:
    """Read the sheet again now, with a time limit. The cache file is replaced only when the new read finds words, so
    a read that finds nothing (or runs out of time) never throws away the words already saved."""
    import cv2

    img = cv2.imread(image_path, cv2.IMREAD_COLOR)
    if img is None:
        raise OSError("the sheet image is missing")
    words = _read_image(image_path, img, timeout_s)
    if words:
        save_cache(image_path, words, last_engine())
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
    words = _read_image(image_path, img, timeout_s)
    save_cache(image_path, words, last_engine())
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


# Words a sheet title is made of. OCR often reads a title's spaces as nothing ("FIRSTFLOORPLAN"); a glued word is split
# only when every piece is one of these, so an ordinary long word is never cut.
TITLE_PIECES = ("FIRST", "SECOND", "THIRD", "FOURTH", "FIFTH", "SIXTH", "SEVENTH", "EIGHTH", "CELLAR", "ROOF", "FLOOR",
                "PLAN", "LEVEL", "CEILING", "REFLECTED", "ELEVATION", "SECTION", "DETAIL", "SCHEDULE", "ENLARGED",
                "LIGHTING", "SITE", "ZONING", "BULKHEAD", "MECHANICAL", "ELECTRICAL", "PLUMBING", "NORTH", "SOUTH",
                "EAST", "WEST", "PARTITION", "WALL", "TYPES", "FINISH", "DOOR", "WINDOW", "ENTRY", "LOBBY")


def split_glued_title(text: str) -> str:
    """'FIRSTFLOORPLAN' -> 'FIRST FLOOR PLAN'. Only all-capital text made of known title words is split."""
    if len(text) < 8 or not text.isalpha() or not text.isupper():
        return text
    pieces: list[str] = []
    rest = text
    while rest:
        found = next((p for p in sorted(TITLE_PIECES, key=len, reverse=True) if rest.startswith(p)), None)
        if found is None:
            return text
        pieces.append(found)
        rest = rest[len(found):]
    return " ".join(pieces) if len(pieces) > 1 else text


def title_block_info(words: list[dict], width: int, height: int) -> tuple[str, str, str]:
    """(sheet number, title, all title-block text) from OCR words in the bottom-right corner."""
    from app.services.documents.pdf_processing import SHEET_NUMBER, TITLE_WORDS

    corner = [w for w in words if w["box"][0] > width * 0.6 and w["box"][1] > height * 0.6]
    corner.sort(key=lambda w: -(w["box"][3] - w["box"][1]))  # tallest text first
    number = next((w["text"].replace(" ", "") for w in corner if SHEET_NUMBER.match(w["text"].replace(" ", ""))), "")
    texts = [w["text"] for w in corner if len(w["text"]) > 4 and not SHEET_NUMBER.match(w["text"].replace(" ", ""))]
    title = next((t for t in texts if TITLE_WORDS.search(t)), texts[0] if texts else "")
    title = split_glued_title(title)
    return number[:50], title[:255], " ".join(w["text"] for w in words)
