"""One room outline with two floors: split it where the drawing draws the line between them.

A lobby tiled around a carpeted waiting area has no wall between the two, only a finish line, so the room search returns
one outline. When a second floor code is written inside it, the area closed around that code by the drawing's dark lines
is cut out as its own piece. Nothing is split when those lines do not close an area."""

import math

import cv2
import numpy as np
from shapely.geometry import Point, Polygon

from app.trades.flooring.rooms import _leaders, _segments

DARK = 0.3              # finish lines are drawn dark; hatching and tile grids are grey and lighter
CELLS = 24.0            # raster cells a foot
MIN_PART_SF = 20.0      # a smaller closed shape is a tag, a table or a symbol
MAX_SHARE = 0.8         # a part this much of the room is the room itself: the line did not close


def _as_polygon(shape):
    """The one polygon that makes up nearly all of `shape`, or None."""
    parts = [p for p in getattr(shape, "geoms", [shape]) if isinstance(p, Polygon) and not p.is_empty]
    if not parts:
        return None
    biggest = max(parts, key=lambda p: p.area)
    return biggest if biggest.area >= 0.95 * sum(p.area for p in parts) else None


def split(page, dpi: float, ppf: float, points: list, at: tuple[float, float]):
    """(rest, part, finish line LF) of the outline `points` (sheet pixels), the part being the area around `at`,
    or None. The rest and the part are outlines in sheet pixels."""
    room = Polygon(np.array(points) / ppf)
    if not room.is_valid or room.area < 2 * MIN_PART_SF:
        return None
    segs, widths, fills, curves, _cut = _segments(page, dpi / 72 / ppf, light=DARK)
    segs = segs[_leaders(segs, widths, fills)]
    if curves:
        segs = np.vstack([segs, np.array(curves)])
    x0, y0, x1, y1 = room.bounds
    size = (int((y1 - y0) * CELLS) + 3, int((x1 - x0) * CELLS) + 3)

    def cell(p):
        return (int(round((p[0] - x0) * CELLS)) + 1, int(round((p[1] - y0) * CELLS)) + 1)

    free = np.zeros(size, np.uint8)
    cv2.fillPoly(free, [np.array([cell(p) for p in room.exterior.coords], np.int32)], 1)
    # Every dark stroke, however short: the rounded corner of a finish line is a run of tiny pieces.
    lo, hi = np.minimum(segs[:, :2], segs[:, 2:]), np.maximum(segs[:, :2], segs[:, 2:])
    near = (hi[:, 0] >= x0) & (lo[:, 0] <= x1) & (hi[:, 1] >= y0) & (lo[:, 1] <= y1)
    for a, b, c, d in segs[near]:
        cv2.line(free, cell((a, b)), cell((c, d)), 0, 2)

    count, labels = cv2.connectedComponents(free, connectivity=4)
    target, best = cell((at[0] / ppf, at[1] / ppf)), None
    for i in range(1, count):
        contours, _h = cv2.findContours((labels == i).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        outer = max(contours, key=cv2.contourArea)
        area = cv2.contourArea(outer) / CELLS ** 2
        if area >= MIN_PART_SF and cv2.pointPolygonTest(outer, (float(target[0]), float(target[1])), False) > 0:
            if best is None or area < best[0]:
                best = (area, outer)
    if best is None or best[0] > MAX_SHARE * room.area:
        return None
    ring = cv2.approxPolyDP(best[1], 0.15 * CELLS, True).reshape(-1, 2)
    if len(ring) < 3:
        return None
    # Out to the middle of the lines that close it.
    part = Polygon([((x - 1) / CELLS + x0, (y - 1) / CELLS + y0) for x, y in ring]).buffer(1.5 / CELLS, join_style=2)
    part = _as_polygon(part.intersection(room))
    rest = part and _as_polygon(room.difference(part.buffer(0.02, join_style=2)))
    if not rest or rest.interiors or part.interiors or rest.area < MIN_PART_SF:
        return None  # an island inside the room needs a cutout, which an outline cannot carry
    line = part.exterior.difference(room.exterior.buffer(0.35)).length
    if math.isclose(line, 0.0):
        return None

    def outline(shape):
        return [[round(x * ppf, 1), round(y * ppf, 1)] for x, y in shape.simplify(0.1).exterior.coords[:-1]]

    return outline(rest), outline(part), round(line, 1)
