"""Find the wall each printed wall tag points at on a vector floor plan, without any AI.

A wall tag on a plan is a small symbol (a diamond or circle with the tag text) with a short leader line that
touches the wall it names. The steps are:

1. Detect every wall on the page (services/detection/wall_detect.py): two parallel face lines a wall thickness apart.
2. For each tag, find its leader: a short line with one end at the tag symbol and the other end away from it.
3. The wall the leader's far end touches is the tagged wall. With no usable leader, the nearest wall within reach
   is used and the result is marked for review.
4. A tagged wall gets two boundaries (its two faces) and a centerline, in sheet-image pixels.

When two walls are almost equally close, the result is marked ambiguous so the caller can ask a model to choose
between the numbered candidates instead of drawing coordinates.
"""

import math

import fitz
import numpy as np

from app.services.detection import wall_detect as wd

LEADER_MIN_LEN_FT = 0.4
LEADER_MAX_LEN_FT = 6.0
TOUCH_TOLERANCE_FT = 0.6  # how far a leader end may be from a wall face and still count as touching it
FALLBACK_REACH_FT = 3.0
AMBIGUOUS_GAP_FT = 0.25  # two walls this close in rank are too similar to call
MIN_WALL_FT = 1.5


def _point_to_wall(wall: wd.Wall, x: float, y: float) -> float:
    """Distance from a point to the wall's band (0 when the point is inside it)."""
    (ax, ay), (bx, by) = wall.endpoints()
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length2))
    return max(0.0, math.hypot(x - (ax + t * dx), y - (ay + t * dy)) - wall.thickness / 2)


def detect_page_walls(page: fitz.Page, dpi: float, ppf: float) -> tuple[list[wd.Wall], np.ndarray]:
    """Walls and the page's straight lines (x1, y1, x2, y2) in sheet-image pixels."""
    scale = dpi / 72
    lines, rects = wd.extract_lines(page, scale, None, 0.0, False, min_fill_px=ppf * 3)
    walls, _stats = wd.pair_walls(lines, rects, ppf)
    walls = [w for w in walls if w.meta.get("filled") or "stroke" not in w.meta
             or (w.meta["stroke"] >= wd.MIN_PEN_PT and w.meta.get("lum", 0) <= wd.MAX_PEN_LUM)]
    walls = [w for w in walls if (w.t1 - w.t0) >= MIN_WALL_FT * ppf]
    array = np.array([line[:4] for line in lines], dtype=float).reshape(-1, 4)
    return walls, array


def _leaders(lines: np.ndarray, centre: tuple[float, float], size: float, ppf: float) -> list[tuple[float, float, float]]:
    """Leader lines of a tag symbol: (far_x, far_y, length).

    The symbol is a polygon (usually a diamond) of short lines around the tag text. A leader is a line that starts
    exactly at one of the symbol's corners and ends outside it. Dimension and extension lines that merely pass nearby
    do not start at a corner, so they are ignored."""
    if not len(lines):
        return []
    cx, cy = centre
    ring = size * 1.7 + ppf * 0.2
    d1 = np.hypot(lines[:, 0] - cx, lines[:, 1] - cy)
    d2 = np.hypot(lines[:, 2] - cx, lines[:, 3] - cy)
    length = np.hypot(lines[:, 2] - lines[:, 0], lines[:, 3] - lines[:, 1])
    side = (d1 <= ring) & (d2 <= ring) & (length >= size * 0.4) & (length <= ring * 1.5)
    corners = np.concatenate([lines[side][:, 0:2], lines[side][:, 2:4]]) if side.any() else np.empty((0, 2))
    if not len(corners):
        return []
    tol = max(1.5, ppf * 0.06)
    ok_len = (length >= LEADER_MIN_LEN_FT * ppf) & (length <= LEADER_MAX_LEN_FT * ppf) & ~side
    found = []
    for end, other, dist_far in ((0, 2, d2), (2, 0, d1)):
        start = lines[:, end:end + 2]
        near = (np.hypot(start[:, None, 0] - corners[None, :, 0], start[:, None, 1] - corners[None, :, 1]) <= tol).any(axis=1)
        for i in np.flatnonzero(ok_len & near & (dist_far > ring * 0.9)):
            found.append((lines[i, other], lines[i, other + 1], length[i]))
    return found


