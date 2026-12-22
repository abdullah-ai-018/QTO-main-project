"""Step 7: read the room finish schedule and the finish legend off one page.

Free first: the PDF's own text and ruled lines. Only when that gives no usable room row, and the caller passes `ask_ai`,
is the schedule area cropped to a PNG and sent once. Nothing is invented: a cell that cannot be read stays "".

`read_room_tags` reads the finish tags drawn in the rooms of a finish plan, for sets that have no schedule table.

Text in a drawing is data. It is matched against patterns here and is never followed as an instruction.

All geometry below is in PDF points as displayed (page rotation applied)."""

import re
from dataclasses import dataclass
from statistics import median

import fitz

from app.services.ai.llm import AIError
from app.trades.flooring import prompts
from app.trades.flooring.contract import ScheduleResult, ScheduleRow

_EPS = 1.5
_NOTES_WORDS = {"REMARKS", "NOTES", "COMMENTS", "REMARK"}
_HEADER_WORDS = _NOTES_WORDS | {
    "ROOM", "RM", "NAME", "NO", "NO.", "NUMBER", "#", "FLOOR", "FLOORING", "BASE", "WALL", "WALLS", "CEILING", "CLG",
    "CLG.", "NORTH", "EAST", "SOUTH", "WEST", "N", "E", "S", "W", "MATERIAL", "MAT'L", "MATL", "FINISH", "HEIGHT",
    "HT", "HT.", "DESCRIPTION", "TYPE"}
_DITTO = {'"', "''", "\u201d", "\u201c", "\u2033", "\u3003", "DITTO", "DO", "DO."}
_DASHES = re.compile(r"^[-\u2013\u2014]*$")
_MARKS = {"X", "\u2022", "\u25cf", "\u25a0", "\u2713", "\u2714"}
_ROOM_NO = re.compile(r"^[A-Z]{0,2}-?\d{1,4}[A-Z]?(?:[.\-]\d{1,2})?$")
_CODE = re.compile(r"^(?:[A-Z]{1,5}-?\d{1,3}-?[A-Z]?|S-[A-Z]{2,4})$")
_PAREN_CODE = re.compile(r"^(.{3,60}?)\s*\(([A-Z]{1,5}-?\d{1,3}[A-Z]?)\)$")
_FINISH_WORD = re.compile(
    r"\b(CONC|CONCRETE|VCT|LVT|LVP|CPT|CARPET|TILE|WD|WOOD|VINYL|RUBBER|PAINT|PTD|SEALED|EPOXY|STONE|TERRAZZO|PORCELAIN|"
    r"CERAMIC|RESILIENT|LINOLEUM|BROADLOOM|NONE|ETR|EXIST|EXISTING|TBD)\b|\b(C\.T|P\.T|S\.T|T\.B\.D)\b")
_SHEET_NO = re.compile(r"^[A-Z]{1,2}-\d{3}(\.\d+)?$")
_TITLE = re.compile(r"(FINISH|MATERIAL)E?S?\b.*\b(SCHEDULES?|LEGEND|KEY)\b|\b(SCHEDULE|LEGEND)\b.*\bFINISH(ES)?\b")
_ANY_TITLE = re.compile(r"\b(SCHEDULES?|LEGEND)\b")
_AFTER_TABLE = re.compile(r"^(ABBR|NOTES?:|SCHEDULE\b)|\b(SCHEDULES?|LEGEND)$")
_NOT_TITLE = re.compile(r"\b(REFER|SEE|PER|FOR|KEYNOTES?|NOTES?|PLAN LEGEND|KEY PLAN)\b")


# ------------------------------------------------------------------ page text and ruled lines

@dataclass(frozen=True)
class _Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return self.y1 - self.y0


def _words(page) -> list[_Word]:
    matrix = page.rotation_matrix
    out = []
    for w in page.get_text("words"):
        r = fitz.Rect(w[:4]) * matrix
        r.normalize()
        if len(w[4]) > 2 and r.height > r.width * 1.5:
            continue  # text running up the sheet (dimensions, title block spine) is not a table cell
        out.append(_Word(r.x0, r.y0, r.x1, r.y1, w[4]))
    return out


def _merge(segments: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """(position, start, end) pieces drawn cell by cell joined into whole rules."""
    out: list[list[float]] = []
    for pos, a, b in sorted(segments):
        for rule in reversed(out):
            if pos - rule[0] > 1.0:
                out.append([pos, a, b])
                break
            if a <= rule[2] + 2 and b >= rule[1] - 2:
                rule[1], rule[2] = min(rule[1], a), max(rule[2], b)
                break
        else:
            out.append([pos, a, b])
    return [tuple(rule) for rule in out]


class _Rules:
    """The straight ruled lines of the page, horizontal as (y, x0, x1) and vertical as (x, y0, y1)."""

    def __init__(self, page):
        self.width = page.rect.width
        m = page.rotation_matrix
        hs, vs = [], []

        def add(p, q):
            x0 = p[0] * m.a + p[1] * m.c + m.e
            y0 = p[0] * m.b + p[1] * m.d + m.f
            x1 = q[0] * m.a + q[1] * m.c + m.e
            y1 = q[0] * m.b + q[1] * m.d + m.f
            if abs(y1 - y0) < 0.7 and abs(x1 - x0) > 4:
                hs.append(((y0 + y1) / 2, min(x0, x1), max(x0, x1)))
            elif abs(x1 - x0) < 0.7 and abs(y1 - y0) > 4:
                vs.append(((x0 + x1) / 2, min(y0, y1), max(y0, y1)))

        for path in page.get_cdrawings():
            for item in path.get("items", ()):
                if item[0] == "l":
                    add(item[1], item[2])
                    continue
                if item[0] == "re":
                    x0, y0, x1, y1 = item[1]
                elif item[0] == "qu":
                    xs, ys = [p[0] for p in item[1]], [p[1] for p in item[1]]
                    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
                else:
                    continue
                if abs(x1 - x0) < 2.5:  # a rule drawn as a thin filled box
                    add(((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1))
                elif abs(y1 - y0) < 2.5:
                    add((x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2))
                else:
                    for p, q in (((x0, y0), (x1, y0)), ((x0, y1), (x1, y1)), ((x0, y0), (x0, y1)), ((x1, y0), (x1, y1))):
                        add(p, q)
        self.h = _merge(hs)
        self.v = _merge(vs)

    def xs_at(self, y: float, x0: float, x1: float) -> list[float]:
        """x of every vertical rule crossing height y, between x0 and x1."""
        found = sorted(x for x, a, b in self.v if a - _EPS <= y <= b + _EPS and x0 - 3 <= x <= x1 + 3)
        out: list[float] = []
        for x in found:
            if not out or x - out[-1] > 2.5:
                out.append(x)
        return out

    def ys_at(self, x: float) -> list[float]:
        """y of every horizontal rule crossing x."""
        out: list[float] = []
        for y in sorted(y for y, a, b in self.h if a - _EPS <= x <= b + _EPS):
            if not out or y - out[-1] > 2.5:
                out.append(y)
        return out

    def extent(self, x: float, y: float, reach: float) -> tuple[float, float] | None:
        """Width of the table: the widest horizontal rule crossing x within `reach` of y."""
        near = [(b - a, a, b) for ry, a, b in self.h
                if a - _EPS <= x <= b + _EPS and abs(ry - y) <= reach and b - a < 0.97 * self.width]  # not the frame
        if not near:
            return None
        _, a, b = max(near)
        return a, b


def _lines(words: list[_Word]) -> list[list[_Word]]:
    """Words grouped into printed lines, top to bottom, each left to right."""
    lines: list[list[_Word]] = []
    for w in sorted(words, key=lambda w: (w.cy, w.x0)):
        if lines and abs(w.cy - lines[-1][0].cy) <= 0.5 * max(w.h, lines[-1][0].h):
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w.x0) for line in lines]


