"""The takeoff as the estimator hands it in: the Excel workbook, and the rows the marked-up PDF prints.

Every quantity comes from materials.summarize (the same numbers the screen shows). `takeoff_report` only asks it again
for one wall at a time and for one floor at a time, so the wall list and the floor totals cannot disagree with the
project totals.
"""

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services.takeoff.materials import build_of, item_height_is_set, item_parts, second_face, summarize

HEADER_FILL = PatternFill("solid", fgColor="1F2937")
HEADER_FONT = Font(bold=True, color="FFFFFF")

TOTAL_KEYS = ("board_sqft", "board_sheets", "studs", "track_lf", "screws", "tape_lf", "mud_buckets")
MIXED_FACES = ("The second face has another wall type than the first face, so the totals count it as a second wall. "
               "Give both faces the same type.")
ROUNDING_NOTE = ("Board sheets and screws are rounded up for each wall type on each floor, so the floors can add up to "
                 "slightly more than the project total.")
SCOPE_NOTE = "Doors and windows are not deducted from the board."


def item_quantity(item, ids: set):
    """The Quantity cell of one traced item. A double-traced wall is listed twice (one row per face) but its length
    belongs to the first face only, so the column adds up to the real length."""
    if second_face(item, ids):
        return "Counted with the first face"
    return round(item.quantity, 2) if item.quantity is not None else "No scale"


# ---------------------------------------------------------------- the report both exports print


def feet_inches(feet: float) -> str:
    whole, inches = divmod(round(feet * 12), 12)
    return f"{whole}'-{inches}\""


def _height_text(wall, floor_heights: dict, condition) -> str:
    """The wall's height, or each part of a split wall with its share of the length."""
    parts = item_parts(wall, floor_heights, condition)

    def one(part) -> str:
        if not part["height_ft"]:
            return "not set"
        label = f" ({part['height_label']})" if part["height_label"] else ""
        return feet_inches(part["height_ft"]) + label

    if len(parts) > 1:
        return " + ".join(f"{part['share'] * 100:.0f}% at {one(part)}" for part in parts)
    text = one(parts[0])
    if parts[0]["height_ft"] and not item_height_is_set(wall, floor_heights):
        text += " (wall type default, no height chosen)"
    return text


def _face_text(side: dict | None, boarded: bool) -> str:
    if not boarded or not side or not side["layers"]:
        return "No board"
    material = side["material"] or "material not chosen"
    layers = f"{side['layers']} {'layer' if side['layers'] == 1 else 'layers'}"
    name = "" if side["name"] in ("Side A", "Side B") else f"{side['name']}: "
    return f"{name}{material}, {layers}"


