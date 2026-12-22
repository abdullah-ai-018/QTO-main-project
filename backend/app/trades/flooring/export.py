"""The flooring downloads: this trade on its own, and the rows the "all trades" file asks for.

What it reports is what the estimator measured on the plans, in the unit each condition is billed in. Nothing is
invented here: a quantity is the backend's own figure for the shapes that were drawn, and the assumptions the estimator
has not confirmed are listed on their own sheet rather than folded quietly into a number."""

import csv
import io
import re

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core import trade_scope
from app.core.safe_cell import safe_cell
from app.models import Classification, Sheet, TakeoffItem
from app.trades.flooring import rules
from app.trades.flooring.estimating import ATTIC_STOCK_PCT

TRADE = "flooring"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEAD = ["Condition", "Type", "Kind", "Quantity", "Unit", "Pieces", "Note", "Waste %", "Total with waste", "Attic stock"]
NO_SCALE = "{n} of them could not be measured: that sheet has no scale set"


def _unit(condition: Classification) -> str:
    """The unit a condition is billed in: the one its type carries, or the shape's own unit for a hand-made condition."""
    for kind in rules.CONDITION_TYPES:
        if kind["key"] == condition.tag:
            return kind["unit"]
    return {"area": "SF", "linear": "LF", "count": "EA"}[condition.kind]


def _label(condition: Classification) -> str:
    for kind in rules.CONDITION_TYPES:
        if kind["key"] == condition.tag:
            return kind["label"]
    return "Condition"


def _net(condition: Classification, item: TakeoffItem) -> float:
    """A wall base or wall tile made from a room outline runs across its doorways; their width comes off."""
    if condition.tag not in ("wall_base", "wall_tile"):
        return item.quantity
    note = item.evidence or {}
    doors, outline_ft = float(note.get("door_width_ft") or 0), float(note.get("outline_ft") or 0)
    # A redrawn or moved line is the estimator's own: nothing comes off it. A new scale rescales the doors with it.
    if not doors or not outline_ft or item.points != note.get("outline"):
        return item.quantity
    return max(0.0, item.quantity * (1 - doors / outline_ft))


def _attic(condition: Classification, total: float | None) -> float | None:
    """Spare material left with the owner, figured on the net quantity and kept apart from waste."""
    if condition.kind == "count" or total is None:
        return 0
    return round(total * ATTIC_STOCK_PCT.get(condition.tag or "", 0) / 100, 2)


def _measured(db: Session, project, sheet_id: str | None = None) -> list[tuple[Classification, float | None, int, int]]:
    """Each flooring condition: its total, how many pieces that is, and how many of those have no quantity at all.

    A counted condition (thresholds) is the number of pieces; everything else is the sum of the saved quantities, which
    the items router recomputes on every edit, so this can never drift from what the screen shows. A piece drawn on a
    sheet with no scale has no quantity, and it is reported as unmeasured rather than added in as a nought: a total
    that silently leaves work out is worse than no total."""
    conditions = (trade_scope.conditions_of(db.query(Classification)
                  .filter(Classification.project_id == project.id), TRADE)
                  .order_by(Classification.sort_order, Classification.created_at).all())
    items = (db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == project.id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None))
             .all())
    if sheet_id:
        items = [i for i in items if i.sheet_id == sheet_id]
    out = []
    for condition in conditions:
        mine = [i for i in items if i.classification_id == condition.id]
        counted = condition.kind == "count"
        unmeasured = 0 if counted else sum(1 for i in mine if i.quantity is None)
        total = len(mine) if counted else sum(_net(condition, i) for i in mine if i.quantity is not None)
        if condition.tag == "wall_tile" and condition.kind == "linear":
            total *= condition.height_ft  # traced length x tile height = the square feet of tile
        # Nothing measurable at all is left blank: a nought would read as "there is none here".
        nothing = unmeasured and unmeasured == len(mine)
        out.append((condition, None if nothing else round(total, 2), len(mine), unmeasured))
    return out


def _note(condition: Classification, unmeasured: int) -> str:
    """What the estimator still has to know about this line before it goes in a bid."""
    notes = []
    if unmeasured:
        notes.append(NO_SCALE.format(n=unmeasured))
    if condition.tag == "exterior_threshold":
        notes.append("Confirm scope: usually door hardware, not flooring")
    elif condition.tag == "wall_base":
        notes.append("Confirm the base material")
    elif condition.tag == "wall_tile":
        notes.append(f"Tile height {condition.height_ft:.2f} ft: confirm against the drawings")
    return "; ".join(notes)