def _segments(words: list[_Word], gap: float = 1.2) -> list[tuple[_Word, list[_Word]]]:
    """Runs of words with no wide gap: (the run as one box, its words)."""
    out = []
    for line in _lines(words):
        run = [line[0]]
        for w in line[1:] + [None]:
            if w is not None and w.x0 - run[-1].x1 <= gap * run[-1].h:
                run.append(w)
                continue
            box = _Word(run[0].x0, min(r.y0 for r in run), run[-1].x1, max(r.y1 for r in run),
                        " ".join(r.text for r in run))
            out.append((box, run))
            run = [w]
    return out


def _join(words: list[_Word]) -> str:
    return " ".join(w.text for line in _lines(words) for w in line).strip() if words else ""


# ------------------------------------------------------------------ table geometry

@dataclass
class _Table:
    columns: list[tuple[float, float]]   # x0, x1
    heads: list[set[str]]                # upper-case header words over each column, merged headers included
    cells: list[list[list[_Word]]]       # rows -> columns -> words
    ruled: bool
    box: tuple[float, float, float, float]


def _header_only(words: list[_Word]) -> bool:
    return bool(words) and all(w.text.upper().strip(":.") in _HEADER_WORDS for w in words)


def _table_over(words: list[_Word], xs: list[float]) -> bool:
    """A row of the next thing on the sheet (its heading, a notes or abbreviations block), not of this table."""
    if len(xs) < 2:
        return True
    boxes = [box for box, _ in _segments(words)] if words else []
    left = min((b.x0 for b in boxes), default=0)
    return any(_AFTER_TABLE.search(b.text.upper()) for b in boxes if b.x0 <= left + 2 * b.h)


def _column_of(columns, x: float) -> int | None:
    return next((i for i, (a, b) in enumerate(columns) if a <= x < b), None)


def _ruled_table(words: list[_Word], rules: _Rules, anchor: _Word, stop_y: float) -> _Table | None:
    h = anchor.h
    extent = rules.extent(anchor.cx, anchor.cy, 6 * h)
    if not extent:
        return None
    left, right = extent
    inside = [w for w in words if left <= w.cx <= right]
    ys = rules.ys_at(anchor.cx)
    intervals = [(a, b) for a, b in zip(ys, ys[1:]) if b > anchor.cy and a < stop_y]
    if not intervals or not intervals[0][0] <= anchor.cy <= intervals[0][1]:
        return None
    data = intervals[1:]
    header_bottom = intervals[0][1]
    while data and _header_only([w for w in inside if data[0][0] < w.cy < data[0][1]]):
        header_bottom = data[0][1]
        data = data[1:]
    if not data:
        return None
    xs = rules.xs_at((data[0][0] + data[0][1]) / 2, left, right)
    if len(xs) < 3:
        return None
    if xs[0] - left > 4 * h:
        xs = [left] + xs
    if right - xs[-1] > 4 * h:
        xs = xs + [right]
    columns = list(zip(xs, xs[1:]))

    heads: list[set[str]] = [set() for _ in columns]
    top = anchor.cy
    for w in inside:
        if not (anchor.cy - 5 * h <= w.cy < header_bottom):
            continue
        verticals = rules.xs_at(w.cy, left, right)
        lo = max((x for x in verticals if x <= w.cx), default=left)
        hi = min((x for x in verticals if x > w.cx), default=right)
        for i, (a, b) in enumerate(columns):
            if lo - 1 <= (a + b) / 2 <= hi + 1:
                heads[i].add(w.text.upper().strip(":"))
                top = min(top, w.y0)

    rows = []
    bottom = header_bottom
    for a, b in data:
        mid = (a + b) / 2
        if b - a > 40 * h or _table_over([w for w in inside if a < w.cy < b], rules.xs_at(mid, left, right)):
            break  # the ruled table ended
        cells = [[] for _ in columns]
        for w in inside:
            if a < w.cy < b:
                # a cell spanning several columns (a section title) lands in one of them and is judged by its content
                i = _column_of(columns, w.cx)
                if i is not None:
                    cells[i].append(w)
        rows.append(cells)
        bottom = b
    return _Table(columns, heads, rows, True, (left, top, right, bottom))


