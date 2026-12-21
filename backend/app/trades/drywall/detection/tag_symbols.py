"""Which tag-like words on a vector sheet are really wall tags.

A wall type tag ("1", "2a", "6C") is matched by its text. Plain digits also appear in grid bubbles,
door and section markers, keynotes and detail callouts. The text alone cannot tell them apart; the symbol
drawn around it can:

- A small circle around the text (grid bubble, door tag, section or elevation marker) is never a wall tag,
  unless the sheet's unambiguous wall tags are themselves drawn in circles.
- A number right above a sheet reference ("1" over "A-607.00") is a detail or section callout.
- Each office draws all its wall tags with one symbol. Tags with a letter ("2a", "6C") are unambiguous, so
  their most common symbol is the sheet's wall-tag symbol. Once it is known, a digits-only tag must sit in
  that symbol (a keynote hexagon or a table cell on a sheet whose wall tags are diamonds is dropped).

Symbols are often drawn as separate line pieces, and the tag sits on its wall, so the shape is read from
the short pieces close around the text, never from one closed path. Measured on four real plan sets.
"""

import math
import re
from collections import Counter, defaultdict

import fitz

CELL = 24.0  # spatial index cell, PDF points
CLOSED = ("circle", "diamond", "hexagon", "rect")


def _pieces(page: fitz.Page) -> list[tuple[str, float, float, float, float]]:
    """Every drawn piece as (kind, x0, y0, x1, y1) in unrotated page points. Curves keep their end points."""
    out = []
    for d in page.get_drawings():
        for it in d["items"]:
            op = it[0]
            if op == "l":
                out.append(("l", it[1].x, it[1].y, it[2].x, it[2].y))
            elif op == "c":
                out.append(("c", it[1].x, it[1].y, it[4].x, it[4].y))
            elif op == "re":
                r = it[1]
                out += [("l", r.x0, r.y0, r.x1, r.y0), ("l", r.x1, r.y0, r.x1, r.y1),
                        ("l", r.x1, r.y1, r.x0, r.y1), ("l", r.x0, r.y1, r.x0, r.y0)]
            elif op == "qu":
                q = it[1]
                pts = [q.ul, q.ur, q.lr, q.ll, q.ul]
                out += [("l", a.x, a.y, b.x, b.y) for a, b in zip(pts, pts[1:])]
    return out


