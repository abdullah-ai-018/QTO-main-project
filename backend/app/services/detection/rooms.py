"""Find rooms (ceiling areas) from detected walls, without any ML.

1. Paint every detected wall onto a blank mask at its real thickness.
2. Close door openings: where two walls on the same line stop with a gap of up to DOOR_GAP_FT
   between them, paint the gap too (detected walls stop at doors, so rooms would leak through).
3. Every enclosed blank region is a room. Regions touching the edge of the work area are outside
   the building and dropped. Tiny regions (chases, wall cavities) are dropped too.
4. Trace each room's outline (inside faces of its walls) and simplify it to a polygon.
5. Room name: the drawing text inside the polygon (vector sheets only).

The polygon is the inside face of the walls, which is what ceiling board covers.
"""

import math
import re

import cv2
import numpy as np

DOOR_GAP_FT = 6.5  # widest opening closed off (a pair of 3'-0" doors)
MIN_ROOM_SQFT = 12
ANGLE_TOL = 2.0
NAME_WORD = re.compile(r"^(?:[A-Za-z][A-Za-z&/.-]{1,}|\d{3,4}[A-Z]?)$")
# OCR often joins a room name and its number ("OFFICE101"): read it as the two words it is.
GLUED_ROOM = re.compile(r"^([A-Za-z]{3,})(\d{3,4}[A-Z]?)$")
NOISE = {"S.F.", "SF", "SQ", "FT", "UP", "DN", "TYP", "TYP.", "AFF", "CFM", "EQ", "EQ.", "CLR", "MIN", "MAX", "ADA", "HWH", "UAP"}


def _geom(w: dict):
    (x1, y1), (x2, y2) = w["points"]
    ang = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180
    a = math.radians(ang)
    u, n = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    t1, t2 = x1 * u[0] + y1 * u[1], x2 * u[0] + y2 * u[1]
    off = ((x1 + x2) / 2) * n[0] + ((y1 + y2) / 2) * n[1]
    return ang, u, n, off, min(t1, t2), max(t1, t2)


def door_bridges(walls: list[dict], ppf: float) -> list[tuple[tuple[float, float], tuple[float, float], float]]:
    """Segments that close openings between collinear walls: [(p, q, thickness_px)]."""
    g = [_geom(w) for w in walls]
    max_gap = DOOR_GAP_FT * ppf
    out = []
    for i, (ai, ui, ni, oi, s0, s1) in enumerate(g):
        thk_i = walls[i]["thickness_in"] / 12 * ppf
        best = None
        for j, (aj, _, _, oj, r0, r1) in enumerate(g):
            if i == j:
                continue
            d_ang = abs(ai - aj)
            if min(d_ang, 180 - d_ang) > ANGLE_TOL or d_ang > 90:
                continue
            thk_j = walls[j]["thickness_in"] / 12 * ppf
            if abs(oi - oj) > max(thk_i, thk_j):
                continue
            gap = r0 - s1  # j starts after i ends
            if 0 < gap <= max_gap and (best is None or gap < best[0]):
                best = (gap, j)
        if best:
            gap, j = best
            t0, t1 = s1, s1 + gap
            p = (ui[0] * t0 + ni[0] * oi, ui[1] * t0 + ni[1] * oi)
            q = (ui[0] * t1 + ni[0] * oi, ui[1] * t1 + ni[1] * oi)
            out.append((p, q, max(thk_i, walls[j]["thickness_in"] / 12 * ppf)))
    return out


