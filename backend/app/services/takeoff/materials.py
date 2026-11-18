"""Drywall material estimates. All rules are rough industry defaults and are editable per project."""

import math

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


def summarize(classifications: list[Classification], items: list[TakeoffItem], settings: dict,
              ppf_by_sheet: dict[str, float | None] | None = None) -> dict:
    """ppf_by_sheet (sheet id -> pixels per foot) lets counted doors be checked against the walls
    drawn around them; without it every opening is deducted."""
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
        its = by_class.get(c.id, [])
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
        }

        board = 0.0
        if c.kind == "linear":
            wall_area = qty * c.height_ft
            gross = wall_area * c.sides * c.layers
            board = max(0.0, gross + headers.get(c.id, 0.0) - deductions.get(c.id, 0.0))
            row["openings_deducted_sqft"] = round(min(deductions.get(c.id, 0.0), gross + headers.get(c.id, 0.0)), 2)
            row["headers_added_sqft"] = round(headers.get(c.id, 0.0), 2)
            row["openings_in_wall_gaps"] = in_gaps.get(c.id, 0)
            row["wall_sqft"] = round(wall_area, 2)
            if c.include_framing:
                # One stud every `spacing` inches per run, plus the closing stud.
                row["studs"] = sum(
                    math.ceil((i.quantity or 0) * 12 / c.stud_spacing_in) + 1 for i in its if i.quantity
                )
                row["track_lf"] = round(qty * 2, 2)  # top + bottom track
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