class PieceIndex:
    def __init__(self, pieces):
        self.cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        self.pieces = pieces
        for i, (_, x0, y0, x1, y1) in enumerate(pieces):
            if math.hypot(x1 - x0, y1 - y0) > 4 * CELL:
                continue  # long lines are walls, grids or borders, never part of a tag symbol
            for cx in range(int(min(x0, x1) // CELL), int(max(x0, x1) // CELL) + 1):
                for cy in range(int(min(y0, y1) // CELL), int(max(y0, y1) // CELL) + 1):
                    self.cells[(cx, cy)].append(i)

    def near(self, x: float, y: float, r: float) -> set[int]:
        out: set[int] = set()
        for cx in range(int((x - r) // CELL), int((x + r) // CELL) + 1):
            for cy in range(int((y - r) // CELL), int((y + r) // CELL) + 1):
                out.update(self.cells.get((cx, cy), ()))
        return out


def classify(pieces, cx: float, cy: float, half: float, h: float) -> str:
    """Shape of the symbol around a word centred at (cx, cy). half: half the word's longer side."""
    reach = half + 1.6 * h
    inner = max(0.0, 0.35 * half)
    curves, sides, ring = [], Counter(), []
    for kind, x0, y0, x1, y1 in pieces:
        d0, d1 = math.hypot(x0 - cx, y0 - cy), math.hypot(x1 - cx, y1 - cy)
        if d0 > reach or d1 > reach or (d0 < inner and d1 < inner):
            continue  # outside the symbol, or the glyphs of the text itself
        if math.hypot(x1 - x0, y1 - y0) < 0.12 * h:
            continue
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        if kind == "c":
            curves.append(math.atan2(my - cy, mx - cx))
        else:
            sides[round(math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180 / 15) * 15 % 180] += 1
            ring.append((math.atan2(my - cy, mx - cx), math.hypot(mx - cx, my - cy)))
    # A circle: curve pieces on most sides of the text (a door swing arc covers one side only) ...
    if len(curves) >= 3 and len({round(math.degrees(a) % 360 / 90) % 4 for a in curves}) >= 3:
        return "circle"
    # ... or a circle drawn as many short straight pieces at an even distance all round the text.
    if len(ring) >= 8 and len(sides) >= 5:
        dists = [d for _, d in ring]
        mean = sum(dists) / len(dists)
        quads = {round(math.degrees(a) % 360 / 90) % 4 for a, _ in ring}
        if len(quads) == 4 and max(abs(d - mean) for d in dists) < 0.35 * mean:
            return "circle"
    if not sides:
        return "none"
    diag, hexa, axis = sides[45] + sides[135], sides[30] + sides[60] + sides[120] + sides[150], sides[0] + sides[90]
    # Tag symbols often carry a leader line; judge by the edges, not by every piece.
    if sides[45] and sides[135] and diag >= 3 and diag >= hexa:
        return "diamond"
    if hexa >= 3 and (sides[60] and sides[120] or sides[30] and sides[150]):
        return "hexagon"
    if set(sides) == {0, 90} and sides[0] >= 2 and sides[90] >= 2:
        return "rect"
    return "open"  # stray pieces or a wall passing by: no closed symbol


SHEET_REF = re.compile(r"^[A-Z]{1,2}-?\d{1,3}(\.\d{1,2})?[A-Z]?$")


def tag_words(page: fitz.Page, scale: float, tag_keys: set[str], key, fix=lambda t: t
              ) -> tuple[list[tuple[float, float, str]], dict]:
    """Words whose text is a wall type tag and whose symbol fits the sheet's wall-tag symbol.
    Returns ([(x, y, text)] in sheet pixels, stats). key: the tag key function used for matching;
    fix: the text cleanup used for page words."""
    m = (page.rotation_matrix if page.rotation else fitz.Identity) * fitz.Matrix(scale, scale)
    words = [(*w[:4], fix(w[4])) for w in page.get_text("words")]
    cands = [w for w in words if key(w[4]) in tag_keys]
    stats = {"candidates": len(cands), "kept": 0, "dropped": {}, "symbol": None}
    if not cands:
        return [], stats
    refs = [((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) for w in words if SHEET_REF.match(w[4].strip()) and "." in w[4]]
    index = PieceIndex(_pieces(page))
    shaped = []
    for w in cands:
        r = fitz.Rect(w[:4])
        h = max(min(r.height, r.width * 3), 1.0)
        cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
        half = max(r.width, r.height) / 2
        # A number over a sheet reference ("1" above "A-607.00") is a detail or section callout.
        if any(abs(x - cx) < 2.5 * h and 0 < y - cy < 2.5 * h for x, y in refs):
            shaped.append((w, "callout"))
            continue
        near = [index.pieces[i] for i in index.near(cx, cy, half + 1.6 * h)]
        shaped.append((w, classify(near, cx, cy, half, h)))

    def lettered(w) -> bool:
        return any(ch.isalpha() for ch in key(w[4]))

    # The sheet's wall-tag symbol is learned only from unambiguous tags (with a letter). Digits-only tags
    # cannot teach it: on a real sheet the keynote hexagons outnumbered the plain-text wall tags, and
    # numbers in rectangles are mostly table cells. Without lettered tags only circles and callouts go.
    by_letter = Counter(s for w, s in shaped if lettered(w) and s in CLOSED)
    total = sum(by_letter.values())
    symbol = None
    if total >= 3 and by_letter.most_common(1)[0][1] >= 0.6 * total:
        symbol = by_letter.most_common(1)[0][0]
    stats["symbol"] = symbol

    out, dropped = [], Counter()
    for w, s in shaped:
        if s == "callout":
            dropped["callout"] += 1
            continue
        if s == "circle" and symbol != "circle":
            dropped["in_circle"] += 1
            continue
        # A digits-only tag must sit in the sheet's wall-tag symbol once that symbol is known.
        if not lettered(w) and symbol and s != symbol:
            dropped["not_in_" + symbol] += 1
            continue
        r = fitz.Rect(w[:4]) * m
        out.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, w[4]))
    stats["kept"], stats["dropped"] = len(out), dict(dropped)
    return out, stats