def _open_table(words: list[_Word], anchor: _Word, stop_y: float) -> _Table | None:
    """No ruled lines: columns are the header labels, rows are the printed lines under them."""
    h = anchor.h
    band = [w for w in words if anchor.cy - 3 * h <= w.cy <= anchor.cy + 2.5 * h
            and w.text.upper().strip(":") in _HEADER_WORDS and abs(w.cx - anchor.cx) < 70 * h]
    header_bottom = max((w.y1 for w in band), default=anchor.y1)
    # one column per label; words over each other or a single space apart are one label
    labels: list[list[_Word]] = []
    for w in sorted(band, key=lambda w: w.x0):
        if labels and w.x0 - max(v.x1 for v in labels[-1]) <= 0.6 * h:
            labels[-1].append(w)
        else:
            labels.append([w])
    if len(labels) < 3:
        return None
    centres = [(min(w.x0 for w in g) + max(w.x1 for w in g)) / 2 for g in labels]
    edges = [min(w.x0 for w in labels[0]) - 4 * h]
    edges += [(a + b) / 2 for a, b in zip(centres, centres[1:])]
    edges.append(max(w.x1 for w in labels[-1]) + 12 * h)
    columns = list(zip(edges, edges[1:]))
    heads = [{w.text.upper().strip(":") for w in g} for g in labels]

    rows, last_bottom = [], header_bottom
    for line in _lines([w for w in words if header_bottom < w.cy < stop_y and edges[0] <= w.cx < edges[-1]]):
        if line[0].y0 - last_bottom > 3.5 * h:
            break
        last_bottom = max(w.y1 for w in line)
        cells = [[] for _ in columns]
        for w in line:
            cells[_column_of(columns, w.cx)].append(w)
        rows.append(cells)
    top = min((w.y0 for w in band), default=anchor.y0)
    return _Table(columns, heads, rows, False, (edges[0], top, edges[-1], last_bottom))


# ------------------------------------------------------------------ the room schedule

def _roles(table: _Table) -> dict[str, list[int]]:
    roles: dict[str, list[int]] = {k: [] for k in ("number", "name", "floor", "base", "wall", "ceiling", "notes")}
    for i, head in enumerate(table.heads):
        if "BASE" in head:
            roles["base"].append(i)
        elif head & {"CEILING", "CLG", "CLG."}:
            roles["ceiling"].append(i)
        elif head & _NOTES_WORDS:
            roles["notes"].append(i)
        elif head & {"WALL", "WALLS", "NORTH", "EAST", "SOUTH", "WEST"} or head in ({"N"}, {"E"}, {"S"}, {"W"}):
            roles["wall"].append(i)
        elif "NAME" in head or "DESCRIPTION" in head:
            roles["name"].append(i)
        elif head & {"FLOOR", "FLOORING"}:
            roles["floor"].append(i)
        elif head & {"ROOM", "RM", "NO", "NO.", "NUMBER", "#"}:
            roles["number"].append(i)
    # a column headed only "ROOM" holds numbers on one set and names on another: the cells say which
    for i in list(roles["number"]):
        values = [_join(row[i]).upper() for row in table.cells if row[i]]
        if values and sum(bool(_ROOM_NO.match(v)) for v in values) * 2 < len(values):
            roles["number"].remove(i)
            roles["name"].append(i)
    # "FLOOR" left of the room column is the storey, not the floor finish
    first_room = min(roles["number"] + roles["name"], default=None)
    if first_room is not None and any(i > first_room for i in roles["floor"]):
        roles["floor"] = [i for i in roles["floor"] if i > first_room]
    for part in ("floor", "wall"):
        material = [i for i in roles[part] if table.heads[i] & {"MATERIAL", "MATL", "MAT'L"}]
        if material:
            roles[part] = material
    return roles


def _value(table: _Table, row: list[list[_Word]], i: int) -> str:
    text = _join(row[i])
    if text.upper() in _MARKS:
        label = [t for t in table.heads[i] if t not in _HEADER_WORDS]
        return " ".join(sorted(label)) if label else ""
    return "" if _DASHES.match(text) else text


def _rows_of(table: _Table) -> list[ScheduleRow]:
    roles = _roles(table)
    if not (roles["floor"] and roles["base"] and (roles["number"] or roles["name"])):
        return []
    out: list[ScheduleRow] = []
    previous: dict[int, str] = {}
    for cells in table.cells:
        values, dittoed = {}, False
        for i in range(len(table.columns)):
            text = _value(table, cells, i)
            if text.upper() in _DITTO:
                text, dittoed = previous.get(i, ""), True
            values[i] = text

        def pick(part):
            return " ".join(values[i] for i in roles[part] if values[i]).strip()

        number, name = pick("number"), pick("name")
        floor = next((values[i] for i in roles["floor"] if values[i]), "")
        base = next((values[i] for i in roles["base"] if values[i]), "")
        walls = [(i, values[i]) for i in roles["wall"] if values[i]]
        distinct = list(dict.fromkeys(v for _, v in walls))
        wall = " / ".join(distinct)
        notes = pick("notes")
        if len(distinct) > 1 and len(roles["wall"]) > 1:
            sides = {"NORTH": "N", "EAST": "E", "SOUTH": "S", "WEST": "W", "N": "N", "E": "E", "S": "S", "W": "W"}
            per_side = ", ".join(f"{next((sides[t] for t in table.heads[i] if t in sides), '?')}: {v}" for i, v in walls)
            notes = f"{notes} (walls {per_side})".strip()

        number_ok = bool(_ROOM_NO.match(number.upper()))
        if number and not number_ok:
            number = ""
        finishes = bool(floor or base or wall)
        if not table.ruled and out and not number and not finishes and (name or notes):
            out[-1].room_name = f"{out[-1].room_name} {name}".strip()   # a wrapped name or remark
            out[-1].notes = f"{out[-1].notes} {notes}".strip()
            continue
        if not (number or name) or not (finishes or number) or not (number or finishes and len(name) < 120):
            continue
        previous.update({i: v for i, v in values.items() if v})
        confidence = 1.0 if table.ruled else 0.75
        confidence -= 0.15 if dittoed else 0.0
        confidence -= 0.2 if not floor else 0.0
        out.append(ScheduleRow(number, name, floor, base, wall, notes, "pdf_text", round(confidence, 2)))
    # a drawing index or an abbreviation list can carry the same header words; its cells do not read as floor finishes
    floors = [r.floor.upper() for r in out if r.floor]
    likely = sum(any(_code(part) for part in re.split(r"[/,&+]", f)) or bool(_FINISH_WORD.search(f)) for f in floors)
    return out if not floors or likely * 2 >= len(floors) else []


