"""Time PaddleOCR against OCRia-nano-1 on the same rendered PDF pages, and count the wall tags each finds.

Run it locally (not in docker). It needs the optional package and the weights for OCRia:

    pip install -r requirements-ocria.txt
    lit models pull ocria-nano          # the owner runs this once, after accepting the OCRia-nano-1 licence
    python scripts/bench_ocr.py --pdf path/to/plans.pdf --pages 3,7,12

Each page is rendered at 150 dpi, and again shrunk to --max-side (default OCR_MAX_SIDE_PX, the size the worker uses).
Each engine reads the same image. The report gives seconds per page, words found, and which known tags (1A, 2A, B,
WT-3 ...) each engine found, by exact word match. Known tags come from --tags.

If the weights are not pulled, the script says so and exits with status 2 without downloading anything.
"""

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import cv2  # noqa: E402
import fitz  # noqa: E402
import numpy as np  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services.documents import ocr, ocria  # noqa: E402

DEFAULT_TAGS = "1A,2A,3B,A1,B,C,WT-3"


def render(pdf: fitz.Document, page_no: int, dpi: int) -> np.ndarray:
    pix = pdf[page_no - 1].get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy()


def shrink(img: np.ndarray, max_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    scale = min(1.0, max_side / max(w, h))
    if scale >= 1.0:
        return img
    return cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def tags_found(words: list[dict], tags: list[str]) -> set[str]:
    wanted = {t.upper(): t for t in tags}
    seen = {word.upper() for _, _, word in ocr.as_points(words)}
    return {wanted[t] for t in wanted if t in seen}


def preflight(engines: list[str]) -> str | None:
    """A reason the requested engines cannot run here, or None."""
    if "paddle" in engines:
        try:
            import paddleocr  # noqa: F401
        except ImportError as exc:
            return f"PaddleOCR is not importable ({exc})"
    if "ocria" in engines:
        try:
            from liteparse import models
        except ImportError:
            return "the liteparse package is not installed (pip install -r requirements-ocria.txt)"
        if not any(m.name == ocria.MODEL_NAME and m.complete for m in models.list()):
            return "the OCRia-nano-1 weights are not pulled (lit models pull ocria-nano, after the licence is accepted)"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pdf", required=True)
    parser.add_argument("--pages", required=True, help="1-based page numbers, e.g. 3,7,12")
    parser.add_argument("--dpi", type=int, default=150)
    parser.add_argument("--max-side", type=int, default=settings.ocr_max_side_px, help="long side of the shrunk copy")
    parser.add_argument("--tags", default=DEFAULT_TAGS, help="comma-separated known tags to look for")
    parser.add_argument("--engines", default="paddle,ocria", help="paddle, ocria or both")
    args = parser.parse_args()

    engines = [e.strip() for e in args.engines.split(",") if e.strip()]
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    reason = preflight(engines)
    if reason:
        print(f"Not measured: {reason}.", file=sys.stderr)
        return 2

    runners = {
        "paddle": lambda img: ocr.paddle_image(img),
        "ocria": lambda img: ocria.ocr_image(img),
    }
    pages = [int(p) for p in args.pages.split(",") if p.strip()]
    document = fitz.open(args.pdf)
    rows = []
    for page_no in pages:
        full = render(document, page_no, args.dpi)
        for label, img in (("full", full), ("shrunk", shrink(full, args.max_side))):
            for engine in engines:
                started = time.perf_counter()
                try:
                    words = runners[engine](img)
                    error = ""
                except Exception as exc:  # noqa: BLE001 - a failing engine is a result, not a crash
                    words, error = [], f"{type(exc).__name__}: {exc}"
                seconds = time.perf_counter() - started
                found = sorted(tags_found(words, tags))
                rows.append((page_no, label, engine, img.shape[1], img.shape[0], seconds, len(words), found, error))
                print(f"page {page_no} {label:6} {engine:6} {seconds:7.2f}s words={len(words):5} "
                      f"tags={len(found)}/{len(tags)} {error}", flush=True)

    print()
    print(f"{'engine':8}{'size':10}{'s/page':>9}{'words':>8}{'tags found':>12}")
    for engine in engines:
        for label in ("full", "shrunk"):
            picked = [r for r in rows if r[2] == engine and r[1] == label]
            if not picked:
                continue
            secs = sum(r[5] for r in picked) / len(picked)
            words = sum(r[6] for r in picked) / len(picked)
            union = set().union(*(set(r[7]) for r in picked))
            print(f"{engine:8}{label:10}{secs:9.2f}{words:8.0f}{len(union):>4}/{len(tags)}  {', '.join(sorted(union))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
