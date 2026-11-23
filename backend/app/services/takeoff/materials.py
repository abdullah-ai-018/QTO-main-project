"""Drywall material estimates. All rules are rough industry defaults and are editable per project."""

import math
import re

from app.models import DEFAULT_PROJECT_SETTINGS, Classification, TakeoffItem

UNITS = {"linear": "LF", "area": "SF", "count": "EA"}


def _setting(settings: dict, key: str) -> float:
    try:
        return float(settings.get(key, DEFAULT_PROJECT_SETTINGS[key]))
    except (TypeError, ValueError):
        return DEFAULT_PROJECT_SETTINGS[key]


def door_position(at, walls: list[list[list[float]]], width_px: float, tol_px: float) -> str:
    """Where a counted door sits on its wall type: 'through' (a drawn wall runs across the opening),
    'gap' (walls stop at the opening, as detected walls do) or 'unknown' (no wall of that type near)."""
    near_end = False
    for pts in walls:
        for a, b in zip(pts, pts[1:]):
            L = math.dist(a, b)
            if L == 0:
                continue
            ux, uy = (b[0] - a[0]) / L, (b[1] - a[1]) / L
            t = (at[0] - a[0]) * ux + (at[1] - a[1]) * uy
            d = abs((at[0] - a[0]) * -uy + (at[1] - a[1]) * ux)
            if d <= tol_px and width_px / 4 < t < L - width_px / 4:
                return "through"
            near_end |= min(math.dist(at, a), math.dist(at, b)) <= width_px / 2 + tol_px
    return "gap" if near_end else "unknown"


_BOARD = re.compile(r"(\d{1,2}/\d{1,2})\s*[\"”]?\s*(?:(TYPE\s*['\"‘’“”]?X['\"‘’“”]?)\s*)?(GWB|GYPSUM(?:\s+BOARD)?|CEMENT\s+BOARD)", re.I)


def legend_material(text: str | None) -> str | None:
    """The first board the legend prints for a wall type (for example 5/8" Type X GWB), so a side with no chosen
    material still says what the legend expects there."""
    found = _BOARD.search(text or "")
    if not found:
        return None
    thickness, rated, kind = found.group(1), found.group(2), found.group(3).upper()
    kind = "cement board" if kind.startswith("CEMENT") else "GWB"
    return f"{thickness}\" {'Type X ' if rated else ''}{kind}"


_LAYER_BEFORE = re.compile(r"(one|two|three|[123])\)?\s+layers?\s+(?:of\s*)?$", re.I)
_LAYER_N = {"one": 1, "two": 2, "three": 3, "1": 1, "2": 2, "3": 3}
_EACH_SIDE = re.compile(r"each\s+side|both\s+sides|either\s+side|two\s+sides", re.I)
_A_SIDE = re.compile(r"side", re.I)


def legend_sides(text: str | None, count: int) -> list[dict | None]:
    """What the legend prints for each side of a wall type: {"material", "layers"}, or None where it says nothing.

    "ON EACH SIDE" gives every side the board; a single "ON ... SIDE" gives the board to one side and leaves the other
    bare. A legend that names no side gives nothing: the caller then asks the estimator."""
    found = _BOARD.search(text or "")
    material = legend_material(text)
    if not found or not material or count < 1:
        return [None] * count
    before = _LAYER_BEFORE.search(text[max(0, found.start() - 30):found.start()])
    layers = _LAYER_N[before.group(1).lower()] if before else 1
    tail = text[found.end():found.end() + 90]
    if _EACH_SIDE.search(tail) or count == 1:
        return [{"material": material, "layers": layers} for _ in range(count)]
    if _A_SIDE.search(tail.split(".")[0]):
        return [{"material": material, "layers": layers}] + [{"material": None, "layers": 0}] * (count - 1)
    return [None] * count


def build_of(item, c) -> dict:
    """What goes on each side of a wall run: its own choice, else its wall type's, else the type's layers and sides.

    "explicit" is true when the estimator chose it (layers of zero then mean no board at all on that side).
    """
    for source in ((getattr(item, "evidence", None) or {}).get("build"), getattr(c, "build", None)):
        if isinstance(source, dict) and source.get("sides"):
            framing = source.get("framing") if isinstance(source.get("framing"), dict) else {}
            return {
                "sides": [{"name": str(side.get("name") or f"Side {chr(65 + n)}"), "material": side.get("material") or None,
                           "layers": max(0, int(side.get("layers") or 0))} for n, side in enumerate(source["sides"][:2])],
                "include_framing": bool(framing.get("include", c.include_framing)),
                "stud_spacing_in": float(framing.get("spacing_in") or c.stud_spacing_in), "explicit": True,
            }
    printed = legend_material(getattr(c, "notes", None))
    read = legend_sides(getattr(c, "notes", None), c.sides)
    return {"sides": [{"name": f"Side {chr(65 + n)}", "material": read[n]["material"] if read[n] else printed,
                       "layers": read[n]["layers"] if read[n] else c.layers} for n in range(c.sides)],
            "include_framing": c.include_framing, "stud_spacing_in": c.stud_spacing_in, "explicit": False}