def _anchors(words: list[_Word]) -> list[_Word]:
    """Every "BASE" that sits in a table header with "FLOOR" and a room column near it."""
    found = []
    floors = [w for w in words if w.text.upper() in ("FLOOR", "FLOORING")]
    rooms = [w for w in words if w.text.upper().strip(":.") in ("ROOM", "RM", "NAME", "NO", "NUMBER")]
    for base in (w for w in words if w.text.upper() == "BASE"):
        def near(w, base=base):
            return abs(w.cy - base.cy) <= 4 * base.h and abs(w.cx - base.cx) <= 60 * base.h
        if any(near(f) and abs(f.cx - base.cx) > base.h for f in floors) and any(near(r) for r in rooms):
            found.append(base)
    return found


def _read_rooms(words: list[_Word], rules: _Rules) -> tuple[list[ScheduleRow], list[tuple]]:
    rows: list[ScheduleRow] = []
    boxes: list[tuple] = []
    seen: set[tuple] = set()
    anchors = sorted(_anchors(words), key=lambda w: (w.cy, w.x0))
    for anchor in anchors:
        if any(b[0] <= anchor.cx <= b[2] and b[1] <= anchor.cy <= b[3] for b in boxes):
            continue
        # a schedule continued further down the sheet starts with its own header: stop before it
        stop_y = min((a.cy - 3 * a.h for a in anchors
                      if a.cy > anchor.cy + 6 * anchor.h and abs(a.cx - anchor.cx) < 20 * anchor.h), default=1e9)
        table = _ruled_table(words, rules, anchor, stop_y)
        found = _rows_of(table) if table else []
        if not found:
            table = _open_table(words, anchor, stop_y)
            found = _rows_of(table) if table else []
        if not found:
            continue
        boxes.append(table.box)
        for row in found:
            key = (row.room_number, row.room_name, row.floor, row.base, row.wall)
            if key not in seen:
                seen.add(key)
                rows.append(row)
    return rows, boxes


# ------------------------------------------------------------------ the finish legend / material key

def _titles(words: list[_Word]) -> list[_Word]:
    out = []
    for box, _ in _segments(words):
        text = box.text.upper()
        if len(text) > 60 or not _TITLE.search(text) or _NOT_TITLE.search(text):
            continue
        if not any(_SHEET_NO.match(w.text) and abs(w.cy - box.cy) < 0.6 * box.h and 0 <= box.x0 - w.x1 < 15 * box.h
                   for w in words):  # a line of the drawing index is not a heading
            out.append(box)
    return out


def _code(text: str) -> str:
    """"CS-01 S" and "WB -1" are the codes CS-01S and WB-1; anything else is not a code."""
    compact = re.sub(r"\s+", "", text.upper()).strip("*")
    return compact if len(text) <= 12 and _CODE.match(compact) else ""


_SECTION = re.compile(r"^(?:FLOOR|WALL|CEILING|BASE|MILLWORK) FINISH(?:ES)?$")
_LEFT_OUT = re.compile(r"^(?:OMITTED|NOT USED|DELETED)\b")


def _legend_table(words: list[_Word], rules: _Rules, head: _Word, sectioned: bool = False) -> dict[str, str]:
    """A legend laid out as a table headed TAG / CODE / MARK.

    With `sectioned` the table needs no title near it, so it must prove what it is with a row such as "FLOOR FINISH"."""
    h = head.h
    extent = rules.extent(head.cx, head.cy, 4 * h)
    if not extent:
        return {}
    left, right = extent
    ys = rules.ys_at(head.cx)
    intervals = [(a, b) for a, b in zip(ys, ys[1:]) if b > head.cy]
    if len(intervals) < 2 or not intervals[0][0] <= head.cy <= intervals[0][1]:
        return {}
    # section rows span the table and a revision cloud adds strokes to a row: take the columns most rows share
    seen: dict[tuple, list] = {}
    for a, b in intervals[:12]:
        got = rules.xs_at((a + b) / 2, left, right)
        if len(got) >= 3:
            seen.setdefault(tuple(round(x) for x in got), []).append(got)
    if not seen:
        return {}
    xs = max(seen.values(), key=lambda same: (len(same), len(same[0])))[0]
    xs = ([left] if xs[0] - left > 4 * h else []) + xs + ([right] if right - xs[-1] > 4 * h else [])
    columns = list(zip(xs, xs[1:]))
    a0, b0 = intervals[0]
    heads = [_join([w for w in words if a0 < w.cy < b0 and a <= w.cx < b]).upper() for a, b in columns]
    code_col = _column_of(columns, head.cx)
    if code_col is None or not any(re.search(r"DESCRIPTION|TYPE|MATERIAL", t) for t in heads):
        return {}
    wanted = [i for i, t in enumerate(heads) if i != code_col and re.search(
        r"DESCRIPTION|TYPE|MATERIAL|MFR|MANUF|MODEL|PRODUCT|COLOR|SIZE|FINISH", t)]
    remarks = [i for i, t in enumerate(heads) if set(t.split()) & _NOTES_WORDS]
    legend: dict[str, str] = {}
    proven = not sectioned
    for a, b in intervals[1:]:
        mid = (a + b) / 2
        row = [w for w in words if a < w.cy < b and left <= w.cx <= right]
        if b - a > 40 * h or _table_over(row, rules.xs_at(mid, left, right)):
            break
        cells = [[w for w in row if x0 <= w.cx < x1] for x0, x1 in columns]
        code = _code(_join(cells[code_col]))
        if not code:
            proven = proven or bool(_SECTION.match(_join(row).upper().strip(" :")))
            continue
        parts = [_join(cells[i]) for i in wanted]
        parts = [p for p in parts if p and not _DASHES.match(p)]
        if parts and _LEFT_OUT.match(parts[0].upper()):
            continue  # "FF-2 OMITTED FROM SCOPE" is no material
        if len(parts) < 2:
            parts += [_join(cells[i]) for i in remarks if cells[i]]
        if parts:
            legend.setdefault(code, ", ".join(parts)[:160])
    return legend if proven else {}