def takeoff_report(classes: list, items: list, settings: dict, ppf: dict, floor_heights: dict, sheets: list) -> dict:
    """{"walls": one row per traced wall (a double-traced wall is one row with both faces), "floors": totals per sheet
    with takeoff, "totals": project totals, "boards": board square feet per material, "summary": materials.summarize}.

    `sheets` are the project's live sheets; the rows follow their order."""
    summary = summarize(classes, items, settings, ppf, floor_heights)
    by_class: dict[str, list] = {}
    for item in items:
        by_class.setdefault(item.classification_id, []).append(item)
    by_sheet = {sheet.id: sheet for sheet in sheets}
    order = {sheet.id: n for n, sheet in enumerate(sheets)}

    pairs = []  # (first trace, second face or None, condition, warning)
    first_class = {item.id: item.classification_id for item in items}
    for condition in classes:
        if condition.kind != "linear":
            continue
        mine = by_class.get(condition.id, [])
        ids = {item.id for item in mine}
        twins = {item.evidence["twin_of"]: item for item in mine if second_face(item, ids)}
        for item in mine:
            if second_face(item, ids):
                continue
            ev = item.evidence or {}
            mixed = ev.get("face") == "B" and first_class.get(ev.get("twin_of"), condition.id) != condition.id
            pairs.append((item, twins.get(item.id), condition, MIXED_FACES if mixed else ""))
    pairs.sort(key=lambda p: (order.get(p[0].sheet_id, len(order)), str(getattr(p[0], "created_at", "") or ""), p[0].id))

    walls = []
    for number, (wall, twin, condition, warning) in enumerate(pairs, 1):
        row = summarize([condition], [wall, *([twin] if twin else [])], settings, ppf, floor_heights)["rows"][0]
        build = build_of(wall, condition)
        sides = [*build["sides"], None, None][:2]
        if twin is not None:
            sides[1] = ([*build_of(twin, condition)["sides"], None, None])[1]
        boarded = row["board_applies"]
        sheet = by_sheet.get(wall.sheet_id)
        notes = [text for text in (
            "Double traced: counted once" if twin else "",
            "No scale on this sheet: length and materials are not counted" if wall.quantity is None else "",
            warning) if text]
        walls.append({
            "id": f"W{number}", "item_id": wall.id, "twin_id": twin.id if twin else None, "sheet_id": wall.sheet_id,
            "sheet": (sheet.number if sheet else "") or "", "title": (sheet.title if sheet else "") or "",
            "tag": condition.tag or "", "type": condition.name,
            "length_ft": None if wall.quantity is None else round(wall.quantity, 2),
            "height": _height_text(wall, floor_heights, condition),
            "wall_sqft": row["wall_sqft"],
            "side_a": _face_text(sides[0], boarded), "side_b": _face_text(sides[1], boarded),
            "board_sqft": row["board_sqft"], "studs": row["studs"], "track_lf": row["track_lf"],
            "note": ". ".join(notes),
        })

    floors = []
    for sheet in sheets:
        here = [item for item in items if item.sheet_id == sheet.id]
        if not here:
            continue
        part = summarize(classes, here, settings, ppf, floor_heights)
        rows = [row for row in part["rows"] if row["kind"] == "linear"]
        mine = [wall for wall in walls if wall["sheet_id"] == sheet.id]
        floors.append({"sheet_id": sheet.id, "sheet": sheet.number or "", "title": sheet.title or "",
                       "walls": len(mine), "length_ft": round(sum(row["quantity"] for row in rows), 2),
                       "wall_sqft": round(sum(row["wall_sqft"] for row in rows), 2),
                       **{key: part["totals"][key] for key in TOTAL_KEYS}})

    boards: dict[str, float] = {}
    for row in summary["rows"]:
        for side in row["sides_detail"]:
            name = side["material"] or "Material not chosen"
            boards[name] = boards.get(name, 0.0) + side["sqft"]
    linear = [row for row in summary["rows"] if row["kind"] == "linear"]
    totals = {"walls": len(walls), "length_ft": round(sum(row["quantity"] for row in linear), 2),
              "wall_sqft": round(sum(row["wall_sqft"] for row in linear), 2), **summary["totals"]}
    return {"walls": walls, "floors": floors, "totals": totals,
            "boards": [{"material": name, "sqft": round(sqft, 2)} for name, sqft in sorted(boards.items())],
            "summary": summary}


# ---------------------------------------------------------------- Excel


def _sheet(ws, headers: list[str], rows: list[list]):
    ws.append(headers)
    for cell in ws[1]:
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
    for r in rows:
        ws.append(r)
    for i, h in enumerate(headers, start=1):
        width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows if i - 1 < len(r)])
        ws.column_dimensions[get_column_letter(i)].width = min(max(10, width + 2), 45)
    ws.freeze_panes = "A2"


def _bold_last(ws) -> None:
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)


def _note(ws, text: str) -> None:
    ws.append([])
    ws.append([text])
    ws.cell(ws.max_row, 1).alignment = Alignment(wrap_text=False)


