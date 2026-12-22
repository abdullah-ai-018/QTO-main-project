"""Downloads across trades: one trade on its own, or all the job's trades together.

    ?trade=drywall   the drywall download exactly as before (default)
    ?trade=flooring  that trade's own download (409 until the trade has built one)
    ?trade=all       every enabled trade in one file: Excel = a summary sheet + one sheet per trade,
                     CSV = one list with a Trade column, PDF = each trade's PDF one after the other

This module knows no trade details: it asks each trade module (trades/base.py) for its summary rows and its export."""

import csv
import io
import re

from fastapi import HTTPException, Response
from sqlalchemy.orm import Session

from app.core.safe_cell import safe_cell
from app.trades import registry

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEAD = ["Trade", "Condition", "Kind", "Quantity", "Unit", "Items", "Note"]


def _project_slug(project) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", project.name).strip("_") or "project"


def _attachment(data: bytes, media: str, name: str) -> Response:
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


def check_trade(trade: str) -> str:
    if trade != "all" and registry.get(trade) is None:
        raise HTTPException(404, f"Unknown or switched-off trade: {trade}")
    return trade


def require_bid(project, trade: str) -> None:
    """A trade the job is not bid on has nothing to download: its work is hidden until the trade is added again."""
    if trade not in [m.key for m in registry.of_project(project)]:
        raise HTTPException(409, f"This job is not bid on {trade}. Add it to the job's trades to download its work.")


def other_trade(db: Session, project, user, fmt: str, trade: str) -> Response:
    """A trade other than drywall, on its own."""
    module = registry.get(check_trade(trade))
    if module.export is None:
        raise HTTPException(409, f"The {module.label} takeoff is not built yet, so there is nothing to download.")
    require_bid(project, trade)
    return _attachment(*module.export(db, project, user, fmt))


def _rows(db: Session, project) -> tuple[list[dict], list[str]]:
    rows, skipped = [], []
    for module in registry.of_project(project):
        if module.summary_rows is None:
            skipped.append(module.label)
            continue
        rows.extend(module.summary_rows(db, project))
    return rows, skipped


def all_trades(db: Session, project, user, fmt: str) -> Response:
    base = f"{_project_slug(project)}_all_trades"
    if fmt == "csv":
        rows, _ = _rows(db, project)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(HEAD)
        for r in rows:
            writer.writerow([r["trade"], safe_cell(r["condition"]), r["kind"], r["quantity"], r["unit"], r["items"],
                             r.get("note", "")])
        return _attachment(("\ufeff" + buf.getvalue()).encode("utf-8"), "text/csv; charset=utf-8", f"{base}.csv")
    if fmt == "xlsx":
        return _attachment(_combined_workbook(db, project), XLSX, f"{base}.xlsx")
    if fmt == "pdf":
        return _attachment(_merged_pdf(db, project, user), "application/pdf", f"{base}.pdf")
    raise HTTPException(400, "Unknown format")


def _combined_workbook(db: Session, project) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    rows, skipped = _rows(db, project)
    wb = Workbook()
    summary = wb.active
    summary.title = "All trades"
    summary.append(HEAD)
    for r in rows:
        summary.append([r["trade"], safe_cell(r["condition"]), r["kind"], r["quantity"], r["unit"], r["items"],
                        r.get("note", "")])
    if skipped:
        summary.append([])
        summary.append([f"Not included (nothing built yet): {', '.join(skipped)}"])
    for cell in summary[1]:
        cell.font = Font(bold=True)
    for module in registry.of_project(project):
        mine = [r for r in rows if r["trade"] == module.key]
        if not mine:
            continue
        sheet = wb.create_sheet(module.label[:31])
        detail_keys = sorted({k for r in mine for k in r.get("details", {})})
        sheet.append(HEAD[1:] + detail_keys)
        for r in mine:
            sheet.append([safe_cell(r["condition"]), r["kind"], r["quantity"], r["unit"], r["items"], r.get("note", "")]
                         + [r.get("details", {}).get(k) for k in detail_keys])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _merged_pdf(db: Session, project, user) -> bytes:
    import fitz

    merged = fitz.open()
    for module in registry.of_project(project):
        if module.export is None:
            continue
        try:
            data, _, _ = module.export(db, project, user, "pdf")
        except HTTPException:
            continue  # a trade with nothing to draw yet does not stop the others
        part = fitz.open(stream=data, filetype="pdf")
        merged.insert_pdf(part)
        part.close()
    if merged.page_count == 0:
        raise HTTPException(409, "No trade has a takeoff to put in a PDF yet.")
    out = merged.tobytes()
    merged.close()
    return out