def _legend_list(words: list[_Word], title: _Word) -> dict[str, str]:
    """A legend with no ruled table: a column of codes, each followed by what it is; or "CARPET (CPT1)"."""
    h = title.h
    region = [w for w in words if w.y0 >= title.y1 - 1 and w.cy <= title.cy + 60 * h
              and title.x0 - 25 * h <= w.cx <= title.x1 + 40 * h]
    legend: dict[str, str] = {}
    if not region:
        return legend
    segments = _segments(region, gap=1.5)
    for box, _ in segments:
        match = _PAREN_CODE.match(box.text.upper())
        if match and "LEGEND" in title.text.upper():
            legend.setdefault(match.group(2), match.group(1).strip())
    last_y = title.y1
    for line in _lines(region):
        for n, w in enumerate(line):
            code = _code(w.text)
            if not code or _SHEET_NO.match(code) or (n and w.x0 - line[n - 1].x1 < 1.5 * w.h) or w.y0 - last_y > 12 * h:
                continue
            desc, end = [], w.x1
            for other in line[n + 1:]:
                if other.x0 - end > (8 if not desc else 2.5) * w.h or _code(other.text) and other.x0 - end > 1.5 * w.h:
                    break
                desc.append(other.text)
                end = other.x1
            text = " ".join(desc).strip(" -=:")
            if len(text) >= 3 and re.search(r"[A-Za-z]{3}", text):
                legend.setdefault(code, text[:160])
                last_y = w.y1
    return legend


def _abbreviations(words: list[_Word], near: tuple) -> dict[str, str]:
    """An "ABBREVIATIONS" block under a schedule: C.T. CERAMIC TILE, P.T. PORCELAIN TILE."""
    legend: dict[str, str] = {}
    for title in (w for w in words if w.text.upper().startswith("ABBR")):
        if not (near[0] - 20 <= title.cx <= near[2] and near[1] <= title.cy <= near[3] + 25 * title.h):
            continue
        block = [w for w in words if title.y0 - 1 <= w.cy <= title.cy + 5 * title.h
                 and near[0] - 20 <= w.cx <= near[2] and w != title]
        runs = [box.text for box, _ in _segments(block, gap=0.8)]
        for short, long in zip(runs, runs[1:]):
            if len(short) <= 7 and " " not in short and "." in short and len(long) > len(short):
                legend.setdefault(short.upper(), long)
    return legend


def _read_legend(words: list[_Word], rules: _Rules, room_boxes: list[tuple]) -> dict[str, str]:
    outside = [w for w in words if not any(b[0] <= w.cx <= b[2] and b[1] <= w.cy <= b[3] for b in room_boxes)]
    titles = _titles(outside)
    headings = [box for box, _ in _segments(outside)
                if len(box.text) <= 60 and _ANY_TITLE.search(box.text.upper()) and not _NOT_TITLE.search(box.text.upper())]
    heads = [w for w in outside if w.text.upper().strip(":.") in ("TAG", "CODE", "MARK", "SYMBOL", "KEY", "ABBR")]
    legend: dict[str, str] = {}
    for title in titles:
        tabled: dict[str, str] = {}
        for head in heads:
            if not (0 < head.cy - title.cy <= 6 * title.h and abs(head.cx - title.cx) <= 60 * title.h):
                continue
            between = any(title.cy + title.h < t.cy < head.cy and abs(t.cx - head.cx) <= 40 * t.h for t in headings)
            if not between:
                tabled.update(_legend_table(outside, rules, head))
        for code, text in (tabled or _legend_list(outside, title)).items():
            legend.setdefault(code, text)
    # a schedule sheet whose title is only in the title block, far from its table
    for head in heads:
        if head.text.upper().strip(":.") in ("TAG", "CODE", "MARK"):
            for code, text in _legend_table(outside, rules, head, sectioned=True).items():
                legend.setdefault(code, text)
    for box in room_boxes:
        for code, text in _abbreviations(words, box).items():
            legend.setdefault(code, text)
    return legend


# ------------------------------------------------------------------ the one AI call

def _pictures(page) -> list[fitz.Rect]:
    """Sizeable pictures on the page, as displayed. A schedule pasted from a spreadsheet is one of these."""
    out = []
    for info in page.get_image_info():
        r = fitz.Rect(info["bbox"]) * page.rotation_matrix
        r.normalize()
        r &= page.rect
        if r.width * r.height > 0.02 * page.rect.width * page.rect.height:
            out.append(r)
    return out


def _schedule_titles(words: list[_Word]) -> list[_Word]:
    return [t for t in _titles(words) if "SCHEDULE" in t.text.upper() and "FINISH" in t.text.upper()]


def _ai_area(page, words: list[_Word], legend: dict) -> fitz.Rect | None:
    """Where the schedule is, for the crop; None when nothing on the page says there is one to read."""
    full = page.rect
    if len(words) < 30:
        return full  # a scan, or text drawn as lines: there is nothing to locate it by
    anchors = _anchors(words)
    titles = _schedule_titles(words)
    pictures = _pictures(page)
    if pictures and titles and not anchors:
        area = fitz.Rect(pictures[0])
        for r in pictures[1:]:
            area |= r
    elif anchors:
        a = anchors[0]
        area = fitz.Rect(a.x0 - 0.35 * full.width, a.y0 - 0.1 * full.height,
                         a.x1 + 0.35 * full.width, a.y1 + 0.45 * full.height)
    elif titles and (not legend or any("ROOM" in t.text.upper() for t in titles)):
        t = max(titles, key=lambda t: t.h)  # a heading is set larger than a mention of it; it sits above or below
        area = fitz.Rect(t.x0 - 0.3 * full.width, t.y0 - 0.45 * full.height,
                         t.x1 + 0.3 * full.width, t.y1 + 0.45 * full.height)
    else:
        return None
    return area & full


def _png(page, area: fitz.Rect) -> bytes:
    zoom = min(200 / 72, 3000 / max(area.width, area.height))
    return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=area).tobytes("png")


def _cell(item: dict, key: str, limit: int = 80) -> str:
    value = item.get(key)
    text = " ".join(value.split()) if isinstance(value, str) else ""
    return "" if _DASHES.match(text) else text[:limit]


