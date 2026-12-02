import io

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from app.services.takeoff.materials import second_face

HEADER_FILL = PatternFill("solid", fgColor="1F2937")
HEADER_FONT = Font(bold=True, color="FFFFFF")


def item_quantity(item, ids: set):
    """The Quantity cell of one traced item. A double-traced wall is listed twice (one row per face) but its length
    belongs to the first face only, so the column adds up to the real length."""
    if second_face(item, ids):
        return "Counted with the first face"
    return round(item.quantity, 2) if item.quantity is not None else "No scale"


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


def build_workbook(project, summary: dict, item_rows: list[list]) -> bytes:
    wb = Workbook()

    ws = wb.active
    ws.title = "Summary"
    rows = [[
        r["name"], r["kind"], r["quantity"], r["unit"], r["wall_sqft"],
        r["board_sqft"], r["board_size"], r["board_sheets"], r["studs"], r["track_lf"], r["screws"],
        r["tape_lf"], r["mud_buckets"], "Missing scale" if r["missing_scale"] else "",
    ] for r in summary["rows"]]
    t = summary["totals"]
    rows.append(["TOTAL", "", "", "", "", t["board_sqft"], "", t["board_sheets"], t["studs"],
                 t["track_lf"], t["screws"], t["tape_lf"], t["mud_buckets"], ""])
    _sheet(ws, ["Condition", "Type", "Quantity", "Unit", "Wall SF", "Board SF",
                "Board size", "Board sheets", "Studs", "Track LF", "Screws", "Tape LF", "Mud buckets",
                "Warning"], rows)
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)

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
