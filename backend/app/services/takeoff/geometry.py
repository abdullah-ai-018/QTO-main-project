"""Lengths and areas from points in sheet-image pixels.

Areas use Shapely (GEOS) so that the hard cases are exact:
- an outline that crosses itself (a "bowtie") is split into its real pieces instead of letting the
  shoelace formula cancel the lobes against each other;
- overlapping cutouts are unioned first, so the overlap is taken off once, not twice;
- a cutout that pokes outside its area only removes the part inside.
"""

import math

from shapely import make_valid
from shapely.geometry import Polygon
from shapely.ops import unary_union

MIN_POINTS = {"linear": 2, "area": 3, "count": 1}
MIN_AREA_PX = 1.0  # a degenerate sliver (all points on one line) has no area


def polyline_length(points: list[list[float]]) -> float:
    return sum(math.dist(points[i], points[i + 1]) for i in range(len(points) - 1))


def polygon_area(points: list[list[float]]) -> float:
    """Shoelace formula. Points do not need to repeat the first point. Only right for simple polygons."""
    n = len(points)
    s = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def to_polygon(points: list[list[float]]):
    """A valid Shapely geometry for an outline; self-crossing outlines become a MultiPolygon of their lobes."""
    poly = Polygon(points)
    return poly if poly.is_valid else make_valid(poly)


def net_area(points: list[list[float]], holes: list[list[list[float]]] | None = None) -> float:
    """Area in px²: the outline minus the union of its cutouts."""
    shape = to_polygon(points)
    if holes:
        cut = unary_union([to_polygon(h) for h in holes if len(h) >= 3])
        shape = shape.difference(cut)
    return float(shape.area)


def validate_points(kind: str, points: list[list[float]]) -> str | None:
    if any(len(p) != 2 or not all(math.isfinite(v) for v in p) for p in points):
        return "Each point must be [x, y] with finite numbers"
    if len(points) < MIN_POINTS[kind]:
        return f"A {kind} item needs at least {MIN_POINTS[kind]} points"
    if kind == "area":
        poly = Polygon(points)
        # Check the repaired shape's size: a bowtie's signed lobes cancel in the raw area.
        if (poly if poly.is_valid else make_valid(poly)).area < MIN_AREA_PX:
            return "The area has no size: its corners lie on one line"
        if not poly.is_valid:
            return "The outline crosses itself. Move the corners so the edges do not cross."
    return None


def compute_quantity(kind: str, points: list[list[float]], pixels_per_foot: float | None,
                     holes: list[list[list[float]]] | None = None) -> float | None:
    """Return feet (linear), square feet (area, minus cutouts) or count. None when the sheet has no scale."""
    if kind == "count":
        return float(len(points))
    if not pixels_per_foot:
        return None
    if kind == "linear":
        return polyline_length(points) / pixels_per_foot
    return max(net_area(points, holes), 0.0) / (pixels_per_foot**2)


def validate_holes(points: list[list[float]], holes: list[list[list[float]]]) -> str | None:
    """Each cutout: a valid polygon that lies (almost) entirely inside the area, together not the whole area."""
    outer = to_polygon(points)
    for h in holes:
        err = validate_points("area", h)
        if err:
            return f"Cutout: {err}"
        hole = Polygon(h)
        # Allow a hairline overhang from snapping to the outline; reject cutouts drawn somewhere else.
        if hole.difference(outer).area > 0.02 * hole.area:
            return "A cutout must be inside its area"
    if net_area(points, holes) < MIN_AREA_PX:
        return "Cutouts cannot cover the whole area"
    return None
