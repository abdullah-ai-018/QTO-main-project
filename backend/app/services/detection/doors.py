"""Count doors on vector floor plans by their swing arcs, without any ML.

A door is drawn as a leaf (straight line from the hinge) and a swing arc (about a quarter circle
from the leaf's free end back to the wall). We read every curve from the PDF, join curves that
continue each other into arcs, fit a circle, and keep arcs that:
  - are close to circular,
  - sweep 60 to 120 degrees,
  - have a radius of a door leaf (1'-6" to 4'-6").
The circle centre is the hinge; the radius is the leaf width. Two arcs whose free ends meet with
hinges a door-pair apart are one double door. A leaf line from the hinge confirms the door.

Scanned sheets have no curves to read, so doors are not counted there.
"""

import math

import fitz
import numpy as np

MIN_LEAF_FT, MAX_LEAF_FT = 1.5, 4.5
MIN_SWEEP, MAX_SWEEP = 60.0, 120.0


def _bezier(p0, p1, p2, p3, n=8):
    out = []
    for k in range(n + 1):
        t = k / n
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3
        out.append((a * p0.x + b * p1.x + c * p2.x + d * p3.x, a * p0.y + b * p1.y + c * p2.y + d * p3.y))
    return out


def _fit_circle(pts: np.ndarray):
    """Algebraic least-squares circle fit. Returns (cx, cy, r, rms error)."""
    x, y = pts[:, 0], pts[:, 1]
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    b = x ** 2 + y ** 2
    (cx, cy, c), *_ = np.linalg.lstsq(A, b, rcond=None)
    r = math.sqrt(max(c + cx ** 2 + cy ** 2, 0))
    err = float(np.sqrt(np.mean((np.hypot(x - cx, y - cy) - r) ** 2)))
    return float(cx), float(cy), r, err


def _arcs(page: fitz.Page, m: fitz.Matrix) -> list[list[tuple[float, float]]]:
    """Point samples of every chain of connected curves, in image px."""
    out = []
    for d in page.get_drawings():
        chain: list[tuple[float, float]] = []
        last = None
        for it in d["items"]:
            if it[0] == "c":
                p0, p1, p2, p3 = (q * m for q in it[1:5])
                pts = _bezier(p0, p1, p2, p3)
                if last is not None and math.dist(last, pts[0]) < 1.0:
                    chain.extend(pts[1:])
                else:
                    if len(chain) > 3:
                        out.append(chain)
                    chain = list(pts)
                last = pts[-1]
            else:
                if len(chain) > 3:
                    out.append(chain)
                chain, last = [], None
        if len(chain) > 3:
            out.append(chain)
    return out


def _lines(page: fitz.Page, m: fitz.Matrix) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    out = []
    for d in page.get_drawings():
        for it in d["items"]:
            if it[0] == "l":
                a, b = it[1] * m, it[2] * m
                out.append(((a.x, a.y), (b.x, b.y)))
    return out


def detect_doors(page: fitz.Page, dpi: float, ppf: float, rect_px: list[float] | None = None) -> dict:
    scale = dpi / 72
    m = (page.rotation_matrix if page.rotation else fitz.Identity) * fitz.Matrix(scale, scale)
    clip = fitz.Rect(*rect_px) if rect_px else None
    arcs = _arcs(page, m)
    stats = {"curves": len(arcs)}

    leaves = []
    for pts in arcs:
        arr = np.array(pts)
        cx, cy, r, err = _fit_circle(arr)
        if not (MIN_LEAF_FT * ppf <= r <= MAX_LEAF_FT * ppf) or err > 0.08 * r:
            continue
        a0 = math.atan2(arr[0, 1] - cy, arr[0, 0] - cx)
        a1 = math.atan2(arr[-1, 1] - cy, arr[-1, 0] - cx)
        sweep = abs(math.degrees((a1 - a0 + math.pi) % (2 * math.pi) - math.pi))
        if not (MIN_SWEEP <= sweep <= MAX_SWEEP):
            continue
        if clip and not clip.contains(fitz.Point(cx, cy)):
            continue
        leaves.append({"hinge": (cx, cy), "r": r, "ends": [tuple(arr[0]), tuple(arr[-1])]})
    stats["arcs"] = len(leaves)

    # Same arc drawn twice (common in CAD exports): keep one.
    uniq = []
    for lf in leaves:
        if not any(math.dist(lf["hinge"], u["hinge"]) < 0.1 * lf["r"] and abs(lf["r"] - u["r"]) < 0.1 * lf["r"]
                   for u in uniq):
            uniq.append(lf)
    leaves = uniq

    # A leaf line from the hinge to one end confirms the door; the other end is on the wall line.
    lines = _lines(page, m)
    for lf in leaves:
        tol = 0.12 * lf["r"]
        lf["leaf_line"] = False
        lf["closed_end"] = None
        for a, b in lines:
            for h, e in ((a, b), (b, a)):
                if math.dist(h, lf["hinge"]) < tol:
                    for k, end in enumerate(lf["ends"]):
                        if math.dist(e, end) < tol:
                            lf["leaf_line"] = True
                            lf["closed_end"] = lf["ends"][1 - k]
            if lf["leaf_line"]:
                break

    # Pair leaves into double doors: free ends meet, hinges about r1 + r2 apart.
    used, doors = set(), []
    for i, a in enumerate(leaves):
        if i in used:
            continue
        mate = None
        for j in range(i + 1, len(leaves)):
            b = leaves[j]
            if j in used:
                continue
            span = math.dist(a["hinge"], b["hinge"])
            if abs(span - (a["r"] + b["r"])) > 0.15 * (a["r"] + b["r"]):
                continue
            if min(math.dist(p, q) for p in a["ends"] for q in b["ends"]) < 0.25 * min(a["r"], b["r"]):
                mate = j
                break
        if mate is not None:
            b = leaves[mate]
            used.update({i, mate})
            at = ((a["hinge"][0] + b["hinge"][0]) / 2, (a["hinge"][1] + b["hinge"][1]) / 2)
            doors.append(_door(at, a["r"] + b["r"], ppf, "double", a["leaf_line"] and b["leaf_line"]))
        else:
            used.add(i)
            if a["closed_end"]:
                h, e = a["hinge"], a["closed_end"]
                at = ((h[0] + e[0]) / 2, (h[1] + e[1]) / 2)  # middle of the opening
            else:
                (x0, y0), (x1, y1) = a["ends"]
                at = ((x0 + x1) / 2, (y0 + y1) / 2)
            doors.append(_door(at, a["r"], ppf, "single", a["leaf_line"]))

    doors.sort(key=lambda d: (round(d["at"][1] / ppf / 10), d["at"][0]))
    stats["doors"] = len(doors)
    stats["double"] = sum(d["kind"] == "double" for d in doors)
    return {"doors": doors, "stats": stats}


def _door(at, width_px: float, ppf: float, kind: str, leaf_line: bool) -> dict:
    width_in = width_px / ppf * 12
    return {
        "at": [round(float(at[0]), 1), round(float(at[1]), 1)],
        "width_in": int(round(width_in / 2) * 2),  # nearest 2", doors come in 2" steps
        "kind": kind,
        "leaf_line": bool(leaf_line),
    }
