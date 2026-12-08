"""The takeoff as the estimator hands it in: the Excel workbook, and the rows the marked-up PDF prints.

The workbook is the template the estimator sends to QA: a cover with the sign-off block, the quantities with a QA status
and comment beside each line, and a QA checklist already filled in with what the system can check by itself.

Every quantity comes from materials.summarize (the same numbers the screen shows). `takeoff_report` only asks it again
for one wall at a time and for one floor at a time, so the wall list and the floor totals cannot disagree with the
project totals.
"""

import io
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.drawing.image import Image
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.services.takeoff.materials import build_of, item_height_is_set, item_parts, second_face, summarize

LOGO = Path(__file__).resolve().parents[2] / "assets" / "contractorslist-logo.png"

HEADER_ROW = 5   # rows 1-3 hold the logo and title, row 4 is a gap
HEADER_FILL = PatternFill("solid", fgColor="111113")
HEADER_FONT = Font(bold=True, color="FFFFFF")
YELLOW_FILL = PatternFill("solid", fgColor="FCE011")
TOTAL_FILL = PatternFill("solid", fgColor="FFF7B8")
QA_FILL = PatternFill("solid", fgColor="FFFDE8")   # the cells QA types into
THIN = Side(style="thin", color="D4D4D8")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
QA_STATUS = ("OK", "Check", "Revise")
QA_RESULT = ("Approved", "Approved with comments", "Revise and resubmit")
QA_HEADERS = ["QA status", "QA comment"]
MANUAL_CHECKS = (
    "Every floor plan of the set is taken off",
    "Wall tags match the legend / wall schedule",
    "Three wall lengths spot-checked against the printed dimensions",
    "Wall heights checked against sections and ceiling plans",
    "Doors, windows and openings reviewed",
    "Waste factor and board size agreed",
)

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


def _title(ws, title: str, subtitle: str) -> None:
    """The band every tab starts with: our logo, what the tab is, and which job it belongs to. Call it after the column
    widths are set: the title starts in the first column clear of the logo."""
    if LOGO.exists():
        logo = Image(str(LOGO))
        logo.width, logo.height = 168, round(168 * logo.height / logo.width)
        ws.add_image(logo, "A1")
    for row in (1, 2, 3):
        ws.row_dimensions[row].height = 18
    column, taken = 1, 0
    while taken < 185:  # pixels: the logo and a gap
        taken += (ws.column_dimensions[get_column_letter(column)].width or 9) * 7
        column += 1
    ws.cell(1, column, title).font = Font(bold=True, size=14)
    ws.cell(2, column, subtitle).font = Font(size=10, color="52525B")


def _page_setup(ws, landscape: bool = True) -> None:
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_LETTER
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.3
    ws.oddFooter.left.text = "Contractors List"
    ws.oddFooter.right.text = "Page &P of &N"
    ws.sheet_view.showGridLines = False


def _head(ws, row: int, headers: list[str]) -> None:
    for column, text in enumerate(headers, start=1):
        cell = ws.cell(row, column, text)
        cell.fill, cell.font, cell.border = HEADER_FILL, HEADER_FONT, BOX
        cell.alignment = Alignment(wrap_text=True, vertical="center")


def _body(ws, row: int, values: list, wrap: bool = True) -> None:
    for column, value in enumerate(values, start=1):
        cell = ws.cell(row, column, value)
        cell.border = BOX
        cell.alignment = Alignment(wrap_text=wrap, vertical="top")


def _dropdown(ws, cells: list[str], choices: tuple) -> None:
    if not cells:
        return
    rule = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', allow_blank=True)
    ws.add_data_validation(rule)
    for ref in cells:
        rule.add(ref)
        ws[ref].fill = QA_FILL


def _table(ws, title: str, subtitle: str, headers: list[str], rows: list[list], total: bool = False,
           qa: bool = False) -> None:
    """A titled, printable table with its header on HEADER_ROW. `total` marks the last row as the total; `qa` adds the
    QA status and comment columns beside every line."""
    if qa:
        headers = [*headers, *QA_HEADERS]
        rows = [[*row, "", ""] for row in rows]
    _head(ws, HEADER_ROW, headers)
    for number, values in enumerate(rows, start=HEADER_ROW + 1):
        _body(ws, number, values)
    if total and rows:
        for cell in ws[HEADER_ROW + len(rows)]:
            cell.font, cell.fill = Font(bold=True), TOTAL_FILL
    if qa:
        status = get_column_letter(len(headers) - 1)
        lines = len(rows) - (1 if total else 0)
        _dropdown(ws, [f"{status}{HEADER_ROW + n}" for n in range(1, lines + 1)], QA_STATUS)
    for column, header in enumerate(headers, start=1):
        longest = max([len(str(header))] + [len(str(row[column - 1])) for row in rows if column - 1 < len(row)])
        width = 34 if header == "QA comment" else min(max(10, longest + 2), 42)
        ws.column_dimensions[get_column_letter(column)].width = width
    _title(ws, title, subtitle)
    ws.freeze_panes = f"A{HEADER_ROW + 1}"
    ws.print_title_rows = f"{HEADER_ROW}:{HEADER_ROW}"
    _page_setup(ws)