def detect_rooms(walls: list[dict], size: tuple[int, int], ppf: float, rect_px: list[float] | None = None,
                 words: list[tuple[float, float, str]] | None = None) -> dict:
    W, H = size
    stats = {"walls_used": len(walls)}
    if not walls:
        return {"rooms": [], "stats": {**stats, "rooms": 0}}
    if rect_px:
        x0, y0, x1, y1 = rect_px
    else:
        xs = [p[0] for w in walls for p in w["points"]]
        ys = [p[1] for w in walls for p in w["points"]]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    pad = max(10, int(ppf))  # keep a ring of "outside" around the building
    x0, y0 = max(0, int(x0) - pad), max(0, int(y0) - pad)
    x1, y1 = min(W, int(x1) + pad), min(H, int(y1) + pad)
    w_, h_ = x1 - x0, y1 - y0
    if w_ < 10 or h_ < 10:
        return {"rooms": [], "stats": {**stats, "rooms": 0}}

    mask = np.zeros((h_, w_), np.uint8)

    def paint(p, q, thk):
        cv2.line(mask, (int(round(p[0] - x0)), int(round(p[1] - y0))), (int(round(q[0] - x0)), int(round(q[1] - y0))),
                 255, max(2, int(round(thk))), lineType=cv2.LINE_8)

    for w in walls:
        (a, b) = w["points"]
        paint(a, b, w["thickness_in"] / 12 * ppf)
    bridges = door_bridges(walls, ppf)
    for p, q, thk in bridges:
        paint(p, q, thk)
    stats["openings_closed"] = len(bridges)
    # Walls meet at corners with their centerlines snapped; a small dilation seals hairline gaps.
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))

    free = (mask == 0).astype(np.uint8)
    n, labels, st, _ = cv2.connectedComponentsWithStats(free, connectivity=4)
    rooms = []
    area_px_total = w_ * h_
    for i in range(1, n):
        x, y, bw, bh, area = st[i]
        if x == 0 or y == 0 or x + bw >= w_ or y + bh >= h_:
            continue  # touches the work-area edge: outside the building
        sqft = area / ppf ** 2
        if sqft < MIN_ROOM_SQFT or area > 0.8 * area_px_total:
            continue
        m = 3  # room for the outline to grow
        comp = np.zeros((bh + 2 * m, bw + 2 * m), np.uint8)
        comp[m:m + bh, m:m + bw] = labels[y:y + bh, x:x + bw] == i
        # Grow back the sealing dilation (1 px) plus half a pixel lost by tracing pixel centres,
        # so the outline sits on the wall faces.
        comp = cv2.dilate(comp, np.ones((5, 5), np.uint8))
        x, y = x - m, y - m
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            continue
        c = max(contours, key=cv2.contourArea)
        poly = cv2.approxPolyDP(c, max(1.5, ppf * 0.15), True).reshape(-1, 2)
        if len(poly) < 3:
            continue
        pts = [[float(px + x + x0), float(py + y + y0)] for px, py in poly]
        pts = [[round(a, 1), round(b, 1)] for a, b in rectify(pts, max_shift=ppf * 0.5)]
        area_ft = abs(cv2.contourArea(np.array(pts, np.float32))) / ppf ** 2
        name = _name(pts, words or [])
        rooms.append({"points": pts, "area_sqft": round(area_ft, 1), "name": name})

    rooms.sort(key=lambda r: (r["points"][0][1] // max(1, ppf * 10), r["points"][0][0]))
    stats["rooms"] = len(rooms)
    stats["total_sqft"] = round(sum(r["area_sqft"] for r in rooms), 1)
    return {"rooms": rooms, "stats": stats}


def rectify(pts: list[list[float]], tol_deg: float = 3.0, max_shift: float = 10.0) -> list[list[float]]:
    """Square up a traced outline.

    Pixel tracing leaves edges a fraction of a degree off and corners rounded by a pixel or two.
    Each edge becomes a line through its midpoint; edges within `tol_deg` of horizontal or vertical
    get exactly that direction, others keep their own. Every corner is then rebuilt as the
    intersection of its two edge lines (Cramer's rule on p1 + t·d1 = p2 + s·d2). A corner that would
    move more than `max_shift` px (nearly parallel edges) keeps its traced position.
    """
    n = len(pts)
    if n < 4:
        return pts
    lines = []
    for i in range(n):
        (ax, ay), (bx, by) = pts[i], pts[(i + 1) % n]
        dx, dy = bx - ax, by - ay
        L = math.hypot(dx, dy) or 1.0
        ang = math.degrees(math.atan2(dy, dx)) % 180
        if min(ang, 180 - ang) <= tol_deg:
            d = (1.0, 0.0)
        elif abs(ang - 90) <= tol_deg:
            d = (0.0, 1.0)
        else:
            d = (dx / L, dy / L)
        lines.append(((ax + bx) / 2, (ay + by) / 2, d))
    out = []
    for i in range(n):
        x1, y1, (u1, v1) = lines[i - 1]  # edge ending at corner i
        x2, y2, (u2, v2) = lines[i]      # edge starting at corner i
        det = u1 * v2 - v1 * u2
        if abs(det) < 1e-6:  # parallel edges: no unique corner
            out.append(pts[i])
            continue
        t = ((x2 - x1) * v2 - (y2 - y1) * u2) / det
        q = [x1 + t * u1, y1 + t * v1]
        out.append(q if math.dist(q, pts[i]) <= max_shift else pts[i])
    return out


def _name(pts: list[list[float]], words: list[tuple[float, float, str]]) -> str:
    if not words:
        return ""
    contour = np.array(pts, np.float32)
    inside = [(y, x, t) for x, y, t in words if cv2.pointPolygonTest(contour, (float(x), float(y)), False) > 0]
    if not inside:
        return ""
    inside.sort(key=lambda w: (round(w[0] / 8), w[1]))
    # Keep words and room numbers; drop dimensions (3'-0"), areas (S.F.), symbols and stray digits.
    spaced = [GLUED_ROOM.sub(r"\1 \2", t) for _, _, t in inside]
    keep = [t for t in spaced if NAME_WORD.match(t) or " " in t and all(NAME_WORD.match(p) for p in t.split())]
    keep = [t for t in keep if t.upper() not in NOISE]
    keep = list(dict.fromkeys(keep))  # each word once
    return " ".join(keep[:5])[:60]
