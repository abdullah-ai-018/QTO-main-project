"""Steps 4, 5 and 6: rooms from a plan's vector line work, with their printed number and name. No AI.

1. Clean. Keep solid, dark straight lines. Dashed, light grey and very short lines go; evenly repeated lines (tile
   grids, stair treads, hatching, table rows) go, and so do the leader lines that run from a filled arrowhead.
2. Walls. Two parallel lines 2.5 to 14 inches apart are the faces of a wall; solid filled shapes are walls too.
   Single lines (dimensions, leaders, most furniture and fixtures) are not.
3. Doors. A quarter circle of 1.8 to 4.2 ft radius is a door swing: the opening it swings across is closed and counted.
   A short break between two pieces of wall on one line is closed as well, and flagged. A glass partition or storefront
   (two or more lines too close together to be a wall's faces) closes its side of a room like a wall does.
4. Rooms. Every enclosed blank region is a candidate. It gets the room name and number printed inside it.
5. Repairs, all flagged or scored for what they are:
   - A toilet room cut up by fixtures and stall partitions is measured again from the heaviest pen only.
   - One outline holding several rooms is divided at its narrow openings; an open plan is kept whole.
   - A crossed-out outline is a shaft or a void, and an outline named as outdoor space is not an interior floor.

Work is done in feet and on a mask of at most MASK_MAX pixels a side, so memory stays bounded on any sheet size.
Nothing is invented: a label with no outline is returned in `unplaced_labels`, and an outline with no label says so."""

import math
import re
from collections import defaultdict

import cv2
import numpy as np
from shapely.geometry import Polygon

from app.services.detection.rooms import rectify
from app.services.documents.search import page_lines
from app.trades.flooring.contract import Room, RoomsResult
from app.trades.flooring.estimating import DOOR_WIDTH_DEFAULT_FT

# Lengths in feet.
MIN_WALL, MAX_WALL = 2.5 / 12, 14 / 12     # distance between the two faces of a wall
THICK_WALL = 18 / 12                         # ... and of a wall drawn with the cut pen on both faces
MIN_FACE = 0.8                             # shortest line that can be a wall face
SAME_WAY = 4                               # tenths of a degree: lines this close in direction run the same way
MIN_OVERLAP = 0.8
JOIN_GAP = 2 / 12                          # collinear pieces this close are one line
MAX_WINDOW = 16.0                          # widest glazed break closed, when lines are drawn across it
MAX_OPENING = 6.5                          # widest break closed between two pieces of wall
DOOR_RADIUS = (1.8, 4.2)
MAX_JOG = 2.0                              # longest line that closes a step in a wall
MIN_DASHES, MAX_DASH_GAP = 5, 1.5           # a dashed line held as separate pieces
MIN_ROOM_SF = 5.0                          # a labelled room (a 4' x 2' closet, less its wall lines, is under 8)
MIN_BLANK_SF = 25.0                        # an outline with no label must be at least this
PX_PER_FT, MASK_MAX = 24.0, 5000
MAX_PATHS = 400_000
MAX_ROOMS = 250
HEAVY_PT = 0.4                             # a pen at least this wide is what walls are drawn with, where pens differ
CUT_PT = 0.7                               # the pen of walls cut through, on sheets that have one
NECK_FT = (1.75, 2.25)                     # half widths of the openings a merged outline is divided at
MAX_CUT, MAX_OPEN_CUT = 5.0, 3.2           # longest dividing line kept: between any two rooms, between open-plan ones
TINY_RESTROOM = 40.0                       # a toilet room smaller than this may only be a pocket among its fixtures
MAX_PANE = 0.3                             # widest glass partition: its outer lines are closer than a wall's two faces
GLASS_APART = 0.03                         # two lines this far apart or more are two: the faces of glass or of its frame
MAX_FRAME = 0.6                            # deepest storefront frame; more lines than that side by side are hatching
MAX_POST = 0.75                            # widest frame post between two panels of one glass line
MIN_PANE = 2.0                             # shortest length of glass that closes anything
MAX_LEAF = 4.5                             # widest door between the end of a glass panel and a wall it meets
MULLION = 1.25                             # longest break closed between the end of a wall and the glass it runs to
SYMBOL_FT = 0.7                             # a filled shape this small both ways is a symbol
SILL_PEN, SILL_DEPTH, SILL_MIN_SIDE = 0.6, (1.2, 2.2), 8.0  # a sill: a heavy line this far inside a long side
MIN_GLASS_SIDE = 3.0                       # shortest run of glass along a room's side that may hold its door
CIRCULATION = {"LOBBY", "CORRIDOR", "CORR", "HALL", "HALLWAY", "VESTIBULE", "VEST", "FOYER", "RECEPTION", "WAITING"}
NO_DOOR_ASSUMED = re.compile(r"\b(?:ELEV|ELEVATOR|STAIRS?|TERRACE|BALCONY|PATIO|ROOF|YARD|SHAFT)\b")
DIMENSION_PT = 0.5                         # dimension lines are drawn with a pen no wider than this
NO_OUTLINE = "printed room name(s) have no outline of their own."
MAX_TICK, TICK_REACH, FIGURE_REACH, FIGURE_BREAK = 1.6, 0.2, 1.0, 2.0  # a dimension's end slash; how near its figure is written
ARROW_SIDE = 1.0                           # longest side of a filled arrowhead
POCHE = 0.55                               # fill darker than this is solid: a wall or column, black or mid grey poche
LIGHT = 0.66                               # line colour lighter than this is background (hatch, existing, furniture)

NAME_KEYS = re.compile(
    r"\b(?:ROOM|RM|REST\s?ROOM|TOILET|WC|BATH(?:ROOM)?|LAV(?:ATORY)?|SHOWER|LOCKERS?|BED\s?ROOM|LIVING|DINING|KITCHEN(?:ETTE)?|"
    r"KIT'?(?:TE(?:TTE)?|ETTE)|CLOSET|CL|PANTRY|PAN|FOYER|HALL(?:WAY)?|CORRIDOR|CORR|LOBBY|VESTIBULE|VEST|OFFICE|CONF(?:ERENCE)?|"
    r"STORAGE|STOR|STORE|RETAIL|ELEC(?:TRICAL)?|MECH(?:ANICAL)?|TELE(?:COM)?|IT|IDF|MDF|JANITOR'?S?|J\.?C\.?|UTILITY|LAUNDRY|"
    r"STAIRS?|ELEV(?:ATOR)?|MAIL|TRASH|REFUSE|COMPACTOR|BOILER|METER|PUMP|OFFICES|WORKSHOP|BREAK|PANTRY|RECEPTION|"
    r"WAITING|LOUNGE|GYM|FITNESS|CLASSROOM|LIBRARY|PRINT|COPY|FILE|FOCUS|PHONE|HUDDLE|MEETING|FACILITY|SUITE|COMMUNITY|"
    r"BREAKROOM|WORKROOM|MAILROOM|STOREROOM|CLOS|TELLER|VAULT|EQUIPMENT|TECHNICAL|SUPPORT|GUARD|FREIGHT|ENTRY|GARAGE|BASEMENT|CELLAR|AREA|CHAPEL|NURSE|EXAM|LIN|LINEN|"
    r"TERRACE|BALCONY|PATIO)\b")
NOT_A_NAME = re.compile(
    r"\b(?:PLANS?|NOTES?|LEGEND|SCHEDULE|SEE|REFER|TYP\.?|PROVIDE|NEW|EXIST(?:ING)?|FINISH(?:ED)?|WALL|PARTITION|DOOR|TILE|"
    r"COUNTER|ABOVE|BELOW|LINE|LOT|ADJACENT|APARTMENT|UNIT|OCCUPAN\w*|MAX|PERSONS?|GROUP|SPANS?|SLAB|SINK|SCALE|FLOOR|"
    r"RATED|HOUR|CEILING|THE|TO|COMPLY|BUILDING|STREET|AVENUE|NAME|NUMBER|NOT|ROOM\s+AREA|LIGHT|VENT|REQ\.?|SECURITY|INFORMATION|SUITE|THRESHOLD)\b")
# A room number: digits, or three or more digits with a letter. "D-10" and "6A" are door and partition tags.
NUMBER = re.compile(r"^(?:\d{1,4}|\d{3,4}[A-Z]|[A-Z]\d{3})$")
FIGURE = re.compile(r"""^\(?\s*\d+\s*(?:'|FT\b)(?:\s*-?\s*\d+(?:\s+\d+/\d+)?\s*"?)?|^\d+(?:\s+\d+/\d+)?\s*"\s*$""")  # 10'-3", 8'
TAG = re.compile(r"(?<![A-Z])[A-Z]{1,2}-\d{1,3}[A-Z]?\b")
AREA_TEXT = re.compile(r"^(?:AREA\s*[:=]\s*)?\(?\s*([\d,]+(?:\.\d+)?)\s*(?:SF|S\.F\.?|SQ\.?\s*FT\.?)\s*\)?$")
STALL_DOOR_FT, SMALL_ROOM_SF, MANY_DOORS = 2.2, 25, 5
SHORT_NAMES = {"L", "B", "K", "LR", "BR", "DR", "DA", "KIT", "BA"}  # names only when an area is printed under them
RESTROOM = re.compile(r"\b(?:REST\s?ROOMS?|TOILETS?|WC|BATH(?:ROOM)?|LAV(?:ATORY)?|SHOWER|LOCKERS?|MEN'?S|WOMEN'?S)\b")
# Rooms that are usually one floor area with no wall between them.
OPEN_PLAN = re.compile(r"^(?:L|K|LR|DR|DA|KIT|KIT'ETTE|LIVING|DINING|KITCHEN(?:ETTE)?|FOYER|HALL(?:WAY)?|ENTRY)"
                       r"(?:\s*[/&+]\s*(?:LIVING|DINING|KITCHEN(?:ETTE)?))*$")