def _ai_result(data: dict, words: list[_Word]) -> tuple[list[ScheduleRow], dict[str, str], list[str]]:
    printed = re.sub(r"\s+", "", " ".join(w.text for w in words)).upper()
    checkable = len(words) >= 30
    rows, warnings, unseen = [], [], 0
    items = data.get("rows") if isinstance(data, dict) else None
    for item in (items if isinstance(items, list) else [])[:400]:
        if not isinstance(item, dict):
            continue
        row = ScheduleRow(_cell(item, "room_number", 20), _cell(item, "room_name"), _cell(item, "floor"),
                          _cell(item, "base"), _cell(item, "wall"), _cell(item, "notes", 200), "ai", 0.6)
        if not (row.room_number or row.room_name):
            continue
        if not row.floor:
            row.confidence = 0.5
        codes = [c for c in (row.floor, row.base, row.wall) if _code(c)]
        if checkable and any(re.sub(r"\s+", "", c).upper() not in printed for c in codes):
            row.confidence, unseen = 0.3, unseen + 1
        rows.append(row)
    if unseen:
        warnings.append(f"{unseen} row(s) read by AI carry a finish code that is not in the page's own text; check them.")
    legend = {}
    listed = data.get("legend") if isinstance(data, dict) else None
    for item in (listed if isinstance(listed, list) else [])[:200]:
        if isinstance(item, dict) and _cell(item, "code", 20) and _cell(item, "description", 160):
            legend[re.sub(r"\s+", "", _cell(item, "code", 20)).upper()] = _cell(item, "description", 160)
    return rows, legend, warnings


# ------------------------------------------------------------------ entry point

def read_schedule(page, ask_ai=None) -> ScheduleResult:
    """The room finish schedule and finish legend printed on `page`.

    ask_ai(system, prompt, schema, images) -> (data, usage), as `trades.flooring.ai.ask_ai`. It is called at most once,
    and only when the page's own text gave no room with a finish."""
    words = _words(page)
    rows, legend = [], {}
    if words:
        rules = _Rules(page)
        rows, boxes = _read_rooms(words, rules)
        legend = _read_legend(words, rules, boxes)
    result = ScheduleResult(rows=rows, legend=legend)
    if any(r.floor or r.base or r.wall for r in rows):
        return result

    area = _ai_area(page, words, legend) if ask_ai else None
    if area is not None:
        try:
            data, result.usage = ask_ai(prompts.SCHEDULE_SYSTEM, prompts.SCHEDULE_PROMPT, prompts.SCHEDULE_SCHEMA,
                                        [_png(page, area)])
        except AIError as exc:
            result.usage = getattr(exc, "usage", None)  # a failed call can still have been billed
            result.warnings.append(f"The schedule could not be read by AI: {exc}")
        else:
            ai_rows, ai_legend, warnings = _ai_result(data, words)
            if ai_rows:
                result.rows = ai_rows
                result.warnings.append("Schedule read by AI from a picture of the page; check it against the drawing.")
            result.legend = {**ai_legend, **result.legend}
            result.warnings += warnings
    if not result.rows:
        result.warnings.append("No room finish schedule rows were read on this page.")
        if ask_ai is None and words and _schedule_titles(words) and _pictures(page) and not _anchors(words):
            result.warnings.append("The finish schedule on this page looks like a picture, not text.")
    return result


# ------------------------------------------------------------------ room finish tags drawn on the plan

_PLACEHOLDER = re.compile(r"^X{1,4}-?#{1,3}$")
_PREFIX_ROLES = {"floor": ("FL", "CPT", "VCT", "LVT", "CS", "RF", "CON"), "base": ("WB", "RB", "FTB", "B"),
                 "wall": ("PT", "PNT", "WT", "WP", "FRP", "WC"), "ceiling": ("ACT", "ACP", "PCT", "GWB")}


def _tag_key(words: list[_Word]) -> list[list[str]] | None:
    """The drawing's own key to its tags, as rows of roles: [["ceiling", "wall"], ["base", "floor"]] or
    [["floor"], ["base"], ["wall"]]. None when the page draws no key."""
    for number in (w for w in words if w.text in ("###", "##", "####")):
        h = number.h
        under = [w for w in words if 0 < w.cy - number.cy <= 8 * h and abs(w.cx - number.cx) <= 6 * h]
        stacked = sorted((w for w in under if w.text.upper() in ("FLOOR", "BASE", "WALL", "CEILING")
                          and abs(w.cx - number.cx) <= 3 * h), key=lambda w: w.cy)
        if {"FLOOR", "BASE"} <= {w.text.upper() for w in stacked}:
            return [[w.text.lower()] for w in stacked]
        slots = [w for w in under if _PLACEHOLDER.match(w.text.upper())]
        labels = []
        for line in _lines([w for w in words if abs(w.cy - number.cy) <= 10 * h and abs(w.cx - number.cx) <= 30 * h]):
            for a, b in zip(line, line[1:]):
                if b.text.upper() == "FINISH" and a.text.upper() in ("FLOOR", "BASE", "WALL", "CEILING"):
                    labels.append((a.text.lower(), a.x0, b.x1, a.cy))
        if not slots or not labels:
            continue
        # each label goes to the placeholder it is drawn nearest to
        pairs = sorted((max(x0 - s.cx, s.cx - x1, 0) + abs(y - s.cy), role, i)
                       for role, x0, x1, y in labels for i, s in enumerate(slots))
        roles: dict[int, str] = {}
        for _, role, i in pairs:
            if i not in roles and role not in roles.values():
                roles[i] = role
        layout = [[roles.get(slots.index(s), "") for s in line] for line in _lines(slots)]
        if {"floor", "base"} <= set(roles.values()):
            return layout
    return None


def _tag_value(text: str) -> bool:
    parts = [p.strip() for p in re.split(r"[/,&]", text.upper())]
    return all(not p or _code(p) or _DASHES.match(p) or re.match(r"^[A-Z]{2,5}$", p) for p in parts)