def _loose_leaders(lines: np.ndarray, centre: tuple[float, float], size: float, ppf: float
                   ) -> list[tuple[float, float, float]]:
    """Fallback for symbols that are not drawn as a polygon of lines: any short line that starts next to the tag text
    and ends away from it."""
    if not len(lines):
        return []
    near = size * 1.25 + ppf * 0.15
    cx, cy = centre
    d1 = np.hypot(lines[:, 0] - cx, lines[:, 1] - cy)
    d2 = np.hypot(lines[:, 2] - cx, lines[:, 3] - cy)
    length = np.hypot(lines[:, 2] - lines[:, 0], lines[:, 3] - lines[:, 1])
    ok_len = (length >= LEADER_MIN_LEN_FT * ppf) & (length <= LEADER_MAX_LEN_FT * ppf)
    found = [(lines[i, 2], lines[i, 3], length[i]) for i in np.flatnonzero((d1 <= near) & (d2 > near + ppf * 0.3) & ok_len)]
    found += [(lines[i, 0], lines[i, 1], length[i]) for i in np.flatnonzero((d2 <= near) & (d1 > near + ppf * 0.3) & ok_len)]
    return found


def locate_wall(walls: list[wd.Wall], lines: np.ndarray, box: list[float], ppf: float) -> dict | None:
    """Pick the wall a tag at `box` (x0, y0, x1, y1 in px) points at. Returns the choice and how sure it is."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    size = max(box[2] - box[0], box[3] - box[1])
    touch = TOUCH_TOLERANCE_FT * ppf
    ranked: list[tuple[float, int, str]] = []
    for method, finder in (("leader", _leaders), ("loose_leader", _loose_leaders)):
        for x, y, length in finder(lines, (cx, cy), size, ppf):
            for index, wall in enumerate(walls):
                gap = _point_to_wall(wall, x, y)
                if gap <= touch:
                    ranked.append((gap + length * 0.001, index, method))
        if ranked:
            break
    if not ranked:
        method = "nearest"
        reach = FALLBACK_REACH_FT * ppf + size
        for index, wall in enumerate(walls):
            gap = _point_to_wall(wall, cx, cy)
            if gap <= reach:
                ranked.append((gap, index, "nearest"))
    if not ranked:
        return None
    ranked.sort()
    best_gap, best, _ = ranked[0]
    others = [(gap, index) for gap, index, _ in ranked if index != best]
    ambiguous = bool(others) and others[0][0] - best_gap <= AMBIGUOUS_GAP_FT * ppf
    return {"wall": best, "method": method, "gap_px": best_gap, "ambiguous": ambiguous,
            "candidates": [best] + [index for _, index in others[:3]]}


def wall_geometry(wall: wd.Wall) -> dict:
    """The two faces and the centerline of a wall, as sheet-image pixel paths."""
    (ax, ay), (bx, by) = wall.endpoints()
    length = math.hypot(bx - ax, by - ay) or 1.0
    nx, ny = -(by - ay) / length, (bx - ax) / length
    half = wall.thickness / 2
    face_a = [[round(ax + nx * half, 2), round(ay + ny * half, 2)], [round(bx + nx * half, 2), round(by + ny * half, 2)]]
    face_b = [[round(ax - nx * half, 2), round(ay - ny * half, 2)], [round(bx - nx * half, 2), round(by - ny * half, 2)]]
    return {"boundaries": [face_a, face_b], "centerline": [[round(ax, 2), round(ay, 2)], [round(bx, 2), round(by, 2)]]}


CONFIDENCE = {"leader": 0.9, "loose_leader": 0.7, "nearest": 0.4}
REASON = {
    "leader": "The tag's leader line touches this wall.",
    "loose_leader": "A line from the tag ends on this wall.",
    "nearest": "No leader was found; this is the wall closest to the tag.",
}


def is_vector_page(page: fitz.Page, minimum: int = 400) -> bool:
    """A page drawn with vector lines (not a scan) has hundreds of drawing objects."""
    try:
        return len(page.get_drawings()) >= minimum
    except (RuntimeError, ValueError):
        return False


def trace_tags(page: fitz.Page, dpi: float, ppf: float, tags: list[dict]) -> dict[str, dict | None]:
    """Trace the wall each tag points at. `tags` are {"id", "box"} with the box in sheet-image pixels.

    Returns one entry per tag id: None when no wall is reachable, else the wall's `boundaries` (two faces) and
    `centerline`, plus `confidence`, `reason`, `method`, `ambiguous` and, when ambiguous, `candidates` (the
    geometry of the other close walls) so a caller can ask a model to choose between them."""
    walls, lines = detect_page_walls(page, dpi, ppf)
    results: dict[str, dict | None] = {}
    for tag in tags:
        choice = locate_wall(walls, lines, tag["box"], ppf)
        if choice is None:
            results[tag["id"]] = None
            continue
        method = choice["method"]
        confidence = CONFIDENCE[method] - (0.15 if choice["ambiguous"] else 0.0)
        result = {**wall_geometry(walls[choice["wall"]]), "confidence": round(confidence, 2), "method": method,
                  "reason": REASON[method], "ambiguous": choice["ambiguous"] or method == "nearest"}
        if result["ambiguous"]:
            result["candidates"] = [wall_geometry(walls[index]) for index in choice["candidates"]]
        results[tag["id"]] = result
    return results
