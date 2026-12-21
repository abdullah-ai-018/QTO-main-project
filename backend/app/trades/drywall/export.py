"""Drywall downloads. They are the original report code (routers/reports.py), called through the trade interface so the
"all trades" export can ask every trade the same way."""

from sqlalchemy.orm import Session


def summary_rows(db: Session, project) -> list[dict]:
    """One line per drywall condition that has quantity: the same numbers as the summary page."""
    from app.routers import reports
    from app.trades.drywall.takeoff.materials import summarize

    classes, items, ppf = reports._load(db, project.id)
    summary = summarize(classes, items, project.settings or {}, ppf, reports._heights(db, project.id))
    rows = []
    for r in summary["rows"]:
        if r["item_count"] or r.get("opening_qty"):
            rows.append({"trade": "drywall", "condition": r["name"], "kind": r["kind"], "quantity": r["quantity"],
                         "unit": r["unit"], "items": r["item_count"],
                         "details": {k: r[k] for k in ("wall_sqft", "board_sqft", "board_sheets", "studs", "track_lf",
                                                       "screws", "tape_lf", "mud_buckets") if k in r}})
    return rows


def export(db: Session, project, user, fmt: str) -> tuple[bytes, str, str]:
    """(bytes, media type, file name) of the drywall Excel, CSV or PDF, exactly as the project's export buttons give it."""
    from app.routers import reports

    call = {"xlsx": reports.export_xlsx, "csv": reports.export_csv, "pdf": reports.export_markup_pdf}[fmt]
    kwargs = {"walls_only": False} if fmt == "pdf" else {}
    response = call(project.id, db=db, user=user, trade="drywall", **kwargs)
    name = response.headers["content-disposition"].split('filename="')[1].rstrip('"')
    return bytes(response.body), response.media_type, name