def _tag_at(number: _Word, words: list[_Word], rules: _Rules, shape: tuple[int, int]):
    """(name, number, cell texts row by row) for a tag of `shape` (rows, columns) under `number`, else None."""
    h = number.h
    n_rows, n_cols = shape
    # the tag's box: of the rules right under the number, the one the number is centred on
    boxes = [(abs((a + b) / 2 - number.cx), abs(y - number.cy), a, b) for y, a, b in rules.h
             if a <= number.cx <= b and -0.5 * h <= y - number.cy <= 2 * h and 3 * h <= b - a <= 35 * h]
    left, right = min(boxes)[2:] if boxes else (number.cx - 8 * h, number.cx + 8 * h)
    near = [w for w in words if left - 1 <= w.cx <= right + 1 and abs(w.cy - number.cy) <= 12 * h]
    below = _lines([w for w in near if w.cy > number.cy + 0.6 * h])
    cells, last = [], number.cy
    for line in below[:n_rows]:
        if line[0].cy - last > 2.8 * h:
            return None
        last = line[0].cy
        if n_cols == 1:
            row = [_join(line)]
        else:
            dividers = [x for x in rules.xs_at(last, left, right) if left + h < x < right - h]
            if len(dividers) != 1:
                gaps = [(b.x0 - a.x1, (a.x1 + b.x0) / 2) for a, b in zip(line, line[1:]) if b.x0 - a.x1 > 0.6 * h]
                if not gaps:
                    return None
                dividers = [max(gaps)[1]]
            row = [_join([w for w in line if w.cx < dividers[0]]), _join([w for w in line if w.cx >= dividers[0]])]
        if not all(row) or not all(_tag_value(c) for c in row):
            return None
        cells.append(row)
    for line in below[n_rows:]:  # a wall finish too long for one line runs on under the tag's last row
        text = _join(line)
        if n_cols != 1 or not cells or line[0].cy - last > 2.8 * h or not _tag_value(text) \
                or not (text.startswith(("/", ",")) or cells[-1][0].endswith(("/", ","))):
            break
        last = line[0].cy
        cells[-1] = [f"{cells[-1][0]} {text}"]
    if len(cells) != n_rows or not any(_code(p) for row in cells for c in row for p in re.split(r"[/,&]", c)):
        return None
    name = _name_over(number, words, left, right)
    printed = "" if _DASHES.match(number.text) else number.text
    if not (name or printed):
        return None
    return name, printed, cells


def _name_over(number: _Word, words: list[_Word], left: float, right: float) -> str:
    """The room name printed above a tag's number, "" when there is none."""
    h = number.h
    name, last = [], number.cy
    # a name is often wider than its box: take each whole run of text that lies over it
    band = [w for w in words if 0.6 * h < number.cy - w.cy <= 12 * h]
    above = [w for box, run in (_segments(band, gap=0.9) if band else []) if box.x0 < right and box.x1 > left for w in run]
    for line in reversed(_lines(above)):
        text = _join(line)
        if last - line[0].cy > 2.2 * h or len(name) == 3 or not re.search(r"[A-Za-z]{2}", text) \
                or any(_code(w.text) for w in line):
            break
        name.insert(0, text)
        last = line[0].cy
    return " ".join(name)


def _role_of(value: str, legend: dict[str, str]) -> str:
    """What a code is for, going by what the legend calls it; "" when the legend does not say."""
    for part in re.split(r"[/,&]", value):
        text = legend.get(_code(part), "").upper()
        if "TRANSITION" in text:
            continue  # a strip between two floors is not a floor
        for role, pattern in (("base", r"\bBASE\b"), ("ceiling", r"\bCEILING\b"), ("floor", r"\bFLOOR|CARPET"),
                              ("wall", r"\bWALL|\bPAINT\b")):
            if re.search(pattern, text):
                return role
    return ""


def _guess_layout(tags: list, shape: tuple[int, int], legend: dict[str, str]) -> list[list[str]]:
    layout = []
    for r in range(shape[0]):
        layout.append([])
        for c in range(shape[1]):
            votes: dict[str, int] = {}
            for _, _, cells in tags:
                value = cells[r][c]
                prefix = re.match(r"[A-Z]*", value.upper()).group()
                role = _role_of(value, legend) or next((k for k, v in _PREFIX_ROLES.items() if prefix in v), "")
                if role:
                    votes[role] = votes.get(role, 0) + 1
            layout[r].append(max(votes, key=votes.get) if votes else "")
    return layout


# ------------------------------------------------------------------ tags whose floor code is a symbol of its own

_TAG_LABEL = re.compile(r"\b((?:FLOOR|WALL|BASE)(?:\s*(?:AND|&|/)\s*(?:FLOOR|WALL|BASE))*)\s+FINISH\s+TAG\b")


def _split_key(words: list[_Word]) -> dict[str, str] | None:
    """A symbol legend that draws the floor tag apart from the wall and base tag ("FLOOR FINISH TAG", "WALL AND BASE
    FINISH TAG"). Returns code prefix -> role, learnt from the sample codes drawn beside the labels; else None."""
    boxes = [box for box, _ in _segments(words)]
    labels = []
    for box in boxes:
        under = [b for b in boxes if b.text.upper() == "TAG" and abs(b.x0 - box.x0) < box.h
                 and 0 < b.cy - box.cy <= 1.8 * box.h]  # the label wraps
        match = _TAG_LABEL.search(" ".join([box.text] + [b.text for b in under[:1]]).upper())
        if match:
            labels.append((box, re.findall(r"FLOOR|WALL|BASE", match.group(1))))
    if not (any(r == ["FLOOR"] for _, r in labels) and any("BASE" in r and "FLOOR" not in r for _, r in labels)):
        return None
    prefixes: dict[str, str] = {}
    for box, roles in labels:
        samples = sorted((w for w in words if _code(w.text) and 0 < box.x0 - w.x1 <= 30 * box.h
                          and -1.5 * box.h <= w.cy - box.cy <= 2.5 * box.h), key=lambda w: w.cy)
        if len(samples) == len(roles):
            prefixes.update({_prefix(w.text): role.lower() for w, role in zip(samples, roles)})
    return prefixes


def _prefix(code: str) -> str:
    return re.match(r"[A-Z]*", code.upper()).group()


def _gap(a: tuple, w: _Word) -> float:
    """How far a word is from a box."""
    return max(a[0] - w.x1, w.x0 - a[2], 0) + max(a[1] - w.y1, w.y0 - a[3], 0)