def _note(ws, text: str) -> None:
    ws.append([])
    ws.append([text])
    ws.cell(ws.max_row, 1).alignment = Alignment(wrap_text=False)
    ws.cell(ws.max_row, 1).font = Font(italic=True, size=9, color="52525B")


def _band(ws, row: int, text: str, columns: int = 6) -> int:
    for column in range(1, columns + 1):
        ws.cell(row, column).fill = YELLOW_FILL
    ws.cell(row, 1, text).font = Font(bold=True)
    return row + 1


def _cover(ws, project, report: dict, plans: list[dict], prepared_by: str) -> None:
    """What QA reads first: the job, the totals, the plans taken off with their scales, and who signs."""
    for letter, width in zip("ABCDEF", (28, 44, 20, 18, 10, 10)):
        ws.column_dimensions[letter].width = width
    _title(ws, "Drywall takeoff - QA submission", project.name)

    row = _band(ws, 5, "Project")
    for label, value in (("Project", project.name), ("Client", project.client), ("Address", project.address),
                         ("Bid due", str(project.bid_due_date or "")), ("Date prepared", date.today().isoformat()),
                         ("Prepared by", prepared_by), ("Revision", "")):
        _body(ws, row, [label, value])
        ws.cell(row, 1).font = Font(bold=True)
        row += 1

    totals = report["totals"]
    row = _band(ws, row + 1, "Takeoff totals")
    for label, key in (("Walls", "walls"), ("Wall length (LF)", "length_ft"), ("Wall area (SF)", "wall_sqft"),
                       ("Board (SF)", "board_sqft"), ("Board sheets", "board_sheets"), ("Studs", "studs"),
                       ("Track (LF)", "track_lf"), ("Screws", "screws"), ("Tape (LF)", "tape_lf"),
                       ("Mud (buckets)", "mud_buckets")):
        _body(ws, row, [label, totals[key]])
        ws.cell(row, 2).alignment = Alignment(horizontal="left")
        row += 1

    row = _band(ws, row + 1, "Plans taken off")
    _head(ws, row, ["Sheet", "Title", "Scale", "Scale verified", "Walls", "Items"])
    for plan in plans:
        row += 1
        _body(ws, row, [plan["sheet"], plan["title"], plan["scale"], "Yes" if plan["verified"] else "NO",
                        plan["walls"], plan["items"]])

    row = _band(ws, row + 2, "Sign-off")
    _head(ws, row, ["Role", "Name", "Signature", "Date"])
    for role, name in (("Estimator", prepared_by), ("QA reviewer", "")):
        row += 1
        _body(ws, row, [role, name, "", ""])
        ws.row_dimensions[row].height = 24
    row += 2
    ws.cell(row, 1, "QA result").font = Font(bold=True)
    ws.cell(row, 2).border = BOX
    _dropdown(ws, [f"B{row}"], QA_RESULT)
    _page_setup(ws, landscape=False)


def _checks(report: dict, plans: list[dict], conditions: list[dict]) -> list[list]:
    """The QA checklist: what the system can answer itself, then what a person has to look at."""
    walls = report["walls"]

    def answer(bad: list[str]) -> str:
        if not walls:
            return "No walls traced"
        if not bad:
            return "Pass"
        listed = ", ".join(bad[:8]) + (f" and {len(bad) - 8} more" if len(bad) > 8 else "")
        return f"{len(bad)} to check: {listed}"

    unverified = [plan["sheet"] or plan["title"] for plan in plans if not plan["verified"]]
    automatic = [
        ("Scale verified on every plan taken off", answer(unverified)),
        ("Every wall has a length (scale set)", answer([w["id"] for w in walls if w["length_ft"] is None])),
        ("Every wall has a chosen height",
         answer([w["id"] for w in walls if "not set" in w["height"] or "no height chosen" in w["height"]])),
        ("Board material chosen on every boarded face",
         answer([w["id"] for w in walls if "material not chosen" in w["side_a"] + w["side_b"]])),
        ("Both faces of a double-traced wall have the same type",
         answer([w["id"] for w in walls if MIXED_FACES in w["note"]])),
        ("Every wall type used has a legend tag",
         answer([c["name"] for c in conditions if c["kind"] == "linear" and not c["tag"]])),
    ]
    return [[number, check, result] for number, (check, result) in
            enumerate([*automatic, *((check, "By QA") for check in MANUAL_CHECKS)], start=1)]