def by_sheet(db: Session, project) -> list[dict]:
    """The flooring quantities split by floor plan, in plan order, for the screen's tree and quantity list. Counted the
    same way as the download, so the two can never disagree."""
    sheets = (db.query(Sheet).filter(Sheet.project_id == project.id, Sheet.archived_at.is_(None))
              .order_by(Sheet.sort_order).all())
    out = []
    for sheet in sheets:
        rows = []
        for c, total, pieces, unmeasured in _measured(db, project, sheet.id):
            if not pieces:
                continue
            rows.append({"classification_id": c.id, "name": c.name, "tag": c.tag or "", "kind": c.kind,
                         "color": c.color, "unit": _unit(c), "quantity": total or 0, "item_count": pieces,
                         "missing_scale": bool(unmeasured)})
        if rows:
            out.append({"sheet_id": sheet.id, "number": sheet.number, "title": sheet.title, "rows": rows})
    return out


def _waste(condition: Classification, total: float | None) -> list:
    """[waste %, quantity to order]. A count is ordered as counted."""
    if condition.kind == "count":
        return [0, total]
    waste = condition.waste_pct or 0
    return [waste, None if total is None else round(total * (1 + waste / 100), 2)]


def summary_rows(db: Session, project) -> list[dict]:
    """One line per flooring condition that has something drawn, for the combined "all trades" download."""
    rows = []
    for c, total, pieces, unmeasured in _measured(db, project):
        if not pieces:
            continue
        details = {"type": _label(c)}
        if unmeasured:
            details["unmeasured_pieces"] = unmeasured
        rows.append({"trade": TRADE, "condition": c.name, "kind": c.kind, "quantity": total, "unit": _unit(c),
                     "items": pieces, "note": _note(c, unmeasured), "details": details})
    return rows


def assumptions(db: Session, project) -> list[list[str]]:
    """The standing rules that would fill a gap on this project, so the estimator sees them beside the numbers.

    These are the rules themselves, not a reading of the drawings: flooring does not yet match rooms to the finish
    schedule, so the tool cannot say which room each one landed on. It says that, instead of implying more."""
    heights = ", ".join(label for _, label in rules.WALL_TILE_HEIGHTS_FT)
    return [
        ["Restroom floor", rules.WET_ROOM_FLOOR, "used when the finish schedule does not give the floor"],
        ["Restroom wall base", "none", "tile runs up the wall instead"],
        ["Restroom wall tile height", heights, "the estimator picks one when the drawings give no height"],
        ["Wall base", rules.WALL_BASE_DEFAULT_MATERIAL, "used when the schedule asks for a base but names no material"],
        ["Room with no finish scheduled", rules.UNSCHEDULED_FLOOR, "not applied to a room the schedule does cover"],
        ["Exterior threshold", rules.EXTERIOR_THRESHOLD_SCOPE, "counted, and left out of the bid until confirmed"],
    ]


def _workbook(db: Session, project) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    measured = _measured(db, project)
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Flooring"
    sheet.append(HEAD)
    for condition, total, pieces, unmeasured in measured:
        sheet.append([safe_cell(condition.name), _label(condition), condition.kind, total, _unit(condition), pieces,
                      _note(condition, unmeasured), *_waste(condition, total), _attic(condition, total)])
    if not measured:
        sheet.append(["Nothing measured for flooring yet."])

    notes = wb.create_sheet("Assumptions")
    notes.append(["Where it applies", "What is assumed", "Why"])
    for row in assumptions(db, project):
        notes.append(row)
    notes.append([])
    notes.append(["Confirm each of these with the estimator before the bid goes out."])

    for tab in (sheet, notes):
        for cell in tab[1]:
            cell.font = Font(bold=True)
        for column, width in zip(tab.columns, (34, 20, 10, 12, 8, 8, 52, 10, 18, 12), strict=False):
            tab.column_dimensions[column[0].column_letter].width = width
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export(db: Session, project, user, fmt: str) -> tuple[bytes, str, str]:
    """(bytes, media type, file name) of the flooring download."""
    # Only letters, digits, - and _ : the name goes into a response header, which cannot carry a dash or a quote mark.
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", project.name).strip("_") or "project"
    base = f"{slug}_flooring_takeoff"
    if fmt == "xlsx":
        return _workbook(db, project), XLSX, f"{base}.xlsx"
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(HEAD)
        for condition, total, pieces, unmeasured in _measured(db, project):
            writer.writerow([safe_cell(condition.name), _label(condition), condition.kind, total, _unit(condition),
                             pieces, _note(condition, unmeasured), *_waste(condition, total), _attic(condition, total)])
        return ("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", f"{base}.csv"
    raise HTTPException(409, "The flooring marked-up PDF is not built yet. The Excel and CSV downloads are ready.")