# A bedroom or a bathroom is never open to the room next to it: a wall is there even when the line work hides it.
PRIVATE = re.compile(r"^(?:B|BR|BA|(?:MASTER\s+)?BED\s?ROOM.*|BATH(?:ROOM)?.*)$")
NOOK = re.compile(r"^(?:PAN|PANTRY|CL|CLOSET|LIN|LINEN(?:\s+CLOSET)?)$")  # often open to the room around it, or behind a door that was not read
OUTDOOR = re.compile(r"\b(?:TERRACE|BALCONY|PATIO|ROOF|YARD|COURTYARD|DECK)\b|MECHANICAL UNITS")


def _doubts(name: str, area: float, perimeter: float, doors: list[float], gaps: list[float]) -> tuple[float, str]:
    """(highest confidence, why) for an outline that is often wrong. Anything under 0.45 is not ticked for the estimator."""
    words = set(re.findall(r"[A-Z]+", name.upper()))
    closet = bool(words & {"CL", "CLOSET", "PAN", "PANTRY", "LIN", "LINEN"})
    if words & {"ELEV", "ELEVATOR"} and "LOBBY" not in words:
        return 0.15, "A lift shaft usually takes no floor finish from this trade."
    if words & {"STAIR", "STAIRS"}:
        return 0.4, "Stairs are billed by tread, riser and landing: a plan outline is rarely the whole of it."
    if RESTROOM.search(name) and any(w <= STALL_DOOR_FT for w in doors):
        return 0.4, "A narrow stall door sits on this outline, so toilet compartments are probably left out."
    if not closet and area < SMALL_ROOM_SF:
        return 0.4, "Very small for this kind of room: the outline is probably only part of it."
    circulation = bool(words & CIRCULATION)  # doors and wide openings are what a lobby or a corridor is made of
    if not closet and not circulation and sum(doors) + sum(gaps) > 0.3 * perimeter:
        return 0.4, "Openings take up much of this outline: check it is one room and not part of a corridor."
    if len(doors) + len(gaps) > MANY_DOORS and not circulation:
        return 0.4, "Many doors open off this outline: it is probably a corridor with another room's name."
    return 1.0, ""


# ---------------------------------------------------------------- reading the drawing

def _segments(page, scale: float, light: float = LIGHT):
    """(segments[n,4] in feet, filled shapes, curve pieces) of the drawing, as displayed."""
    m = page.rotation_matrix
    a, b, c, d, e, f = (v * scale for v in (m.a, m.b, m.c, m.d, m.e, m.f))

    def at(p):
        return (a * p[0] + c * p[1] + e, b * p[0] + d * p[1] + f)

    lines, fills, curves, widths = [], [], [], []
    drawings = page.get_cdrawings()
    for path in drawings[:MAX_PATHS]:
        stroke, fill = path.get("color"), path.get("fill")
        solid_fill = fill is not None and sum(fill) / len(fill) < POCHE
        visible = stroke is not None and sum(stroke) / len(stroke) < light and path.get("dashes", "[] 0").startswith("[]")
        if not (visible or solid_fill):
            continue
        outline = []
        start = len(lines)
        for item in path["items"]:
            if item[0] == "l":
                p, q = at(item[1]), at(item[2])
                if visible:
                    lines.append((*p, *q))
                outline += [p, q]
            elif item[0] == "c":
                p0, p1, p2, p3 = (at(p) for p in item[1:5])
                if visible:
                    pts = [tuple((1 - t) ** 3 * p0[i] + 3 * (1 - t) ** 2 * t * p1[i] + 3 * (1 - t) * t * t * p2[i]
                                 + t ** 3 * p3[i] for i in (0, 1)) for t in (k / 8 for k in range(9))]
                    curves += [(*u, *v) for u, v in zip(pts, pts[1:])]
                outline += [p0, p3]
            elif item[0] in ("re", "qu"):
                if item[0] == "re":
                    x0, y0, x1, y1 = item[1]
                    corners = [at((x0, y0)), at((x1, y0)), at((x1, y1)), at((x0, y1))]
                else:
                    ul, ur, ll, lr = item[1]
                    corners = [at(ul), at(ur), at(lr), at(ll)]
                if visible:
                    lines += [(*corners[i], *corners[(i + 1) % 4]) for i in range(4)]
                outline += corners
        widths += [path.get("width") or 0.0] * (len(lines) - start)
        if solid_fill and len(outline) >= 3:
            fills.append(outline)
    # To a ten-thousandth of a foot: without this, rounding noise from the sheet's dpi could flip a close call.
    return (np.round(np.array(lines, np.float64).reshape(-1, 4), 4), np.array(widths), fills, curves, len(drawings) > MAX_PATHS)