def build_workbook(project, report: dict, item_rows: list[list], tags: dict[str, str] | None = None,
                   notes: dict[str, str] | None = None, plans: list[dict] | None = None,
                   prepared_by: str = "") -> bytes:
    """`report` is takeoff_report(); `tags` and `notes` map a condition id to its wall tag and legend description;
    `plans` is one dict per sheet with takeoff: sheet, title, scale, verified, walls, items."""
    wb = Workbook()
    summary, totals = report["summary"], report["totals"]
    tags, notes, plans = tags or {}, notes or {}, plans or []
    job = "  |  ".join(part for part in (project.name, project.client, date.today().isoformat()) if part)

    cover = wb.active
    cover.title = "Cover"
    _cover(cover, project, report, plans, prepared_by)

    used = [r for r in summary["rows"] if r["item_count"] or r["opening_qty"]]
    rows = [[
        r["name"], r["kind"], r["quantity"], r["unit"], r["wall_sqft"],
        r["board_sqft"], r["board_size"], r["board_sheets"], r["studs"], r["track_lf"], r["screws"],
        r["tape_lf"], r["mud_buckets"], "Missing scale" if r["missing_scale"] else "",
        tags.get(r["classification_id"], ""), " / ".join(feet_inches(h) for h in r["heights_ft"]),
        notes.get(r["classification_id"], ""),
    ] for r in used]
    t = summary["totals"]
    rows.append(["TOTAL", "", "", "", "", t["board_sqft"], "", t["board_sheets"], t["studs"],
                 t["track_lf"], t["screws"], t["tape_lf"], t["mud_buckets"], "", "", "", ""])
    _table(wb.create_sheet("Summary"), "Quantities by wall type", job,
           ["Condition", "Type", "Quantity", "Unit", "Wall SF", "Board SF", "Board size", "Board sheets", "Studs",
            "Track LF", "Screws", "Tape LF", "Mud buckets", "Warning", "Tag", "Heights", "Legend description"],
           rows, total=True, qa=True)

    walls = wb.create_sheet("Walls")
    rows = [[w["id"], w["sheet"], w["title"], w["tag"], w["type"],
             w["length_ft"] if w["length_ft"] is not None else "No scale", w["height"], w["wall_sqft"],
             w["side_a"], w["side_b"], w["board_sqft"], w["studs"], w["track_lf"], w["note"]] for w in report["walls"]]
    rows.append(["TOTAL", "", "", "", f"{totals['walls']} walls", totals["length_ft"], "", totals["wall_sqft"], "", "",
                 round(sum(w["board_sqft"] for w in report["walls"]), 2), sum(w["studs"] for w in report["walls"]),
                 round(sum(w["track_lf"] for w in report["walls"]), 2), ""])
    _table(walls, "Wall schedule", job,
           ["Wall", "Sheet", "Sheet title", "Tag", "Condition", "Length LF", "Height", "Wall SF",
            "Side A", "Side B", "Board SF", "Studs", "Track LF", "Note"], rows, total=True, qa=True)
    _note(walls, SCOPE_NOTE)

    floors = wb.create_sheet("By sheet")
    rows = [[f["sheet"], f["title"], f["walls"], f["length_ft"], f["wall_sqft"], *[f[key] for key in TOTAL_KEYS]]
            for f in report["floors"]]
    rows.append(["PROJECT TOTAL", "", totals["walls"], totals["length_ft"], totals["wall_sqft"],
                 *[totals[key] for key in TOTAL_KEYS]])
    _table(floors, "Totals by floor plan", job,
           ["Sheet", "Sheet title", "Walls", "Length LF", "Wall SF", "Board SF", "Board sheets", "Studs",
            "Track LF", "Screws", "Tape LF", "Mud buckets"], rows, total=True, qa=True)
    _note(floors, ROUNDING_NOTE)

    rows = [[b["material"], b["sqft"]] for b in report["boards"]]
    rows.append(["TOTAL (walls)", round(sum(b["sqft"] for b in report["boards"]), 2)])
    _table(wb.create_sheet("Boards"), "Board by material", job, ["Board", "Board SF"], rows, total=True, qa=True)

    _table(wb.create_sheet("Items"), "Every traced item", job,
           ["Sheet", "Sheet title", "Condition", "Type", "Quantity", "Unit"], item_rows)

    conditions = [{"name": r["name"], "kind": r["kind"], "tag": tags.get(r["classification_id"], "")} for r in used]
    check = wb.create_sheet("QA check")
    _table(check, "QA checklist", job, ["#", "Check", "System result"], _checks(report, plans, conditions), qa=True)
    check.column_dimensions["B"].width = 58
    check.column_dimensions["C"].width = 40
    row = _band(check, check.max_row + 2, "Assumptions and exclusions", columns=5)
    for text in (SCOPE_NOTE, ROUNDING_NOTE, "", "", ""):
        check.merge_cells(start_row=row, start_column=2, end_row=row, end_column=5)
        _body(check, row, ["-", text])
        check.row_dimensions[row].height = 28
        row += 1

    _table(wb.create_sheet("Project"), "Project and takeoff settings", job, ["Field", "Value"], [
        ["Project", project.name], ["Client", project.client], ["Address", project.address],
        ["Bid due", str(project.bid_due_date or "")],
        *[[k, v] for k, v in summary["settings"].items()],
    ])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