def _split_tags(words: list[_Word], numbers: list[_Word], prefixes: dict[str, str],
                legend: dict[str, str]) -> list[ScheduleRow]:
    """Tags stacked as name, number, wall and base codes, with the floor code in its own symbol under or beside."""
    def role(w):
        return _role_of(w.text, legend) or prefixes.get(_prefix(w.text), "")

    codes = [w for w in words if _code(w.text)]
    finishes = [w for w in codes if role(w) in ("wall", "base")]
    lettering = [w for w in words if w not in finishes]  # a code set beside a name is not part of it
    stacks, used = [], set()

    def under(cx, top, first, h):
        """The wall and base codes printed one under another below height `top`, centred on `cx`."""
        stack, last, reach = [], top, first
        for w in sorted((w for w in finishes if w not in used and abs(w.cx - cx) <= 1.5 * h and w.cy > top),
                        key=lambda w: w.cy):
            if w.cy - last > reach * h:
                break
            stack.append(w)
            last, reach = w.cy, 2.2
        return stack

    def add(number, stack, box):
        h = number.h
        name = _name_over(number, lettering, number.cx - 4 * h, number.cx + 4 * h)
        printed = "" if _DASHES.match(number.text) else number.text
        if name or printed:
            used.update(stack)
            box = (min(box[0], *(w.x0 for w in stack)), min(box[1], *(w.y0 for w in stack)),
                   max(box[2], *(w.x1 for w in stack)), max(box[3], *(w.y1 for w in stack)))
            stacks.append((name, printed, stack, box, h))

    left_over = []
    for number in numbers:
        stack = under(number.cx, number.cy + 0.6 * number.h, 2.6, number.h)
        if stack:
            add(number, stack, (number.x0, number.y0, number.x1, number.y1))
        else:
            left_over.append(number)
    for number in left_over:  # in a narrow room the codes are set beside the name and number, not under them
        h = number.h
        beside = sorted((w for w in finishes if w not in used and 0 < w.cx - number.cx <= 7 * h
                         and abs(w.cy - number.cy) <= 1.5 * h), key=lambda w: (w.cx, w.cy))
        if beside and _name_over(number, lettering, number.cx - 4 * h, number.cx + 4 * h):
            add(number, under(beside[0].cx, number.cy - 1.6 * h, 2.2, h), (number.x0, number.y0, number.x1, number.y1))

    # a floor symbol: a code that is no wall or base finish, close to the stack; each belongs to one room
    free = [w for w in codes if w not in used and role(w) not in ("wall", "base", "ceiling")]
    pairs = sorted((_gap(box, w), i, j) for i, (_, _, _, box, h) in enumerate(stacks)
                   for j, w in enumerate(free) if _gap(box, w) <= 4 * h)
    # the floor codes of a drawing share their letters; another code standing nearby does not
    nearest = {}
    for _, i, j in pairs:
        nearest.setdefault(i, _prefix(free[j].text))
    common = max(nearest.values(), key=list(nearest.values()).count, default="")
    floors, taken = {}, set()
    for _, i, j in pairs:
        w = free[j]
        if i not in floors and j not in taken and (role(w) == "floor" or _prefix(w.text) == common):
            floors[i] = _code(w.text)
            taken.add(j)

    rows = []
    for i, (name, printed, stack, _, _) in enumerate(stacks):
        by_role = {part: " / ".join(dict.fromkeys(_code(w.text) for w in stack if role(w) == part))
                   for part in ("base", "wall")}
        rows.append(ScheduleRow(printed, name, floors.get(i, ""), by_role["base"], by_role["wall"], "", "pdf_text",
                                0.9 if i in floors else 0.7))
    return rows


def read_room_tags(page, legend: dict[str, str] | None = None) -> ScheduleResult:
    """The boxed finish tags on a finish plan (name, number, finish codes), one row per tag.

    What each position means comes from the tag key drawn on the page. With no key it is guessed from the finish legend
    (`legend`, usually read from another sheet, plus any on this page) and the code prefixes, at low confidence."""
    words = _words(page)
    if not words:
        return ScheduleResult(rows=[], legend=dict(legend or {}))
    rules = _Rules(page)
    legend = {**_read_legend(words, rules, []), **(legend or {})}
    result = ScheduleResult(rows=[], legend=legend)
    key = _tag_key(words)
    shapes = [(len(key), len(key[0]))] if key else [(2, 2), (3, 1)]
    numbers = [w for w in words if w.text == "-" or _ROOM_NO.match(w.text) and not re.match(r"[A-Z]+-", w.text)]
    split = None if key else _split_key(words)
    if split is not None:
        result.rows = _split_tags(words, numbers, split, legend)
        if result.rows:
            return result
    found, shape = [], shapes[0]
    for candidate in shapes:
        tags = [t for t in (_tag_at(n, words, rules, candidate) for n in numbers) if t]
        if len(tags) > len(found):
            found, shape = tags, candidate
    if not key:  # a lone stack of codes with no key is as likely a schedule label as a room tag
        found = [t for t in found if t[0]]
        found = found if len(found) > 1 else []
    if not found:
        return result
    layout = key or _guess_layout(found, shape, legend)
    if not key:
        result.warnings.append("This page draws no key to its room tags: what each code is for is a guess; check it.")
    odd = set()
    for name, number, cells in found:
        # A dash drawn in the base position means "no base" (kept as "-"); an empty one says nothing.
        values = {role: ("-" if v and role == "base" else "") if _DASHES.match(v) else _code(v) or v  # CS-01 B -> CS-01B
                  for roles, row in zip(layout, cells) for role, v in zip(roles, row) if role}
        confidence = 0.9 if key else 0.4
        for role, value in values.items():
            said = _role_of(value, legend)
            if said and said != role:
                odd.add(f"{value} sits in the {role} position but the legend calls it a {said} finish.")
                confidence = min(confidence, 0.6 if key else 0.3)
        notes = f"ceiling: {values['ceiling']}" if values.get("ceiling") else ""
        result.rows.append(ScheduleRow(number, name, values.get("floor", ""), values.get("base", ""),
                                       values.get("wall", ""), notes, "pdf_text", confidence))
    result.warnings += sorted(odd)
    return result