def _leaders(segs: np.ndarray, widths: np.ndarray, fills: list) -> np.ndarray:
    """Mask of the segments that are not leader lines. A leader starts at the back of a filled arrowhead, runs in its
    direction, and goes on through the pieces joined to it end to end in the same pen. A finish or keynote leader often
    runs beside a wall, where it would pair with the wall's face and pass for a second one."""
    keep = np.ones(len(segs), bool)
    if not len(segs):
        return keep
    ends = segs.reshape(-1, 2)  # two rows per segment
    nodes = defaultdict(list)
    for i, (x, y) in enumerate(np.round(ends * 20).astype(int).tolist()):
        nodes[(x, y)].append(i)

    def joined(p):
        x, y = int(round(p[0] * 20)), int(round(p[1] * 20))
        return [i for dx in (-1, 0, 1) for dy in (-1, 0, 1) for i in nodes.get((x + dx, y + dy), ())]

    heads = []  # (tip, middle of the back)
    for shape in fills:
        pts = list({(round(x, 3), round(y, 3)) for x, y in shape})
        if len(pts) != 3:
            continue
        sides = sorted((math.dist(pts[i], pts[i - 1]), i) for i in range(3))
        if sides[2][0] > ARROW_SIDE or sides[0][0] > 0.75 * sides[1][0]:
            continue  # too large, or no narrow back: a symbol, not an arrowhead
        short = sides[0][1]
        tip = pts[(short + 1) % 3]
        heads.append((tip, ((pts[short][0] + pts[short - 1][0]) / 2, (pts[short][1] + pts[short - 1][1]) / 2)))

    def at_a_tip(p):  # where a leader points: what carries on from there is the thing pointed at, often a wall
        return any(math.dist(p, tip) <= 0.1 for tip, _ in heads)

    for tip, back in heads:
        ax, ay = back[0] - tip[0], back[1] - tip[1]
        queue = []
        for end in joined(back) + joined(tip):
            i, far = end // 2, ends[end ^ 1]
            dx, dy = far[0] - ends[end][0], far[1] - ends[end][1]
            cos = (dx * ax + dy * ay) / ((math.hypot(dx, dy) * math.hypot(ax, ay)) or 1.0)
            if cos > 0.97 and math.hypot(dx, dy) > ARROW_SIDE / 2:
                queue.append((i, end ^ 1))
        steps = 0
        while queue and steps < 12:
            i, far = queue.pop()
            if not keep[i]:
                continue
            keep[i] = False
            steps += 1
            if at_a_tip(ends[far]):
                continue
            queue += [(e // 2, e ^ 1) for e in joined(ends[far])
                      if keep[e // 2] and abs(widths[e // 2] - widths[i]) < 0.01]
    return keep


def _square_up(segs: np.ndarray) -> np.ndarray:
    """The segments with lines that run almost the same way turned to exactly the same way, each about its middle.

    Lines are compared in half-degree steps. On a plan drawn at an angle to the sheet, the two faces of a wall can fall
    either side of a step (24.2 and 24.3 degrees), and then they are never paired."""
    if not len(segs):
        return segs
    d = segs[:, 2:] - segs[:, :2]
    length = np.hypot(d[:, 0], d[:, 1])
    angle = np.degrees(np.arctan2(d[:, 1], d[:, 0])) % 180
    tenth = np.round(angle * 10).astype(int) % 1800
    weight = np.bincount(tenth, weights=np.where(length >= MIN_FACE, length, 0), minlength=1800)
    target = np.full(1800, -1.0)
    for t in np.argsort(-weight, kind="stable"):  # the direction most of the drawing runs in takes its neighbours first
        if not weight[t]:
            break
        if target[t] >= 0:
            continue
        near = np.arange(t - SAME_WAY, t + SAME_WAY + 1)
        free = near[target[near % 1800] < 0]
        mean = (free * weight[free % 1800]).sum() / weight[free % 1800].sum()
        target[free % 1800] = round(mean / 5) % 360 / 2
    to = target[tenth]
    to = np.radians(np.where(to < 0, angle, to))
    mid = (segs[:, :2] + segs[:, 2:]) / 2
    half = np.stack([np.cos(to), np.sin(to)], axis=1) * (np.sign(np.cos(to - np.radians(angle))) * length / 2)[:, None]
    return np.hstack([mid - half, mid + half])


def _dashed(segs: np.ndarray) -> np.ndarray:
    """Mask of the pieces of a dashed or dash-dot line that the PDF holds as many separate short lines: five or more in
    one straight line with the same small break between them. A centre line or an outline of what is overhead, drawn
    like that, is not a wall."""
    out = np.zeros(len(segs), bool)
    if not len(segs):
        return out
    d = segs[:, 2:] - segs[:, :2]
    key = np.round(np.degrees(np.arctan2(d[:, 1], d[:, 0])) * 2).astype(int) % 360
    theta = np.radians(key / 2)
    ux, uy = np.cos(theta), np.sin(theta)
    t1, t2 = segs[:, 0] * ux + segs[:, 1] * uy, segs[:, 2] * ux + segs[:, 3] * uy
    off = ((segs[:, 0] + segs[:, 2]) * -uy + (segs[:, 1] + segs[:, 3]) * ux) / 2
    lines = defaultdict(list)
    for i, (k, o) in enumerate(zip(key.tolist(), np.round(off * 30).astype(int).tolist())):
        lines[(k, o)].append(i)
    low, high = np.minimum(t1, t2), np.maximum(t1, t2)
    for items in lines.values():
        if len(items) < MIN_DASHES:
            continue
        items.sort(key=lambda i: low[i])
        run, gap = [items[0]], None
        for i in items[1:] + [None]:
            step = None if i is None else low[i] - high[run[-1]]
            if step is not None and 0.02 <= step <= MAX_DASH_GAP and (gap is None or abs(step - gap) <= 0.2 * gap):
                run.append(i)
                gap = step if gap is None else gap
                continue
            if len(run) >= MIN_DASHES:
                out[run] = True
            if i is not None:
                run, gap = [i], None
    return out


def _merge(segs: np.ndarray, same: float = 0.04) -> list[tuple]:
    """Join collinear pieces. Returns [(angle_key, offset, t0, t1)], with `angle_key` in half degrees."""
    if not len(segs):
        return []
    dx, dy = segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]
    length = np.hypot(dx, dy)
    keep = length > 0.02
    segs, dx, dy = segs[keep], dx[keep], dy[keep]
    key = np.round(np.degrees(np.arctan2(dy, dx)) * 2).astype(int) % 360
    theta = np.radians(key / 2)
    ux, uy = np.cos(theta), np.sin(theta)
    t1 = segs[:, 0] * ux + segs[:, 1] * uy
    t2 = segs[:, 2] * ux + segs[:, 3] * uy
    off = ((segs[:, 0] + segs[:, 2]) * -uy + (segs[:, 1] + segs[:, 3]) * ux) / 2
    lo, hi = np.minimum(t1, t2), np.maximum(t1, t2)
    groups = defaultdict(list)
    for k, o, a, b in zip(key.tolist(), off.tolist(), lo.tolist(), hi.tolist()):
        groups[k].append((o, a, b))
    out = []
    for k, items in groups.items():
        items.sort()
        row = [items[0]]
        for item in items[1:] + [(math.inf, 0, 0)]:
            if item[0] - row[-1][0] <= same:
                row.append(item)
                continue
            o = sum(r[0] for r in row) / len(row)
            row.sort(key=lambda r: r[1])
            a, b = row[0][1], row[0][2]
            for _, x, y in row[1:]:
                if x - b <= JOIN_GAP:
                    b = max(b, y)
                else:
                    out.append((k, o, a, b))
                    a, b = x, y
            out.append((k, o, a, b))
            row = [item]
    return out


def _without_dimensions(segs: np.ndarray, figures: list[tuple[float, float]]) -> np.ndarray:
    """Mask of the segments that are not dimension lines. One drawn a few inches inside a wall passes for the wall's
    other face and shrinks the room. A dimension line carries a tick (a short slash crossing it) at both ends, or at one
    end with its figure written alongside; hatching stops at a wall face, so it is never centred on the face's end."""
    keep = np.ones(len(segs), bool)
    if not len(segs):
        return keep
    d = segs[:, 2:] - segs[:, :2]
    length = np.hypot(d[:, 0], d[:, 1])
    angle = np.degrees(np.arctan2(d[:, 1], d[:, 0])) % 180
    ticks = defaultdict(list)  # quarter-foot cell -> (middle, angle) of the short strokes there
    for i in np.flatnonzero((length > 0.1) & (length <= MAX_TICK)):
        mid = (segs[i, :2] + segs[i, 2:]) / 2
        ticks[(int(mid[0] * 4), int(mid[1] * 4))].append((mid, angle[i]))
    if not ticks:
        return keep
    for i in np.flatnonzero(length > MIN_FACE):
        u = d[i] / length[i]
        ends = (segs[i, :2], segs[i, 2:])
        ticked = []
        for end in ends:
            x, y = int(end[0] * 4), int(end[1] * 4)
            ticked.append(any(
                30 <= abs((a - angle[i] + 90) % 180 - 90) <= 60 and abs(u[0] * (m - end)[1] - u[1] * (m - end)[0]) <= 0.04
                and abs(u @ (m - end)) <= TICK_REACH
                for dx in (-1, 0, 1) for dy in (-1, 0, 1) for m, a in ticks.get((x + dx, y + dy), ())))
        if all(ticked):
            keep[i] = False
        elif any(ticked):  # one piece of a line its figure breaks in two: the figure is just past the other end
            end, away = (ends[1], u) if ticked[0] else (ends[0], -u)
            if any(0 <= away @ (np.array(at) - end) <= FIGURE_BREAK
                   and abs(away[0] * (at[1] - end[1]) - away[1] * (at[0] - end[0])) <= FIGURE_REACH for at in figures):
                keep[i] = False
    return keep


def _without_boxes(segs: np.ndarray, texts: list[tuple[float, float]]) -> np.ndarray:
    """Mask of the segments that are not part of a room tag box or small table around printed text: three or more
    short horizontal or vertical lines of one length, stacked closely, with text between them; or two, closed at both
    ends into a small rectangle (a finish tag, whose long sides would otherwise pass for the faces of a wall)."""
    keep = np.ones(len(segs), bool)
    if not len(segs) or not texts:
        return keep
    at = np.array(texts)
    lo = np.minimum(segs[:, :2], segs[:, 2:])
    hi = np.maximum(segs[:, :2], segs[:, 2:])
    for axis in (0, 1):  # 0: horizontal lines, 1: vertical
        other = 1 - axis
        flat = (hi[:, other] - lo[:, other] < 0.03) & (hi[:, axis] - lo[:, axis] > 0.8) & (hi[:, axis] - lo[:, axis] < 4.5)
        groups = defaultdict(list)
        for i in np.flatnonzero(flat):
            groups[(round(lo[i, axis] * 8), round(hi[i, axis] * 8))].append((lo[i, other], i))
        for items in groups.values():
            items.sort()
            row = [items[0]]
            for item in items[1:] + [(math.inf, -1)]:
                if item[0] - row[-1][0] <= 0.9:
                    row.append(item)
                    continue
                levels = sorted({round(v, 1) for v, _ in row})
                if (len(levels) >= 3 or len(levels) == 2 and levels[1] - levels[0] <= 1.2 and _capped(
                        lo, hi, axis, row[0][1], levels)) and levels[-1] - levels[0] <= 3:
                    i = row[0][1]
                    box_lo, box_hi = np.empty(2), np.empty(2)
                    box_lo[axis], box_hi[axis] = lo[i, axis], hi[i, axis]
                    box_lo[other], box_hi[other] = levels[0], levels[-1]
                    if ((at >= box_lo) & (at <= box_hi)).all(axis=1).any():
                        keep &= ~((lo >= box_lo - 0.12) & (hi <= box_hi + 0.12)).all(axis=1)
                row = [item]
    return keep


def _capped(lo: np.ndarray, hi: np.ndarray, axis: int, i: int, levels: list[float]) -> bool:
    """Are the two lines at `levels`, running along `axis` like segment `i`, closed by a line at each end?"""
    other = 1 - axis
    across = (np.abs(hi[:, axis] - lo[:, axis]) < 0.03) & (np.abs(lo[:, other] - levels[0]) < 0.12) \
        & (np.abs(hi[:, other] - levels[1]) < 0.12)
    return all(np.any(across & (np.abs(lo[:, axis] - end) < 0.12)) for end in (lo[i, axis], hi[i, axis]))


def _repeated(offsets: list[float], own: float) -> bool:
    """Is `own` one of five or more evenly spaced parallel lines (grid, treads, hatch, table rows)?"""
    values = [offsets[0]]
    for o in offsets[1:]:
        if o - values[-1] > 0.05:
            values.append(o)
    i = min(range(len(values)), key=lambda k: abs(values[k] - own))
    gaps = [b - a for a, b in zip(values, values[1:])]
    for gap in (gaps[i - 1] if i else 0, gaps[i] if i < len(gaps) else 0):
        if not 0.15 <= gap <= 2.0:
            continue
        run = 1
        for step, k in ((1, i), (-1, i - 1)):
            while 0 <= k < len(gaps) and abs(gaps[k] - gap) <= 0.12 * gap:
                run, k = run + 1, k + step
        if run >= 5:
            return True
    return False


def _walls(lines: list[tuple], thickest: float = MAX_WALL):
    """(wall faces, solid strips between paired faces) from the merged lines."""
    groups = defaultdict(list)
    for k, o, a, b in lines:
        if b - a >= MIN_FACE:
            groups[k].append((o, a, b))
    faces, strips = set(), []
    for k, items in groups.items():
        items.sort()
        offs = [i[0] for i in items]
        grid = [False] * len(items)
        for n, (o, a, b) in enumerate(items):
            near = []
            j = np.searchsorted(offs, o - 8.0)
            while j < len(items) and items[j][0] <= o + 8.0:
                if min(b, items[j][2]) - max(a, items[j][1]) >= 0.6 * (b - a):
                    near.append(items[j][0])
                j += 1
            grid[n] = len(near) >= 5 and _repeated(near, o)
        for n, (o, a, b) in enumerate(items):
            if grid[n]:
                continue
            j = n + 1
            while j < len(items) and items[j][0] - o <= thickest:
                p, c, d = items[j]
                lo, hi = max(a, c), min(b, d)
                if p - o >= MIN_WALL and hi - lo >= max(MIN_OVERLAP, p - o) and not grid[j]:
                    faces.add((k, o, a, b))
                    faces.add((k, p, c, d))
                    strips.append((k, o, p, lo, hi))
                j += 1
    return sorted(faces), strips


def _point(k: int, offset: float, t: float) -> tuple[float, float]:
    theta = math.radians(k / 2)
    ux, uy = math.cos(theta), math.sin(theta)
    return (ux * t - uy * offset, uy * t + ux * offset)


def _typical(values: list[tuple[float, float]]) -> float:
    """The middle value of (value, weight) pairs."""
    values = sorted(values)
    half = sum(w for _, w in values) / 2
    for value, weight in values:
        half -= weight
        if half <= 0:
            return value
    return values[-1][0]


def _panes(drawn, strips, solid) -> list[tuple]:
    """Glass partitions and storefronts, as strips like those of walls: lines lying closer together than a wall's two
    faces. A panel counts where it carries on from a wall (on the line of a piece of wall, or ending against one), or
    where it is a long storefront of four or more lines."""
    groups = defaultdict(list)
    for k, o, a, b in drawn:
        if b - a >= MIN_PANE:
            groups[k].append((o, a, b))
    walls = defaultdict(list)
    for k, o1, o2, a, b in strips:
        walls[k].append(((o1 + o2) / 2, a, b))
    out = []
    for k, items in groups.items():
        items.sort()
        pairs = []
        for n, (o, a, b) in enumerate(items):
            j = n + 1
            while j < len(items) and items[j][0] - o <= MAX_PANE:
                p, c, d = items[j]
                if p - o >= GLASS_APART and min(b, d) - max(a, c) >= MIN_PANE:
                    pairs.append((o, p, max(a, c), min(b, d)))
                j += 1
        pairs.sort(key=lambda v: v[2])
        panels = []  # [low offset, high offset, start, end, offsets]: the pairs of one glass line, joined
        for o1, o2, a, b in pairs:
            for panel in panels:
                if o1 <= panel[1] + 0.1 and o2 >= panel[0] - 0.1 and a <= panel[3] + MAX_POST:  # frame posts
                    panel[:] = min(o1, panel[0]), max(o2, panel[1]), panel[2], max(b, panel[3]), panel[4] | {o1, o2}
                    break
            else:
                panels.append([o1, o2, a, b, {o1, o2}])
        for o1, o2, a, b, offsets in panels:
            deep = o2 - o1
            inside = [v for v in pairs if v[0] >= o1 and v[1] <= o2 and v[2] >= a and v[3] <= b]
            # Where most of the panel's length is: a piece further along must not widen the whole of it.
            o1, o2 = (_typical([(v[side], v[3] - v[2]) for v in inside]) for side in (0, 1))
            if deep > MAX_FRAME:  # many close lines side by side are hatching, not glass
                continue
            mid = (o1 + o2) / 2
            in_line = any(abs(mid - o) <= 0.35 and max(c - b, a - d) <= MAX_OPENING for o, c, d in walls[k])
            framed = len(offsets) >= 4 and b - a >= 2 * MIN_PANE  # a long run of frame and glass lines: a storefront
            if in_line or framed or (solid(_point(k, mid, a)) and solid(_point(k, mid, b))):
                out.append((k, o1, o2, a, b))
    return out


def _is_partition(pane, toilets) -> bool:
    """A short thin panel beside a toilet room's name is a compartment partition: the floor runs on under it."""
    k, o1, o2, a, b = pane
    mid = _point(k, (o1 + o2) / 2, (a + b) / 2)
    return b - a <= 5.0 and any(math.dist(mid, at) <= 7.0 for at in toilets)


def _is_leaf(pane, swings) -> bool:
    """Is this thin panel a door leaf: it starts at a door's hinge and is no longer than the door is wide?"""
    k, o1, o2, a, b = pane
    ends = (_point(k, (o1 + o2) / 2, a), _point(k, (o1 + o2) / 2, b))
    return any(b - a <= width + 0.4 and min(math.dist(end, hinge) for end in ends) <= 0.5 for hinge, _p, _q, width in swings)


def _to_glass(strips, glass) -> list[tuple[tuple, tuple, float]]:
    """(start, end, thickness) joining a wall that stops just short of glass to it: a mullion or a sill fills that."""
    out = []
    for k, o1, o2, a, b in strips:
        mid = (o1 + o2) / 2
        for end, sign in ((a, -1), (b, 1)):
            for d in np.arange(0.2, MULLION + 0.01, 0.1):
                if glass(_point(k, mid, end + sign * d)):
                    out.append((_point(k, mid, end), _point(k, mid, end + sign * d), o2 - o1))
                    break
    return out


def _leaves(panes, wall, solid) -> list[tuple[tuple, tuple, float]]:
    """(start, end, width) of the doors beside glass panels: a panel's free end with a wall a door's width further on."""
    out = []
    for k, o1, o2, a, b in panes:
        mid = (o1 + o2) / 2
        for end, other, sign in ((a, b, -1), (b, a, 1)):
            if wall(_point(k, mid, end)) or not wall(_point(k, mid, other)):  # fixed at one jamb, free at the other
                continue
            for d in np.arange(0.25, MAX_LEAF + 0.01, 0.25):
                if solid(_point(k, mid, end + sign * d)):
                    out.append((_point(k, mid, end), _point(k, mid, end + sign * d), float(d)))
                    break
    return out


def _bridges(strips, drawn) -> list[tuple[tuple, tuple, float, float, bool]]:
    """Breaks between two pieces of wall on the same line: (start, end, width, thickness, glazed). A glazed break has
    two or more lines drawn across it within the wall's thickness (a window or storefront): base runs on there."""
    across = defaultdict(list)
    for k, o, a, b in drawn:
        across[k].append((o, a, b))
    groups = defaultdict(list)
    for k, o1, o2, a, b in strips:
        groups[k].append(((o1 + o2) / 2, a, b, o2 - o1))
    out = []
    for k, items in groups.items():
        items.sort()
        row = [items[0]]
        for item in items[1:] + [(math.inf, 0, 0, 0)]:
            if item[0] - row[-1][0] <= 0.2:
                row.append(item)
                continue
            row.sort(key=lambda r: r[1])
            end, off, thk = row[0][2], row[0][0], row[0][3]
            for o, a, b, t in row[1:]:
                gap = a - end
                if 0.5 <= gap <= MAX_WINDOW:
                    mid, band = (o + off) / 2, max(t, thk) / 2 + 0.15
                    levels = {round(o2 * 20) for o2, x, y in across.get(k, ())
                              if abs(o2 - mid) <= band and min(y, a) - max(x, end) >= 0.8 * gap}
                    glazed = len(levels) >= 2
                    if glazed or gap <= MAX_OPENING:
                        out.append((_point(k, mid, end), _point(k, mid, a), gap, max(t, thk), glazed))
                if b > end:
                    end, off, thk = b, o, t
            row = [item]
    return out


def _draw_walls(shape, faces, strips, fills, px, s: float) -> np.ndarray:
    """A mask of wall faces, the strips between them and solid shapes."""
    mask = np.zeros(shape, np.uint8)
    for k, o, a, b in faces:  # one pixel wide: a wider line would take floor area off every side of a room
        cv2.line(mask, px(_point(k, o, a)), px(_point(k, o, b)), 255, 1)
    for k, o1, o2, a, b in strips:
        quad = [px(_point(k, o1, a)), px(_point(k, o1, b)), px(_point(k, o2, b)), px(_point(k, o2, a))]
        cv2.fillConvexPoly(mask, np.array(quad, np.int32), 255)
    for solid_shape in fills:
        pts = np.array([px(p) for p in solid_shape], np.int32)
        _, _, bw, bh = cv2.boundingRect(pts)
        if len({tuple(p) for p in pts.tolist()}) == 3:
            continue  # an arrowhead or a section mark: no wall is a triangle
        # A solid wall or column, not a background panel. A wall's poche may run the whole length of the building.
        if 0.3 * s <= max(bw, bh) and min(bw, bh) <= 3 * s and (max(bw, bh) <= 60 * s or min(bw, bh) <= s):
            cv2.fillPoly(mask, [pts], 255)
    return mask


def _jogs(segs: np.ndarray, walls: np.ndarray, px) -> list[tuple]:
    """Short lines with both ends on a wall. A step in a wall is too short for its two faces to run beside each other,
    so neither is read as a face, and floor leaks through the corner."""
    def on(p):
        x, y = px(p)
        return 0 <= y < walls.shape[0] and 0 <= x < walls.shape[1] and walls[max(0, y - 2):y + 3, max(0, x - 2):x + 3].any()

    length = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1])
    return [((v[0], v[1]), (v[2], v[3])) for v in segs[(length > 0.2) & (length <= MAX_JOG)].tolist()
            if on((v[0], v[1])) and on((v[2], v[3]))]