def side_status(item, c) -> dict:
    """Whether the sides of a wall carry different boards (so it should be double traced) and whether a side that takes
    board still has no material (so the estimator is asked)."""
    sides = build_of(item, c)["sides"]
    covered = [s for s in sides if s["layers"] > 0]
    return {"differs": len(sides) == 2 and (sides[0]["material"], sides[0]["layers"]) != (sides[1]["material"], sides[1]["layers"]),
            "missing": any(not s["material"] for s in covered)}


def second_face(item, ids: set) -> bool:
    """True for the second trace of a double-traced wall: it carries one face's board, while its first trace carries
    the wall's length, area and framing (counting them twice would double the wall)."""
    ev = getattr(item, "evidence", None) or {}
    return ev.get("face") == "B" and ev.get("twin_of") in ids


def summarize(classifications: list[Classification], items: list[TakeoffItem], settings: dict,
              ppf_by_sheet: dict[str, float | None] | None = None,
              height_by_sheet: dict[str, float | None] | None = None) -> dict:
    """ppf_by_sheet (sheet id -> pixels per foot) lets counted doors be checked against the walls
    drawn around them; without it every opening is deducted.

    height_by_sheet (sheet id -> wall height in feet) is the height entered for each floor. A wall traced on a floor
    with a saved height uses that height; any other wall falls back to its condition's own height."""
    screws_per_sqft = _setting(settings, "screws_per_sqft")
    tape_per_1000 = _setting(settings, "tape_ft_per_1000_sqft")
    mud_per_1000 = _setting(settings, "mud_buckets_per_1000_sqft")

    by_class: dict[str, list[TakeoffItem]] = {}
    for it in items:
        by_class.setdefault(it.classification_id, []).append(it)

    # Openings (count conditions with a size) take board off the wall type they sit in.
    # Quantity used: what was counted on the plans, or the door schedule quantity if nothing was counted.
    # A wall that already stops at a door (detected walls do) has no board in the opening to take off,
    # but misses the strip above the door: add that instead of deducting twice.
    cmap = {c.id: c for c in classifications}
    deductions: dict[str, float] = {}
    headers: dict[str, float] = {}
    in_gaps: dict[str, int] = {}
    opening_qty: dict[str, int] = {}
    for c in classifications:
        if c.kind != "count" or not (c.opening_width_ft and c.opening_height_ft):
            continue
        counted = int(sum(i.quantity or 0 for i in by_class.get(c.id, [])))
        qty = counted or (c.schedule_qty or 0)
        opening_qty[c.id] = qty
        wall = cmap.get(c.deduct_from_id or "")
        if not (wall and wall.kind == "linear" and qty):
            continue
        gaps = 0
        if counted and ppf_by_sheet:
            for door in by_class.get(c.id, []):
                ppf = ppf_by_sheet.get(door.sheet_id)
                if not ppf:
                    continue
                walls = [w.points for w in by_class.get(wall.id, []) if w.sheet_id == door.sheet_id]
                gaps += sum(door_position(at, walls, c.opening_width_ft * ppf, ppf) == "gap" for at in door.points)
        gaps = min(gaps, qty)
        faces = wall.sides * wall.layers
        deductions[wall.id] = deductions.get(wall.id, 0.0) + (qty - gaps) * c.opening_width_ft * c.opening_height_ft * faces
        headers[wall.id] = headers.get(wall.id, 0.0) + (
            gaps * c.opening_width_ft * max(0.0, wall.height_ft - c.opening_height_ft) * faces)
        in_gaps[wall.id] = in_gaps.get(wall.id, 0) + gaps

    rows = []
    totals = {"board_sqft": 0.0, "board_sheets": 0, "studs": 0, "track_lf": 0.0,
              "screws": 0, "tape_lf": 0.0, "mud_buckets": 0.0}

    for c in classifications:
        all_its = by_class.get(c.id, [])
        ids = {getattr(i, "id", None) for i in all_its}
        its = [i for i in all_its if not second_face(i, ids)]
        qty = sum(i.quantity or 0.0 for i in its)
        missing_scale = any(i.quantity is None for i in its)
        row = {
            "classification_id": c.id,
            "name": c.name,
            "kind": c.kind,
            "color": c.color,
            "unit": UNITS[c.kind],
            "quantity": round(qty, 2),
            "item_count": len(its),
            "missing_scale": missing_scale,
            "wall_sqft": 0.0,
            "board_sqft": 0.0,
            "board_sheets": 0,
            "board_size": f"{c.board_width_ft:g}x{c.board_length_ft:g}",
            "studs": 0,
            "track_lf": 0.0,
            "screws": 0,
            "tape_lf": 0.0,
            "mud_buckets": 0.0,
            "openings_deducted_sqft": 0.0,
            "headers_added_sqft": 0.0,  # board above doors where the wall stops at the door
            "openings_in_wall_gaps": 0,  # doors not deducted: their wall already stops there
            "opening_qty": opening_qty.get(c.id),
            "height_ft": None,          # the one height used, when every run of this wall type uses the same
            "heights_ft": [],           # every height used
            "height_from_floor": True,  # false when some run fell back to the condition's own height
            "board_applies": getattr(c, "is_drywall", None) is not False,  # concrete and masonry walls are measured but take no board
            "sides_detail": [],         # per side: the material, its layers and the square feet of it
        }

        board = 0.0
        if c.kind == "linear":
            floor_height = height_by_sheet or {}
            heights = [(i, floor_height.get(i.sheet_id) or c.height_ft) for i in all_its if i.quantity]
            wall_area = sum(i.quantity * height for i, height in heights if not second_face(i, ids))
            used = sorted({round(height, 2) for _, height in heights})
            row["heights_ft"] = used
            row["height_ft"] = used[0] if len(used) == 1 else None
            row["height_from_floor"] = all(floor_height.get(i.sheet_id) for i, _ in heights)
            # Each run counts its own build when it has one, else its wall type's: per side, the layers of board.
            gross, studs, track, detail, applies_any = 0.0, 0, 0.0, {}, False
            for i, height in heights:
                build = build_of(i, c)
                faces = sum(side["layers"] for side in build["sides"])
                applies = faces > 0 if build["explicit"] else row["board_applies"]
                if not applies:
                    continue
                applies_any, area = True, i.quantity * height
                gross += area * (faces if build["explicit"] else c.sides * c.layers)
                for side in build["sides"]:
                    if side["layers"]:
                        key = (side["name"], side["material"], side["layers"])
                        detail[key] = detail.get(key, 0.0) + area * side["layers"]
                if build["include_framing"] and not second_face(i, ids):
                    studs += math.ceil(i.quantity * 12 / build["stud_spacing_in"]) + 1  # one a spacing, plus the closing stud
                    track += i.quantity * 2  # top + bottom track
            if heights:
                row["board_applies"] = applies_any
            row["sides_detail"] = [{"side": side, "material": material, "layers": layers, "sqft": round(sqft, 2)}
                                   for (side, material, layers), sqft in sorted(detail.items(), key=lambda kv: str(kv[0][0]))]
            board = max(0.0, gross + headers.get(c.id, 0.0) - deductions.get(c.id, 0.0))
            row["openings_deducted_sqft"] = round(min(deductions.get(c.id, 0.0), gross + headers.get(c.id, 0.0)), 2)
            row["headers_added_sqft"] = round(headers.get(c.id, 0.0), 2)
            row["openings_in_wall_gaps"] = in_gaps.get(c.id, 0)
            row["wall_sqft"] = round(wall_area, 2)
            row["studs"] = studs
            row["track_lf"] = round(track, 2)
        elif c.kind == "area":
            board = qty * c.layers

        if board > 0:
            sheet_area = c.board_width_ft * c.board_length_ft
            row["board_sqft"] = round(board, 2)
            row["board_sheets"] = math.ceil(board * (1 + c.waste_pct / 100) / sheet_area)
            row["screws"] = math.ceil(board * screws_per_sqft)
            row["tape_lf"] = round(board / 1000 * tape_per_1000, 1)
            row["mud_buckets"] = round(board / 1000 * mud_per_1000, 1)

        if c.kind == "count" and opening_qty.get(c.id) is not None and not its:
            row["quantity"] = opening_qty[c.id]  # nothing counted yet: show the schedule quantity
        for k in totals:
            totals[k] += row[k]
        rows.append(row)

    totals = {k: round(v, 2) if isinstance(v, float) else v for k, v in totals.items()}
    return {"rows": rows, "totals": totals, "settings": {**DEFAULT_PROJECT_SETTINGS, **settings}}
