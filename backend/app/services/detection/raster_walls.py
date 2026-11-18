"""Find walls on scanned (image-only) sheets, without any ML.

A wall on a plan is a long band of ink a wall-thickness wide: either solid (poche) or two
parallel face lines. With image morphology, per direction (horizontal, then vertical):

1. Close across the wall (kernel = max thickness) so the two faces and any hatch fill into one band.
2. Open along the wall (kernel = min length) so only long runs survive (drops text, symbols, arcs).
3. Open across the wall (kernel = min thickness) so single thin lines (dimensions, grid) drop out.
4. Each remaining band is a wall candidate. Keep it only if both faces are continuous ink in the
   original scan: text rows and dimension strings have gaps, real wall faces do not.

Then the same cleanup as vector detection runs (merge, drop stairs, snap corners, drop strays).
A tilted scan is straightened first (Hough-transform skew estimate, then an affine rotation; points
are rotated back afterwards). Limits: walls must run along the page axes after straightening, so
diagonal and curved walls are not found. Wall tags come from OCR (services/ocr.py).
"""

import cv2
import numpy as np

from app.services.detection.wall_detect import Wall, _to_seg, clean_walls, to_result

FACE_COVERAGE = 0.85  # share of the run where each face has ink
RASTER_MIN_THK_IN = 3.5
DESKEW_MIN_DEG = 0.1  # straighten scans tilted more than this


def _binarize(gray: np.ndarray) -> np.ndarray:
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return ink


def _face_ok(ink: np.ndarray, lo: int, hi: int, a: int, b: int, horizontal: bool) -> bool:
    """Is there ink in rows/columns [lo, hi) along most of [a, b]? (one face of the wall)"""
    lo, hi = max(0, lo), max(lo + 1, hi)
    strip = ink[lo:hi, a:b] if horizontal else ink[a:b, lo:hi]
    if strip.size == 0:
        return False
    hit = strip.any(axis=0 if horizontal else 1)
    return hit.mean() >= FACE_COVERAGE


def _bands(ink: np.ndarray, horizontal: bool, min_thk: float, max_thk: float, min_len: float):
    k_across = max(3, int(round(max_thk)))
    k_along = max(5, int(round(min_len)))
    k_min = max(1, int(round(min_thk * 0.8)))
    if horizontal:
        close_k, along_k, thick_k = (1, k_across), (k_along, 1), (1, k_min)
    else:
        close_k, along_k, thick_k = (k_across, 1), (1, k_along), (k_min, 1)
    m = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, close_k))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, along_k))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, thick_k))
    n, labels, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    for i in range(1, n):
        x, y, w, h, area = st[i]
        yield (x, y, w, h, area, labels[y:y + h, x:x + w] == i)


