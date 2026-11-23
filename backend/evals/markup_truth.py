"""Ground truth from an estimator's marked-up sheet: which lines are walls, and which wall type each is.

Estimator markups (Bluebeam, flattened to an image) follow one convention: every wall type has its own
colour, a wall is a colour stroke along the wall, and a legend lists one row per type with a colour
swatch, the type ("WALL TYPE 2a: @ 9'-3" HT") and its total ("86.6 FT").

1. swatches(): small solid squares of saturated colour = legend swatches.
2. legend_rows(): swatches in one column are the legend; the OCR words on each swatch's row give the
   type tag, height and quantity.
3. type_masks(): every markup pixel closest in colour to a swatch belongs to that type. Legend, notes and
   area fills are left out; what stays are the wall strokes.

Pure functions on numpy images, so the eval scripts and unit tests share them. No network, no keys.
"""

import re

import cv2
import numpy as np

SAT_MIN, VAL_MIN = 90, 60  # same "estimator colour" test as scripts/markup_overlay.py
TAG_RE = re.compile(r"(?:WALL\s*TYPE|TYPE|WT)\s*[#:.-]?\s*([0-9]{1,2}[A-Za-z]?|[A-Za-z]{1,2}-?[0-9]{1,2}[A-Za-z]?)\b", re.I)
QTY_RE = re.compile(r"([0-9][0-9,]*\.?[0-9]*)\s*(FT|LF|SF|EA)\b", re.I)
HEIGHT_RE = re.compile(r"@\s*([0-9]{1,2})\s*['’]\s*-?\s*([0-9]{1,2})?")