def _regions(mask: np.ndarray, s: float):
    """(count, label image, stats) of the blank regions, after sealing hairline gaps at corners and jambs."""
    k = max(3, int(0.25 * s) | 1)
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    n, regions, stats, _ = cv2.connectedComponentsWithStats((closed == 0).astype(np.uint8), connectivity=4)
    return n, regions, stats


def _divide(part: np.ndarray, seeds: list[tuple[int, int]], names: list[str],
            s: float) -> list[tuple[np.ndarray, list[int]]]:
    """Divide one outline that holds several names at its narrow openings: [(mask of a part, indexes of its names)].
    `seeds` are the names' pixels inside `part`. Empty when no narrow opening separates any two of them."""
    best, best_count = None, 1
    for neck in NECK_FT:
        k = int(2 * neck * s) | 1
        core = cv2.erode(part, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)), borderType=cv2.BORDER_CONSTANT,
                         borderValue=0)
        _, cores, _, _ = cv2.connectedComponentsWithStats(core, connectivity=4)
        ys, xs = np.nonzero(cores)
        if not len(ys):
            continue
        owner = []
        for x, y in seeds:  # the part of the core nearest to each name
            d = (xs - x) ** 2 + (ys - y) ** 2
            i = int(d.argmin())
            owner.append(int(cores[ys[i], xs[i]]) if d[i] <= (neck + 2.0) ** 2 * s * s else 0)
        if len(set(owner) - {0}) > best_count:
            best, best_count = (cores, owner), len(set(owner) - {0})
    if best is None:
        return []
    cores, owner = best
    markers = np.zeros(part.shape, np.int32)
    markers[part == 0] = 1
    for c in set(owner) - {0}:
        markers[cores == c] = c + 1
    cv2.watershed(cv2.cvtColor(part * 255, cv2.COLOR_GRAY2BGR), markers)
    out = []
    for c in sorted(set(owner) - {0}):
        piece = ((markers == c + 1) & (part > 0)).astype(np.uint8)
        out.append((piece, [i for i, o in enumerate(owner) if o == c]))
    left = [i for i, o in enumerate(owner) if o == 0]
    if left:  # a name far from every part goes with the largest one
        max(out, key=lambda v: int(v[0].sum()))[1].extend(left)
    # Parts that meet along more than an opening's width were never two rooms: put them back together.
    near = [cv2.dilate(piece, np.ones((3, 3), np.uint8)) & part for piece, _ in out]  # they overlap on the dividing line
    group = list(range(len(out)))
    for a in range(len(out)):
        for b in range(a + 1, len(out)):
            shared = np.count_nonzero(near[a] & near[b]) / s
            sides = [[names[i] for i in out[v][1]] for v in (a, b)]
            walled = any(all(PRIVATE.match(x) for x in side) for side in sides)
            both_open = all(OPEN_PLAN.match(x) for x in sides[0] + sides[1])
            if not walled and shared > (MAX_OPEN_CUT if both_open else MAX_CUT):
                old, new = group[b], group[a]
                group = [new if g == old else g for g in group]
    if len(set(group)) == len(out):
        return out
    joined = []
    for g in dict.fromkeys(group):
        members = [out[i] for i in range(len(out)) if group[i] == g]
        whole = np.maximum.reduce([piece for piece, _ in members])
        whole = cv2.morphologyEx(whole, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)) & part  # heal the dividing line
        joined.append((whole, [i for _, names in members for i in names]))
    return joined if len(joined) > 1 else []