def estimate_skew(gray: np.ndarray, step_deg: float = 0.1, max_dev: float = 5.0) -> float:
    """Tilt of a scanned plan in degrees (positive = drawing rotated clockwise on screen).

    Long straight strokes in a plan run horizontal or vertical. Find them with a probabilistic
    Hough transform on a downscaled ink mask, fold every angle into (-45, 45] around its nearest
    axis, and take the length-weighted median of those within 5 degrees: robust to the odd
    diagonal wall, stair or text baseline.
    """
    h, w = gray.shape[:2]
    k = min(1.0, 2000 / max(h, w))
    small = cv2.resize(gray, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA) if k < 1 else gray
    ink = _binarize(small)
    lines = cv2.HoughLinesP(ink, 1, np.radians(step_deg), threshold=120, minLineLength=max(60, min(ink.shape) // 12), maxLineGap=3)
    if lines is None:
        return 0.0
    ang, wt = [], []
    for x1, y1, x2, y2 in lines[:, 0]:
        a = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        a = (a + 45) % 90 - 45  # deviation from the nearest axis
        if abs(a) <= max_dev:
            ang.append(a)
            wt.append(np.hypot(x2 - x1, y2 - y1))
    if len(ang) < 5:
        return 0.0
    order = np.argsort(ang)
    a, c = np.array(ang)[order], np.cumsum(np.array(wt)[order])
    return float(a[np.searchsorted(c, c[-1] / 2)])  # weighted median


def refine_skew(gray: np.ndarray, guess: float, span: float = 0.4, step: float = 0.02) -> float:
    """Sharpen a skew guess with projection profiles.

    When walls are exactly level, the ink summed along each row (and column) piles up in a few
    tall spikes; any tilt smears them. So try angles around the guess and keep the one whose row and
    column sums have the highest variance. Done on a downscaled ink mask, ~40 small rotations.
    """
    h, w = gray.shape[:2]
    k = min(1.0, 2500 / max(h, w))
    small = cv2.resize(gray, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA) if k < 1 else gray
    ink = _binarize(small).astype(np.float32)
    sh, sw = ink.shape
    best, best_score = guess, -1.0
    for d in np.arange(-span, span + step / 2, step):
        a = guess + d
        rot = cv2.warpAffine(ink, cv2.getRotationMatrix2D((sw / 2, sh / 2), a, 1.0), (sw, sh), flags=cv2.INTER_LINEAR)
        score = float(np.var(rot.sum(axis=1)) + np.var(rot.sum(axis=0)))
        if score > best_score:
            best, best_score = a, score
    return float(best)


def detect_raster(gray: np.ndarray, ppf: float, rect_px: list[float] | None = None,
                  min_thk_in: float = 2.5, max_thk_in: float = 14.0, min_len_ft: float = 1.5) -> dict:
    """gray: the sheet image (uint8, sheet-image px, so `ppf` applies directly).

    Crops to rect_px, straightens a tilted scan, finds walls in the straightened frame, then maps
    every point back through the inverse rotation so results sit on the original sheet image.
    """
    ox = oy = 0
    if rect_px:
        x0, y0, x1, y1 = (int(round(v)) for v in rect_px)
        x0, x1 = sorted((max(0, x0), min(gray.shape[1], x1)))
        y0, y1 = sorted((max(0, y0), min(gray.shape[0], y1)))
        gray, ox, oy = gray[y0:y1, x0:x1], x0, y0
    if gray.size == 0:
        return to_result([], ppf, {"lines": 0, "raster": 1, "walls": 0}, "raster")

    h, w = gray.shape[:2]
    rotate = lambda img, deg: cv2.warpAffine(  # noqa: E731
        img, cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0), (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
    # Coarse Hough pass, then projection profiles to ~0.02 degree: a leftover 0.1 degree still
    # drifts a 100 ft wall by 2 inches, enough to split it.
    skew = estimate_skew(gray)
    if abs(skew) >= DESKEW_MIN_DEG:
        skew = refine_skew(gray, skew)
    M_inv = None
    if abs(skew) >= DESKEW_MIN_DEG:
        # Rotating by +skew about the centre turns lines at angle `skew` back to horizontal.
        M = cv2.getRotationMatrix2D((w / 2, h / 2), skew, 1.0)
        gray = rotate(gray, skew)
        M_inv = cv2.invertAffineTransform(M)
    result = _detect_axis(gray, ppf, min_thk_in, max_thk_in, min_len_ft)
    result["stats"]["skew_deg"] = round(skew, 2)
    for wd in result["walls"] + result["rejected"]:
        pts = np.array(wd["points"], dtype=np.float64)
        if M_inv is not None:
            pts = pts @ M_inv[:, :2].T + M_inv[:, 2]
        pts += (ox, oy)
        wd["points"] = [[round(float(x), 2), round(float(y), 2)] for x, y in pts]
    return result


def _detect_axis(gray: np.ndarray, ppf: float, min_thk_in: float, max_thk_in: float, min_len_ft: float) -> dict:
    """Walls in an image whose walls run horizontal and vertical."""
    ox = oy = 0
    # A thick pen line (borders, title block) looks like a thin solid wall on a scan; real
    # drywall partitions are 3-5/8" studs + board, so bands under 3.5" are treated as lines.
    min_thk_in = max(min_thk_in, RASTER_MIN_THK_IN)
    min_thk, max_thk = ppf * min_thk_in / 12, ppf * max_thk_in / 12
    min_len = ppf * min_len_ft
    stats = {"lines": 0, "raster": 1, "candidates": 0, "faces_rejected": 0}

    ink = _binarize(gray)
    pad = max(2, int(round(ppf / 24)))  # ~1/2"
    walls: list[Wall] = []
    for horizontal in (True, False):
        for x, y, w, h, area, mask in _bands(ink, horizontal, min_thk, max_thk, min_len):
            length, across = (w, h) if horizontal else (h, w)
            if length < min_len:
                continue
            # Thickness profile across the run; the median ignores bumps where other walls join.
            prof = mask.sum(axis=0 if horizontal else 1)
            prof = prof[prof > 0]
            thk = float(np.median(prof)) if prof.size else 0.0
            stats["candidates"] += 1
            if not (min_thk * 0.95 <= thk <= max_thk * 1.15) or across > max_thk * 2.5:
                continue
            idx = np.arange(mask.shape[0 if horizontal else 1])
            weights = mask.sum(axis=1 if horizontal else 0)
            center = float((idx * weights).sum() / max(1, weights.sum()))
            # Each face: the outer third of the band, plus a little slack outside it.
            edge = max(2, int(round(thk / 3)))
            top, bot = int(round(center - thk / 2)), int(round(center + thk / 2))
            base, a, b = (y, x, x + w) if horizontal else (x, y, y + h)
            ok = (_face_ok(ink, base + top - pad, base + top + edge, a, b, horizontal)
                  and _face_ok(ink, base + bot - edge, base + bot + pad, a, b, horizontal))
            if not ok:
                stats["faces_rejected"] += 1
                continue
            if horizontal:
                cy = oy + y + center + 0.5
                s = _to_seg(ox + x, cy, ox + x + w, cy, 0.0)
                walls.append(Wall(0.0, s.off, s.t0, s.t1, thk))
            else:
                cx = ox + x + center + 0.5
                s = _to_seg(cx, oy + y, cx, oy + y + h, 90.0)
                walls.append(Wall(90.0, s.off, s.t0, s.t1, thk))

    stats["pairs"] = len(walls)
    walls = clean_walls(walls, ppf, max_thk, min_len, stats)
    return to_result(walls, ppf, stats, "raster")