def build_workbook(project, report: dict, item_rows: list[list], tags: dict[str, str] | None = None) -> bytes:
    """`report` is takeoff_report(); `tags` maps a condition id to its wall tag."""
    wb = Workbook()
    summary, totals = report["summary"], report["totals"]

    ws = wb.active
    ws.title = "Summary"
    rows = [[
        r["name"], r["kind"], r["quantity"], r["unit"], r["wall_sqft"],
        r["board_sqft"], r["board_size"], r["board_sheets"], r["studs"], r["track_lf"], r["screws"],
        r["tape_lf"], r["mud_buckets"], "Missing scale" if r["missing_scale"] else "",
        (tags or {}).get(r["classification_id"], ""), " / ".join(feet_inches(h) for h in r["heights_ft"]),
    ] for r in summary["rows"]]
    t = summary["totals"]
    rows.append(["TOTAL", "", "", "", "", t["board_sqft"], "", t["board_sheets"], t["studs"],
                 t["track_lf"], t["screws"], t["tape_lf"], t["mud_buckets"], "", "", ""])
    _sheet(ws, ["Condition", "Type", "Quantity", "Unit", "Wall SF", "Board SF",
                "Board size", "Board sheets", "Studs", "Track LF", "Screws", "Tape LF", "Mud buckets",
                "Warning", "Tag", "Heights"], rows)
    _bold_last(ws)

    walls = wb.create_sheet("Walls")
    rows = [[w["id"], w["sheet"], w["title"], w["tag"], w["type"],
             w["length_ft"] if w["length_ft"] is not None else "No scale", w["height"], w["wall_sqft"],
             w["side_a"], w["side_b"], w["board_sqft"], w["studs"], w["track_lf"], w["note"]] for w in report["walls"]]
    rows.append(["TOTAL", "", "", "", f"{totals['walls']} walls", totals["length_ft"], "", totals["wall_sqft"], "", "",
                 round(sum(w["board_sqft"] for w in report["walls"]), 2), sum(w["studs"] for w in report["walls"]),
                 round(sum(w["track_lf"] for w in report["walls"]), 2), ""])
    _sheet(walls, ["Wall", "Sheet", "Sheet title", "Tag", "Condition", "Length LF", "Height", "Wall SF",
                   "Side A", "Side B", "Board SF", "Studs", "Track LF", "Note"], rows)
    _bold_last(walls)
    _note(walls, SCOPE_NOTE)

    floors = wb.create_sheet("By sheet")
    rows = [[f["sheet"], f["title"], f["walls"], f["length_ft"], f["wall_sqft"], *[f[key] for key in TOTAL_KEYS]]
            for f in report["floors"]]
    rows.append(["PROJECT TOTAL", "", totals["walls"], totals["length_ft"], totals["wall_sqft"],
                 *[totals[key] for key in TOTAL_KEYS]])
    _sheet(floors, ["Sheet", "Sheet title", "Walls", "Length LF", "Wall SF", "Board SF", "Board sheets", "Studs",
                    "Track LF", "Screws", "Tape LF", "Mud buckets"], rows)
    _bold_last(floors)
    _note(floors, ROUNDING_NOTE)

    boards = wb.create_sheet("Boards")
    rows = [[b["material"], b["sqft"]] for b in report["boards"]]
    rows.append(["TOTAL (walls)", round(sum(b["sqft"] for b in report["boards"]), 2)])
    _sheet(boards, ["Board", "Board SF"], rows)
    _bold_last(boards)

    _sheet(wb.create_sheet("Items"),
           ["Sheet", "Sheet title", "Condition", "Type", "Quantity", "Unit"], item_rows)

    info = wb.create_sheet("Project")
    _sheet(info, ["Field", "Value"], [
        ["Project", project.name], ["Client", project.client], ["Address", project.address],
        ["Bid due", str(project.bid_due_date or "")],
        *[[k, v] for k, v in summary["settings"].items()],
    ])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