def colour_mask(rgb: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    return ((hsv[:, :, 1] > SAT_MIN) & (hsv[:, :, 2] > VAL_MIN)).astype(np.uint8) * 255


def swatches(rgb: np.ndarray, min_px: int = 4, max_px: int = 60, sat_min: int = 40) -> list[dict]:
    """Solid, roughly square colour patches: [{box: [x0, y0, x1, y1], color: (r, g, b)}].
    sat_min is low on purpose: Bluebeam legend swatches are pastel (saturation ~75 of 255)."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    m = ((hsv[:, :, 1] > sat_min) & (hsv[:, :, 2] > VAL_MIN)).astype(np.uint8) * 255
    # The quantity text is printed right against its swatch; thin text strokes would join the swatch into
    # one odd shape. Eroding first cuts them off; a swatch is thick enough to survive.
    m = cv2.erode(m, np.ones((3, 3), np.uint8), iterations=2)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, w, h, area = st[i]
        if not (min_px <= w <= max_px and min_px <= h <= max_px and 0.6 <= w / h <= 1.67):
            continue
        if area < 0.85 * w * h:  # a swatch is filled; a short stroke or a letter is not
            continue
        px = rgb[y:y + h, x:x + w][lab[y:y + h, x:x + w] == i]
        if px.std(axis=0).max() > 18:  # one flat colour
            continue
        out.append({"box": [int(x) - 2, int(y) - 2, int(x + w) + 2, int(y + h) + 2],
                    "color": tuple(int(c) for c in px.mean(axis=0))})
    return out


def parse_row(text: str) -> dict:
    """'WALL TYPE 2a: @ 9'-3" HT 86.6 FT' -> {tag: '2a', height_ft: 9.25, qty: 86.6, unit: 'LF'}."""
    tag = TAG_RE.search(text)
    qty = None
    unit = None
    for m in QTY_RE.finditer(text):  # the last number with a unit is the total
        try:
            qty, unit = float(m.group(1).replace(",", "")), m.group(2).upper().replace("FT", "LF")
        except ValueError:
            continue
    h = HEIGHT_RE.search(text)
    height = None
    if h:
        height = int(h.group(1)) + (int(h.group(2)) / 12 if h.group(2) else 0)
    t = tag.group(1) if tag else None
    # One tag can have two legend rows ("2a" and "2a ... - MR": moisture-resistant board). The key keeps
    # them apart; matching against plan tags uses the tag alone.
    variant = " MR" if re.search(r"\bMR\b|MOIST", text, re.I) else ""
    return {"tag": t, "key": f"{t}{variant}" if t else None, "height_ft": round(height, 3) if height else None,
            "qty": qty, "unit": unit}


def legend_rows(sw: list[dict], words: list[dict], max_text_px: int = 900) -> list[dict]:
    """Group swatches into the legend column and read each row's words (OCR, image px) to its left.
    Returns [{color, box, text, tag, height_ft, qty, unit}] for rows that name a wall type."""
    if not sw:
        return []
    rows = []
    for s in sw:
        x0, y0, x1, y1 = s["box"]
        cy, h = (y0 + y1) / 2, y1 - y0
        line = [w for w in words if abs((w["box"][1] + w["box"][3]) / 2 - cy) < max(h, 10) * 0.9
                and w["box"][2] <= x1 + 6 and w["box"][0] >= x0 - max_text_px]
        # The row starts at the type label nearest the swatch ("WALL TYPE 2a: ..."); general notes that
        # sit on the same line further left are not part of it.
        line.sort(key=lambda w: w["box"][0])
        starts = [i for i, w in enumerate(line) if TAG_RE.search(w["text"])]
        kept = line[starts[-1]:] if starts else line
        text = " ".join(w["text"] for w in kept)
        r = parse_row(text)
        if r["tag"]:
            rows.append({"color": s["color"], "box": s["box"], "text": text, **r})
    # A legend is a column: keep the biggest group of rows that share a swatch x.
    if not rows:
        return []
    groups: dict[int, list[dict]] = {}
    for r in rows:
        groups.setdefault(round(r["box"][0] / 12), []).append(r)
    best = max(groups.values(), key=len)
    return sorted(best, key=lambda r: r["box"][1])


def type_masks(rgb: np.ndarray, rows: list[dict], exclude: list[list[int]], max_dist: float = 45.0,
               max_half_width_px: float = 12.0) -> dict[str, np.ndarray]:
    """{row key: mask of that type's wall strokes}. A colour pixel goes to the nearest swatch colour (RGB),
    if within max_dist. exclude: boxes (legend, title block) to blank. Thick blobs (area fills, a
    swatch, a filled room) are dropped: a wall stroke is at most max_half_width_px from its edge."""
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    m = ((hsv[:, :, 1] > 40) & (hsv[:, :, 2] > VAL_MIN)).astype(np.uint8) * 255
    for x0, y0, x1, y1 in exclude:
        m[max(0, y0):y1, max(0, x0):x1] = 0
    if not rows:
        return {}
    pal = np.array([r["color"] for r in rows], np.float32)
    ys, xs = np.nonzero(m)
    px = rgb[ys, xs].astype(np.float32)
    d = np.linalg.norm(px[:, None, :] - pal[None, :, :], axis=2)
    near = d.argmin(axis=1)
    ok = d[np.arange(len(near)), near] <= max_dist
    # Area fills: points deep inside a colour blob are not strokes.
    depth = cv2.distanceTransform(m, cv2.DIST_L2, 3)
    thick = cv2.dilate((depth > max_half_width_px).astype(np.uint8), np.ones((5, 5), np.uint8),
                       iterations=int(max_half_width_px // 2) + 1)
    out: dict[str, np.ndarray] = {}
    for k, r in enumerate(rows):
        mk = np.zeros(m.shape, np.uint8)
        sel = ok & (near == k)
        mk[ys[sel], xs[sel]] = 255
        mk[thick > 0] = 0
        key = r.get("key") or r["tag"]
        out[key] = np.maximum(out[key], mk) if key in out else mk
    return out


def skeleton(mask: np.ndarray) -> np.ndarray:
    """Morphological skeleton: stroke length in pixels = skeleton pixel count."""
    skel = np.zeros_like(mask)
    el = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    img = mask.copy()
    while cv2.countNonZero(img):
        eroded = cv2.erode(img, el)
        skel |= cv2.subtract(img, cv2.dilate(eroded, el))
        img = eroded
    return skel


def sample_line(x1: float, y1: float, x2: float, y2: float, shape) -> tuple[np.ndarray, np.ndarray]:
    n = max(2, int(np.hypot(x2 - x1, y2 - y1)))
    xs, ys = np.linspace(x1, x2, n).astype(int), np.linspace(y1, y2, n).astype(int)
    ok = (xs >= 0) & (ys >= 0) & (xs < shape[1]) & (ys < shape[0])
    return xs[ok], ys[ok]


def score(walls: list[dict], masks: dict[str, np.ndarray], ppf: float, area: np.ndarray | None = None,
          tol_ft: float = 0.75, hit_share: float = 0.6) -> dict:
    """Both halves of the eval from one set of truth masks.

    walls: our walls in the same pixel frame, each {points, length_ft, tag?} (tag: our wall type tag, or
    None). masks: {truth key ("2a", "2a MR"): stroke mask}. area: where to count (building), else everywhere.

    geometry: precision_lf (our LF that lies on any estimator wall / our LF), recall_lf (estimator wall
    length near any of our walls / estimator wall length), truth_lf, our_lf, false_lf, missed_lf.
    types: per truth type its LF (stroke skeleton), our vector LF lying on it (a second, independent length),
    the LF we found, the LF we typed, and the LF we typed right; overall
    coverage (typed / found) and accuracy (right / typed) on found walls only, so geometry misses do not
    count twice."""
    if not masks:
        return {"geometry": {}, "types": {}}
    shape = next(iter(masks.values())).shape
    tol = max(2, int(ppf * tol_ft))
    k = np.ones((2 * tol + 1, 2 * tol + 1), np.uint8)
    allm = np.zeros(shape, np.uint8)
    for mk in masks.values():
        allm = np.maximum(allm, mk)
    if area is not None:
        allm = cv2.bitwise_and(allm, area)
    near_all = cv2.dilate(allm, k)
    near_type = {t: cv2.dilate(cv2.bitwise_and(mk, area) if area is not None else mk, k) for t, mk in masks.items()}

    ours = np.zeros(shape, np.uint8)
    ours_by_tag: dict[str | None, np.ndarray] = {}
    our_lf = hit_lf = 0.0
    on_type_lf = {t: 0.0 for t in masks}  # our vector length lying on each truth type
    for w in walls:
        (x1, y1), (x2, y2) = w["points"]
        xs, ys = sample_line(x1, y1, x2, y2, shape)
        if not len(xs):
            continue
        if area is not None and (area[ys, xs] > 0).mean() < 0.5:
            continue  # outside the building: notes, legends, title block
        our_lf += w["length_ft"]
        if (near_all[ys, xs] > 0).mean() > hit_share:
            hit_lf += w["length_ft"]
            share = {t: (nt[ys, xs] > 0).mean() for t, nt in near_type.items()}
            best = max(share, key=share.get)
            if share[best] > hit_share:
                on_type_lf[best] += w["length_ft"]
        cv2.line(ours, (int(x1), int(y1)), (int(x2), int(y2)), 255, 1)
        t = (w.get("tag") or None)
        layer = ours_by_tag.setdefault(t.lower() if t else None, np.zeros(shape, np.uint8))
        cv2.line(layer, (int(x1), int(y1)), (int(x2), int(y2)), 255, 1)
    ours_near = cv2.dilate(ours, k)
    typed_near = {t: cv2.dilate(m_, k) for t, m_ in ours_by_tag.items() if t}

    truth_px = found_px = 0
    per_type, typed_total, right_total, found_total = {}, 0, 0, 0
    for t, mk in masks.items():
        mk_in = cv2.bitwise_and(mk, area) if area is not None else mk
        sk = skeleton(mk_in) > 0
        n_all = int(sk.sum())
        found = sk & (ours_near > 0)
        n_found = int(found.sum())
        typed = np.zeros(sk.shape, bool)
        for tt, tm in typed_near.items():
            typed |= found & (tm > 0)
        base = t.split()[0].lower()  # "2a MR" is still tag 2a on the plan
        right = found & (typed_near[base] > 0) if base in typed_near else np.zeros(sk.shape, bool)
        per_type[t] = {"truth_lf": round(n_all / ppf, 1), "ours_on_type_lf": round(on_type_lf[t], 1),
                       "found_lf": round(n_found / ppf, 1),
                       "typed_lf": round(int(typed.sum()) / ppf, 1), "right_lf": round(int(right.sum()) / ppf, 1)}
        truth_px += n_all
        found_px += n_found
        found_total += n_found
        typed_total += int(typed.sum())
        right_total += int(right.sum())
    truth_lf = truth_px / ppf
    geometry = {"our_lf": round(our_lf, 1), "truth_lf": round(truth_lf, 1),
                "precision_lf": round(hit_lf / our_lf, 3) if our_lf else 0.0,
                "recall_lf": round(found_px / truth_px, 3) if truth_px else 0.0,
                "false_lf": round(our_lf - hit_lf, 1), "missed_lf": round((truth_px - found_px) / ppf, 1)}
    types = {"coverage": round(typed_total / found_total, 3) if found_total else 0.0,
             "accuracy": round(right_total / typed_total, 3) if typed_total else 0.0,
             "per_type": per_type}
    return {"geometry": geometry, "types": types}