def _crossed(ring: np.ndarray, diagonals: np.ndarray) -> bool:
    """Is the outline crossed out corner to corner? That is how a shaft, a lift car or a void is drawn."""
    x0, y0 = ring.min(axis=0)
    x1, y1 = ring.max(axis=0)
    w, h = x1 - x0, y1 - y0
    if not len(diagonals) or min(w, h) < 1.0:
        return False
    a, b = diagonals[:, :2], diagonals[:, 2:]
    inside = np.ones(len(diagonals), bool)
    for p in (a, b):
        inside &= (p[:, 0] >= x0 - 0.6) & (p[:, 0] <= x1 + 0.6) & (p[:, 1] >= y0 - 0.6) & (p[:, 1] <= y1 + 0.6)
    d = b - a
    spanning = inside & (np.abs(d[:, 0]) >= 0.55 * w) & (np.abs(d[:, 1]) >= 0.3 * h)
    rising, falling = diagonals[spanning & (d[:, 0] * d[:, 1] < 0)], diagonals[spanning & (d[:, 0] * d[:, 1] > 0)]
    for u in rising:
        for v in falling:
            if math.dist(((u[0] + u[2]) / 2, (u[1] + u[3]) / 2), ((v[0] + v[2]) / 2, (v[1] + v[3]) / 2)) <= 0.6:
                return True
    return False


def _glazed(ring: np.ndarray, panes: list[tuple]) -> bool:
    """Whether a glass partition or storefront runs along a side of this outline (feet)."""
    for a, b in zip(ring, np.roll(ring, -1, axis=0)):
        length = math.dist(a, b)
        if length < MIN_GLASS_SIDE:
            continue
        u = (b - a) / length
        for k, o1, o2, start, end in panes:
            p, q = (np.array(_point(k, (o1 + o2) / 2, t)) - a for t in (start, end))
            across = max(abs(u[0] * v[1] - u[1] * v[0]) for v in (p, q))
            low, high = sorted((u @ p, u @ q))
            if across <= MAX_WALL and min(high, length) - max(low, 0) >= MIN_GLASS_SIDE:
                return True
    return False


def _to_sill(pts: list, lines: list[tuple]) -> tuple[list, float]:
    """The outline cut back to a window sill, and the depth taken off in feet (0 when there is none).

    Where a room meets a deep window wall the floor stops at the sill: one heavy line right across the room, a foot or
    two inside the outline, with no second face that would make it a wall. `lines` are the heavy lines of the sheet."""
    ring = np.array(pts, float)
    for i in range(len(ring)):
        a, b = ring[i - 1], ring[i]
        length = math.dist(a, b)
        if length < SILL_MIN_SIDE:
            continue
        u = (b - a) / length
        inward = np.array((-u[1], u[0]))
        if cv2.pointPolygonTest(ring.astype(np.float32), tuple(map(float, (a + b) / 2 + 0.3 * inward)), False) < 0:
            inward = -inward
        for k, o, start, end in lines:
            p, q = (np.array(_point(k, o, t)) - a for t in (start, end))
            low, high = sorted((u @ p, u @ q))
            depth = (inward @ p + inward @ q) / 2
            if (SILL_DEPTH[0] <= depth <= SILL_DEPTH[1] and abs(inward @ (p - q)) <= 0.1
                    and low <= 0.5 and high >= length - 0.5):  # right across; a sill may run on past a partition
                cut = np.array([a - u, b + u, b + u + depth * inward, a - u + depth * inward], np.float32) - inward * 0.05
                left = Polygon(ring).difference(Polygon(cut))
                if left.geom_type == "Polygon" and not left.interiors and left.area > 0.7 * Polygon(ring).area:
                    return [list(map(float, c)) for c in left.exterior.coords[:-1]], float(depth)
    return pts, 0.0


def _on_outline(ring: np.ndarray, p, q) -> bool:
    """Is the opening p-q in this outline's edge: floor of the room on one side of it and not on the other? A stall
    door has the room on both sides; a door elsewhere has it on neither."""
    mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
    length = math.dist(p, q) or 1.0
    nx, ny = -(q[1] - p[1]) / length, (q[0] - p[0]) / length
    sides = [any(cv2.pointPolygonTest(ring, (mx + sign * nx * d, my + sign * ny * d), False) > 0
                 for d in (0.35, 0.7, 1.0, MAX_WALL + 0.25)) for sign in (1, -1)]
    return sides[0] != sides[1]


def _circle(p, q, r):
    ax, ay, bx, by, cx, cy = *p, *q, *r
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-9:
        return None
    sa, sb, sc = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    return ((sa * (by - cy) + sb * (cy - ay) + sc * (ay - by)) / d, (sa * (cx - bx) + sb * (ax - cx) + sc * (bx - ax)) / d)


def _arcs(short: np.ndarray) -> list[tuple[tuple, tuple, tuple, float]]:
    """Door swings among short pieces (a CAD arc is often exported as many tiny lines): (centre, end, end, radius)."""
    nodes: dict[tuple, list[int]] = defaultdict(list)
    ends = []
    for i, (x0, y0, x1, y1) in enumerate(short.tolist()):
        a, b = (round(x0 * 25), round(y0 * 25)), (round(x1 * 25), round(y1 * 25))
        ends.append((a, b, (x0, y0), (x1, y1)))
        nodes[a].append(i)
        nodes[b].append(i)
    used = [False] * len(ends)
    found = []

    def walk(node, heading):
        """Follow the chain from `node`, turning gently, and return the points passed."""
        pts = []
        while len(pts) < 400:
            best = None
            for j in nodes[node]:
                if used[j]:
                    continue
                a, b, pa, pb = ends[j]
                start, stop, nxt = (pa, pb, b) if a == node else (pb, pa, a)
                ang = math.atan2(stop[1] - start[1], stop[0] - start[0])
                turn = abs((ang - heading + math.pi) % (2 * math.pi) - math.pi)
                if turn < math.radians(35) and (best is None or turn < best[0]):
                    best = (turn, j, nxt, stop, ang)
            if best is None:
                break
            _, j, node, stop, heading = best
            used[j] = True
            pts.append(stop)
        return pts

    for i, (a, b, pa, pb) in enumerate(ends):
        if used[i] or a == b:
            continue
        used[i] = True
        ang = math.atan2(pb[1] - pa[1], pb[0] - pa[0])
        ahead = walk(b, ang)
        behind = walk(a, ang + math.pi)
        chain = behind[::-1] + [pa, pb] + ahead
        if len(chain) < 5:
            continue
        p, mid, q = chain[0], chain[len(chain) // 2], chain[-1]
        centre = _circle(p, mid, q)
        if centre is None:
            continue
        radius = math.dist(centre, p)
        if not DOOR_RADIUS[0] <= radius <= DOOR_RADIUS[1]:
            continue
        if max(abs(math.dist(centre, c) - radius) for c in chain) > 0.04 * radius + 0.03:
            continue
        sweep = 0.0
        angles = [math.atan2(c[1] - centre[1], c[0] - centre[0]) for c in chain]
        for u, v in zip(angles, angles[1:]):
            sweep += (v - u + math.pi) % (2 * math.pi) - math.pi
        if 55 <= abs(math.degrees(sweep)) <= 165:  # an entry door is often drawn swung well past square
            found.append((centre, p, q, radius))
    return found


# ---------------------------------------------------------------- labels

def _labels(page, dpi: float, ppf: float) -> list[dict]:
    """Room labels printed on the sheet: {name, number, at (feet), printed_sf}."""
    lines = []
    for line in page_lines(page, dpi):
        x0, y0, x1, y1 = (v / ppf for v in line["box"])
        if (x1 - x0) >= 0.8 * (y1 - y0) or len(line["text"].strip()) <= 3:  # names read across the page
            text = " ".join(TAG.sub(" ", line["text"].upper()).split())  # a door tag printed beside a name
            if text:
                lines.append((text, x0, y0, x1, y1))
    names = [l for l in lines if len(l[0]) <= 32 and len(l[0].split()) <= 5 and NAME_KEYS.search(l[0])
             and not NOT_A_NAME.search(l[0]) and not re.search(r"[\"=:;,]|\d'|\d{3,}\s*SF|\.$", l[0]) or l[0].endswith(("CLOS.", "VEST.", "CORR.", "ELEC.", "MECH.", "TELE."))]
    # "L", "B" and "K" name apartment rooms where the area is printed right under them.
    areas = [l for l in lines if AREA_TEXT.match(l[0])]
    for l in lines:
        h = l[4] - l[2]
        if l[0] in SHORT_NAMES and l not in names and any(
                -0.4 * h <= a[2] - l[4] <= 1.5 * h and a[1] - h <= (l[1] + l[3]) / 2 <= a[3] + h for a in areas):
            names.append(l)
    # Eight or more names in one exact column is a table (areas, light and air), not rooms on a plan.
    centres = np.array([(l[1] + l[3]) / 2 for l in names])
    names = [l for l, x in zip(names, centres) if l[0] in SHORT_NAMES or (np.abs(centres - x) < 0.15).sum() < 8]

    def under(a, b, reach=1.0):
        """Is line b directly below line a, centred on it?"""
        h = a[4] - a[2]
        return 0 <= b[2] - a[4] + 0.35 * h <= reach * h and abs((a[1] + a[3]) - (b[1] + b[3])) / 2 <= max(a[3] - a[1], b[3] - b[1]) / 2

    names.sort(key=lambda l: (l[2], l[1]))
    used, out = set(), []
    for i, first in enumerate(names):
        if i in used:
            continue
        block, last = [first], first
        for j in range(i + 1, len(names)):  # "UTILITY &" over "JANITOR'S ROOM"
            if j not in used and under(last, names[j], 0.8):
                last = names[j]
                block.append(last)
                used.add(j)
        x0, y0 = min(b[1] for b in block), block[0][2]
        x1, y1 = max(b[3] for b in block), block[-1][4]
        whole = ("", x0, y0, x1, y1)
        h = block[0][4] - block[0][2]
        number, printed = "", None
        for text, a, b, c, d in lines:
            close = abs((a + c) - (x0 + x1)) / 2 <= max(x1 - x0, c - a) / 2 and -1.8 * h <= b - y1 <= 2.5 * h
            above = abs((a + c) - (x0 + x1)) / 2 <= (x1 - x0) / 2 and 0 <= y0 - d <= 0.8 * h
            if not (close and b >= y1 - 0.4 * h or above):
                continue
            if not number and NUMBER.match(text):
                number = text
            elif printed is None and (m := AREA_TEXT.match(text)):
                printed = float(m.group(1).replace(",", "") or 0) or None
        name = " ".join(b[0] for b in block)
        out.append({"name": name, "number": number, "at": ((whole[1] + whole[3]) / 2, (y0 + y1) / 2), "sf": printed})
    return out


# ---------------------------------------------------------------- rooms

def find_rooms(page, dpi: float, ppf: float) -> RoomsResult:
    """Rooms of one plan page. `ppf` is sheet image pixels per foot; points come back in sheet image pixels.

    Measured first without the dimension lines. Where that leaves a printed name with no room (a window or a wall that
    only a dimension line happened to close), the outline with every line kept is offered instead, marked to check."""
    found = _find(page, dpi, ppf, dimensions=False)
    if not found.unplaced_labels:
        return found
    other = _find(page, dpi, ppf, dimensions=True)
    missing = list(found.unplaced_labels)
    for room in other.rooms:
        label = " ".join(filter(None, (room.number, room.name)))
        if label not in missing or _covered(room, found.rooms, ppf):
            continue
        room.confidence = min(room.confidence, 0.4)
        room.flags.append("Part of this room's boundary was not read, so a dimension or other thin line may close it. "
                          "Check the outline.")
        found.rooms.append(room)
        missing.remove(label)
    if len(missing) < len(found.unplaced_labels):
        found.unplaced_labels = missing
        found.warnings = [w for w in found.warnings if not w.endswith(NO_OUTLINE) and not w.startswith("No closed rooms")]
        if missing:
            found.warnings.append(f"{len(missing)} {NO_OUTLINE}")
        found.rooms.sort(key=lambda r: (min(p[1] for p in r.points) // (10 * ppf), min(p[0] for p in r.points)))
    return found


def _covered(room: Room, others: list[Room], ppf: float) -> bool:
    """Whether most of this outline is already inside the rooms found, so adding it would count a floor twice."""
    ring = np.array(room.points)
    origin = ring.min(axis=0)
    size = ((ring.max(axis=0) - origin) / ppf * 6).astype(int) + 2  # six cells a foot is plenty for a share of area
    own, taken = np.zeros(size[::-1], np.uint8), np.zeros(size[::-1], np.uint8)
    cv2.fillPoly(own, [((ring - origin) / ppf * 6).astype(np.int32)], 1)
    for other in others:
        cv2.fillPoly(taken, [((np.array(other.points) - origin) / ppf * 6).astype(np.int32)], 1)
    return int((own & taken).sum()) > 0.25 * int(own.sum())


def _find(page, dpi: float, ppf: float, dimensions: bool) -> RoomsResult:
    """One measurement of the page; `dimensions` keeps the dimension lines in the drawing."""
    if not ppf or ppf <= 0:
        return RoomsResult(rooms=[], warnings=["The sheet has no scale, so no rooms were measured. Set the scale first."])
    segs, widths, fills, curves, cut = _segments(page, dpi / 72 / ppf)
    labels = _labels(page, dpi, ppf)
    lines = page_lines(page, dpi)
    texts = [((l["box"][0] + l["box"][2]) / 2 / ppf, (l["box"][1] + l["box"][3]) / 2 / ppf) for l in lines]
    if not dimensions:  # thin pens only: a wall face with a tag stroke at its end is drawn heavier
        keep = _without_dimensions(segs, [at for at, l in zip(texts, lines) if FIGURE.match(l["text"].strip())])
        keep |= widths > DIMENSION_PT
        segs, widths = segs[keep], widths[keep]
    keep = _without_boxes(segs, texts)
    segs, widths = segs[keep], widths[keep]
    keep = _leaders(segs, widths, fills)
    segs, widths = segs[keep], widths[keep]
    segs = _square_up(segs)
    keep = ~_dashed(segs)
    segs, widths = segs[keep], widths[keep]
    # Where the sheet uses heavier pens for a good part of its line work, hairlines (hatch, fixtures) are not walls.
    long_enough = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1])
    heavy = widths >= HEAVY_PT
    weighted = long_enough.sum() > 0 and long_enough[heavy].sum() >= 0.2 * long_enough.sum()
    wall_segs = segs[heavy] if weighted else segs
    label_names = [" ".join(filter(None, (l["number"], l["name"]))) for l in labels]
    warnings = ["The page has more line work than can be read; part of it was skipped."] if cut else []

    faces, strips = _walls(_merge(wall_segs))
    # A foundation or other very thick wall: both its faces are drawn with the pen of walls cut through.
    thick_faces, thick = _walls(_merge(segs[widths >= CUT_PT]), THICK_WALL)
    thick = [v for v in thick if v[2] - v[1] > MAX_WALL]
    strips += thick
    faces = sorted(set(faces) | {(k, o, a, b) for k, o, a, b in thick_faces
                                 if any(t[0] == k and o in (t[1], t[2]) for t in thick)})
    if not strips:
        warnings.append("No walls could be read from the PDF's line work (a scanned or image-only plan). "
                        "Rooms have to be traced by hand.")
        return RoomsResult(rooms=[], unplaced_labels=label_names, warnings=warnings)

    xs = [c for k, o, a, b in faces for c in (_point(k, o, a)[0], _point(k, o, b)[0])]
    ys = [c for k, o, a, b in faces for c in (_point(k, o, a)[1], _point(k, o, b)[1])]
    ox, oy = min(xs) - 2, min(ys) - 2
    wft, hft = max(xs) + 2 - ox, max(ys) + 2 - oy
    s = min(PX_PER_FT, MASK_MAX / max(wft, hft))
    shape = (int(hft * s) + 1, int(wft * s) + 1)

    def px(p):
        return (int(round((p[0] - ox) * s)), int(round((p[1] - oy) * s)))

    # A tiny solid shape standing clear of every wall is an arrowhead or the dart of a section marker, not a column.
    # One that touches a wall is a piece of its poche and stays.
    bare = _draw_walls(shape, faces, strips, [], px, s)
    reach = cv2.dilate(bare, np.ones((int(0.3 * s) | 1,) * 2, np.uint8))

    def clear_symbol(f):
        if max(np.ptp(np.array(f), axis=0)) > SYMBOL_FT:
            return False
        points = [px(q) for q in f]
        return not any(0 <= y < reach.shape[0] and 0 <= x < reach.shape[1] and reach[y, x] for x, y in points)

    fills = [f for f in fills if not clear_symbol(f)]
    mask = _draw_walls(shape, faces, strips, fills, px, s)
    for p, q in _jogs(wall_segs, mask, px):
        cv2.line(mask, px(p), px(q), 255, 1)
    walls_only = mask.copy()

    def solid(p):
        x, y = px(p)
        return 0 <= y < mask.shape[0] and 0 <= x < mask.shape[1] and walls_only[max(0, y - 3):y + 4, max(0, x - 3):x + 4].any()

    drawn = _merge(segs)
    long_lines = defaultdict(list)
    for k, o, a, b in drawn:
        if b - a >= 1.5:
            long_lines[k].append((o, a, b))

    def has_leaf(c, e):
        """Is a line drawn along this radius (the door leaf stands there; the opening has nothing across it)?"""
        mid = ((c[0] + e[0]) / 2, (c[1] + e[1]) / 2)
        key = int(round(math.degrees(math.atan2(e[1] - c[1], e[0] - c[0])) * 2)) % 360
        theta = math.radians(key / 2)
        t = mid[0] * math.cos(theta) + mid[1] * math.sin(theta)
        o = -mid[0] * math.sin(theta) + mid[1] * math.cos(theta)
        return any(abs(o - o2) <= 0.2 and a <= t <= b for k in (key - 1, key, key + 1, (key + 180) % 360)
                   for o2, a, b in long_lines.get(k % 360, ()))

    short_len = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]) if len(segs) else np.zeros(0)
    short = segs[(short_len > 0.02) & (short_len < 1.3)]
    if curves:
        short = np.vstack([short, np.array(curves)])
    doors = []  # (p, q, width)
    swings = _arcs(short)
    for centre, p, q, radius in swings:
        scored = []
        for end in (p, q):
            ux, uy = (end[0] - centre[0]) / radius, (end[1] - centre[1]) / radius
            score = sum(solid((end[0] + ux * d, end[1] + uy * d)) for d in (0.25, 0.6)) \
                + sum(solid((centre[0] - ux * d, centre[1] - uy * d)) for d in (0.25, 0.6))
            scored.append((score - (1.5 if has_leaf(centre, end) else 0), score, end))
        best = max(scored, key=lambda v: v[0])
        if best[1] == 0:
            continue  # no wall on either side: not a door in a wall (a fixture or a symbol)
        if not any(math.dist((best[2][0] + centre[0], best[2][1] + centre[1]), (a[0] + b[0], a[1] + b[1])) < 1.0
                   for a, b, _ in doors):
            doors.append((centre, best[2], radius))

    panes = [v for v in _panes(_merge(segs, GLASS_APART / 2), strips, solid) if not _is_leaf(v, swings)]
    toilets = [l["at"] for l in labels if RESTROOM.search(l["name"])]
    panes = [v for v in panes if not _is_partition(v, toilets)]
    walls = _draw_walls(shape, faces, strips, [], px, s)
    glass_only, structure = np.zeros(shape, np.uint8), walls.copy()
    for k, o1, o2, a, b in panes:
        quad = np.array([px(_point(k, o1, a)), px(_point(k, o1, b)), px(_point(k, o2, b)), px(_point(k, o2, a))],
                        np.int32)
        for target in (mask, glass_only, structure):
            cv2.fillConvexPoly(target, quad, 255)
            cv2.polylines(target, [quad], True, 255, 1)

    def on(layer):
        def at(p):
            x, y = px(p)
            return 0 <= y < layer.shape[0] and 0 <= x < layer.shape[1] and layer[max(0, y - 3):y + 4,
                                                                               max(0, x - 3):x + 4].any()
        return at

    bridges = []
    for p, q, width, thk, glazed in _bridges(strips + panes, drawn):
        mid = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
        cv2.line(mask, px(p), px(q), 255, max(2, int(thk * s)))
        if not glazed and width >= 2.0 and not any(math.dist(mid, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)) < width / 2 + 0.5
                                    for a, b, _ in doors):
            bridges.append((p, q, width))
    if panes:
        for p, q, thk in _to_glass(strips, on(glass_only)):
            cv2.line(mask, px(p), px(q), 255, max(2, int(thk * s)))
        for p, q, width in _leaves(panes, on(walls), on(structure)):  # walls and glass only: a filled symbol is no door jamb
            mid = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            if any(math.dist(mid, hinge) < width / 2 + 0.5 for hinge, *_ in swings):
                continue  # a swing door is there: its own swing says what it closes
            cv2.line(mask, px(p), px(q), 255, max(2, int(0.2 * s)))
            if width >= 2.0 and not any(math.dist(mid, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)) < width / 2 + 0.5
                                        for a, b, _ in bridges):
                bridges.append((p, q, width))
    for p, q, _ in doors:
        cv2.line(mask, px(p), px(q), 255, max(3, int(0.3 * s)))
    n, regions, stats = _regions(mask, s)
    mh, mw = mask.shape

    def region_at(p):
        x, y = px(p)
        if not (0 <= x < mw and 0 <= y < mh):
            return 0
        if regions[y, x] and stats[regions[y, x], cv2.CC_STAT_AREA] >= MIN_ROOM_SF * s * s:
            return int(regions[y, x])
        if regions[y, x] and stats[regions[y, x], cv2.CC_STAT_AREA] >= 1.5 * s * s:
            return 0  # the name is in a space of its own that is too small to be measured: not the room next door
        r = int(s / 2)  # the text sits on a line or inside a tag box: take the largest region right around it
        near = np.unique(regions[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1])
        return max((int(i) for i in near if i), key=lambda i: stats[i, cv2.CC_STAT_AREA], default=0)

    def outside(i):
        x, y, w, h, _ = stats[i]
        return x == 0 or y == 0 or x + w >= mw or y + h >= mh

    polys = {}

    def outline(i):
        if i not in polys:
            x, y, w, h, _ = stats[i]
            m = 3
            comp = np.zeros((h + 2 * m, w + 2 * m), np.uint8)
            comp[m:m + h, m:m + w] = regions[y:y + h, x:x + w] == i
            comp = cv2.dilate(comp, np.ones((3, 3), np.uint8))  # out to the wall faces
            contours, _h = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            c = cv2.approxPolyDP(max(contours, key=cv2.contourArea), max(1.5, 0.2 * s), True).reshape(-1, 2)
            pts = [[float(a + x - m) / s + ox, float(b + y - m) / s + oy] for a, b in c]
            polys[i] = rectify(pts, max_shift=0.5) if len(pts) >= 3 else []
        return polys[i]

    held = defaultdict(list)  # region -> labels inside it
    unplaced = []
    # A name printed far from any wall is a legend, a table or a title, not a room of this plan.
    near_walls = cv2.dilate(walls_only, np.ones((int(3 * s) | 1,) * 2, np.uint8))
    for label, shown in zip(labels, label_names):
        x, y = px(label["at"])
        if not (0 <= x < mw and 0 <= y < mh):
            continue
        i = region_at(label["at"])
        if i and not outside(i) and stats[i, cv2.CC_STAT_AREA] >= MIN_ROOM_SF * s * s:
            held[i].append((label, shown))
        elif (near_walls[y, x] or i) and not OUTDOOR.search(label["name"]):  # open to the air: no outline to miss
            unplaced.append((label, shown))

    notes = defaultdict(list)  # region -> (flag, change in confidence) from a repair

    # Toilet rooms: fixtures and stall partitions cut them up. Where the sheet has a heavier pen for the walls it cuts
    # through, measure again from that pen alone, and take the result only if it is the same room, grown.
    restrooms = [i for i, v in held.items() if stats[i, cv2.CC_STAT_AREA] < TINY_RESTROOM * s * s
                 and any(RESTROOM.search(x[0]["name"]) and not re.search(r"STOR|CLOSET", x[0]["name"]) for x in v)]
    length = np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1])
    cut_pen = segs[widths >= CUT_PT] if length[widths >= CUT_PT].sum() >= 0.02 * length.sum() else segs[:0]
    heavy_faces, heavy_strips = _walls(_merge(cut_pen)) if restrooms and len(cut_pen) else ([], [])
    if heavy_strips:
        thick = _draw_walls(shape, heavy_faces, heavy_strips, fills, px, s)
        cut_walls = thick.copy()

        def in_cut_wall(p):
            x, y = px(p)
            return 0 <= y < mh and 0 <= x < mw and cut_walls[max(0, y - 3):y + 4, max(0, x - 3):x + 4].any()

        for p, q, width, thk, glazed in _bridges(heavy_strips, drawn):
            cv2.line(thick, px(p), px(q), 255, max(2, int(thk * s)))
        for p, q, w in doors:  # only doors hung in those walls: a stall door must not close off its stall
            ux, uy = (q[0] - p[0]) / w, (q[1] - p[1]) / w
            if (any(in_cut_wall((p[0] - ux * d, p[1] - uy * d)) for d in (0.25, 0.6))
                    and any(in_cut_wall((q[0] + ux * d, q[1] + uy * d)) for d in (0.25, 0.6))):
                cv2.line(thick, px(p), px(q), 255, max(3, int(0.3 * s)))
        _, big, big_stats = _regions(thick, s)
        for i in restrooms:
            found_at = set()
            for label, _ in held[i]:
                x, y = px(label["at"])
                r = int(s)
                near = big[max(0, y - r):y + r + 1, max(0, x - r):x + r + 1]
                values, counts = np.unique(near[near > 0], return_counts=True)
                found_at.add(int(values[counts.argmax()]) if len(values) else 0)
            j = found_at.pop() if len(found_at) == 1 else 0
            if not j:
                continue
            x, y, w, h, area = big_stats[j]
            small = int(stats[i, cv2.CC_STAT_AREA])
            if x == 0 or y == 0 or x + w >= mw or y + h >= mh or not 1.4 * small <= area <= min(450 * s * s, 25 * small):
                continue
            piece = big[y:y + h, x:x + w] == j
            under = regions[y:y + h, x:x + w]  # a view: writing to it changes `regions`
            shared = np.bincount(under[piece], minlength=len(stats))
            if shared[i] < 0.8 * small or any(shared[k] > 0.5 * stats[k, cv2.CC_STAT_AREA] for k in held if k != i):
                continue
            ix, iy, iw, ih, _ = stats[i]
            own = regions[iy:iy + ih, ix:ix + iw]
            own[own == i] = 0
            swallowed = np.unique(under[piece])  # the pockets between the partitions are part of this room
            under[piece & ~np.isin(under, [k for k in held if k != i])] = i
            for k in swallowed:
                if k and k not in held and not (regions == k).any():
                    stats[k, cv2.CC_STAT_AREA] = 0
            ys, xs = np.nonzero(under == i)
            stats[i] = (xs.min() + x, ys.min() + y, xs.max() - xs.min() + 1, ys.max() - ys.min() + 1, len(xs))
            notes[i].append(("Fixtures and stall partitions were ignored to make this outline, keeping the heaviest "
                             "walls only. Check it.", -0.2))

    # One outline holding several names: an open plan is one floor area; anything else is divided where it narrows.
    for i in [i for i, v in held.items() if len(v) > 1]:
        inside = held[i]
        if all(OPEN_PLAN.match(label["name"]) for label, _ in inside):
            continue
        x, y, w, h, _area = stats[i]
        part = np.pad((regions[y:y + h, x:x + w] == i).astype(np.uint8), 2)
        seeds = [(px(label["at"])[0] - x + 2, px(label["at"])[1] - y + 2) for label, _ in inside]
        made = False
        for piece, members in _divide(part, seeds, [label["name"] for label, _ in inside], s):
            ys, xs = np.nonzero(piece)
            if len(xs) < MIN_ROOM_SF * s * s:
                unplaced += [inside[m] for m in members]
                continue
            j = len(stats)
            rows, cols = ys - 2 + y, xs - 2 + x
            regions[rows, cols] = j
            stats = np.vstack([stats, [cols.min(), rows.min(), cols.max() - cols.min() + 1,
                                       rows.max() - rows.min() + 1, len(cols)]]).astype(stats.dtype)
            made = True
            held[j] = [inside[m] for m in members]
            notes[j] = notes[i] + [("This room was divided from its neighbour at a narrow opening where no wall was "
                                    "read. Check the dividing line.", -0.2)]
        if made:  # the parts replace the whole
            del held[i]
            own = regions[y:y + h, x:x + w]
            own[own == i] = 0
            stats[i, cv2.CC_STAT_AREA] = 0

    if held:  # names far from every measured room are title block or notes
        found = [stats[i][:4] for i in held]
        left, top = min(b[0] for b in found) - 8 * s, min(b[1] for b in found) - 8 * s
        right, bottom = max(b[0] + b[2] for b in found) + 8 * s, max(b[1] + b[3] for b in found) + 8 * s
        unplaced = [v for v in unplaced if left <= px(v[0]["at"])[0] <= right and top <= px(v[0]["at"])[1] <= bottom]

    # Outlines with no label are reported only among the labelled rooms, so tables and title blocks are not "rooms".
    boxes = [stats[i][:4] for i in held]
    zone = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[0] + b[2] for b in boxes),
            max(b[1] + b[3] for b in boxes)) if boxes else None
    blanks = []
    for i in range(1, n):  # parts made by dividing have names, so only the first `n` regions can be blank
        x, y, w, h, area = stats[i]
        if i in held or outside(i) or area < MIN_BLANK_SF * s * s:  # an emptied region has area 0
            continue
        if zone and not (zone[0] - s <= x + w / 2 <= zone[2] + s and zone[1] - s <= y + h / 2 <= zone[3] + s):
            continue
        blanks.append(i)

    direction = np.degrees(np.arctan2(segs[:, 3] - segs[:, 1], segs[:, 2] - segs[:, 0])) % 90
    diagonals = segs[(direction > 8) & (direction < 82) & (length > 1.5)]
    rooms, voids = [], 0
    sill_lines = _merge(segs[widths >= SILL_PEN])
    for i in list(held) + blanks:
        pts = outline(i)
        if len(pts) < 3:
            continue
        inside = held.get(i, [])
        sill = 0.0
        if inside and not any(RESTROOM.search(v[0]["name"]) for v in inside):
            pts, sill = _to_sill(pts, sill_lines)
        ring = np.array(pts, np.float32)
        area = abs(cv2.contourArea(ring))
        perimeter = sum(math.dist(pts[j - 1], pts[j]) for j in range(len(pts)))
        if not inside and area / max(perimeter, 1) < 1.0:
            continue  # a sliver: a wall cavity or a chase, not a room
        flags = []
        if sill:
            flags.append(f"Cut back {sill:.1f} ft to a sill line along one side. Check that the floor stops there.")
        number = name = ""
        crossed = _crossed(ring, diagonals)
        if crossed and not inside:
            voids += 1
            continue
        if inside:
            inside.sort(key=lambda v: (bool(NOOK.match(v[0]["name"])), not v[0]["number"], v[0]["at"][1]))
            first = inside[0][0]
            if len(inside) <= 2:  # with more names than that, choosing one of them would be a guess
                number, name = first["number"], first["name"]
            confidence = 0.8 if number and name else 0.65
            printed = [v[0]["sf"] for v in inside]
            names_here = [v[0]["name"] for v in inside]
            open_here = [v[0] for v in inside if OPEN_PLAN.match(v[0]["name"])]
            nooks = [v[0] for v in inside if NOOK.match(v[0]["name"])]
            if len(inside) > 1 and open_here and len(open_here) + len(nooks) == len(inside) and (
                    not nooks or len(open_here) > 1):
                name, number = " + ".join(dict.fromkeys(x["name"] for x in open_here)), open_here[0]["number"]
                total = sum(x["sf"] for x in open_here) if all(x["sf"] for x in open_here) else 0
                agrees = total and abs(area - total) <= 0.12 * total
                confidence = (0.8 if agrees else 0.4) - (0.1 if nooks else 0)
                flags.append(f"Open plan: {', '.join(v[1] for v in inside[:6])} share one floor area"
                             + (f" ({area:.0f} SF measured, {total:.0f} SF printed)." if total else ".")
                             + ("" if agrees else " Check it, or split it if the finishes differ."))
            elif len(inside) > 1:
                confidence = 0.3
                flags.append(f"This outline holds {len(inside)} room names ({', '.join(v[1] for v in inside[:6])}): "
                             "an open plan, or a wall that was not read. Split it before using the area.")
                unplaced += inside[1:] if name else inside
            if first["sf"] and len(inside) == 1:
                if abs(area - first["sf"]) <= 0.12 * first["sf"]:
                    confidence = min(0.95, confidence + 0.15)
                else:
                    confidence = min(confidence, 0.35)
                    flags.append(f"The outline is {area:.0f} SF but the plan prints {first['sf']:.0f} SF. Check it.")
        else:
            confidence = 0.25
            flags.append("No room name or number was found inside this outline. Confirm it is a room.")
        for note, change in notes.get(i, ()):
            flags.append(note)
            confidence += change
        if inside and any(OUTDOOR.search(v[0]["name"]) for v in inside):
            confidence = min(confidence, 0.15)
            flags.append("This is named as outdoor or roof space, which usually takes no interior floor finish.")
        if crossed:
            confidence = min(confidence, 0.2)
            flags.append("The outline is crossed out on the plan, as a shaft, lift or void is. It may take no finish.")
        doors_here = [w for p, q, w in doors if _on_outline(ring, p, q)]
        gaps_here = [w for p, q, w in bridges if _on_outline(ring, p, q)]
        if gaps_here:
            flags.append(f"{len(gaps_here)} opening(s) with no door swing ({sum(gaps_here):.1f} LF) were closed to make "
                         "this outline and are counted as openings. Check them.")
            confidence -= 0.1
        # A lobby or corridor turns many corners as it is; a room with that many has usually been cut into.
        if len(pts) > (48 if set(re.findall(r"[A-Z]+", name.upper())) & CIRCULATION else 24):
            flags.append("The outline is very irregular. Check that fixtures or furniture did not cut into it.")
            confidence -= 0.15
        if not doors_here and not gaps_here and inside and area >= SMALL_ROOM_SF and not NO_DOOR_ASSUMED.search(name) \
                and _glazed(ring, panes):
            # A room has a way in. A sliding or framed glass door is drawn like the glass beside it and is not read.
            doors_here = [DOOR_WIDTH_DEFAULT_FT]
            flags.append(f"No door could be read in this glass-fronted room: one {DOOR_WIDTH_DEFAULT_FT:.0f}'-0\" door "
                         "is assumed and taken off the wall base. Confirm it.")
        cap, why = _doubts(name, area, perimeter, doors_here, gaps_here)
        if why:
            confidence = min(confidence, cap)
            flags.append(why)
        rooms.append(Room(number=number, name=name, points=[[round(x * ppf, 1), round(y * ppf, 1)] for x, y in pts],
                          area_sf=round(float(area), 1), perimeter_lf=round(perimeter, 1),
                          door_width_lf=round(min(sum(doors_here) + sum(gaps_here), perimeter), 1),
                          door_count=len(doors_here) + len(gaps_here), confidence=round(max(0.05, confidence), 2),
                          flags=flags))

    if len(rooms) > MAX_ROOMS:
        warnings.append(f"More than {MAX_ROOMS} outlines were found; only the most reliable are kept.")
        rooms = sorted(rooms, key=lambda r: -r.confidence)[:MAX_ROOMS]
    rooms.sort(key=lambda r: (min(p[1] for p in r.points) // (10 * ppf), min(p[0] for p in r.points)))
    if voids:
        warnings.append(f"{voids} crossed-out outline(s) (shafts, lifts or voids) were left out.")
    if not rooms:
        warnings.append("No closed rooms were found. Trace them by hand.")
    if unplaced:
        warnings.append(f"{len(unplaced)} {NO_OUTLINE}")
    return RoomsResult(rooms=rooms, unplaced_labels=[shown for _, shown in unplaced], warnings=warnings)
