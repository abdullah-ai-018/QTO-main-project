import csv
import io
import re

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.db import get_db
from app.core.deps import get_project
from app.core import trade_scope
from app.services import exports
from app.models import AiRun, Classification, PlanFile, Sheet, TakeoffItem, User
from app.services.takeoff.export import build_workbook, feet_inches, item_quantity, takeoff_report
from app.services.takeoff.markup_pdf import build_markup_pdf
from app.services.takeoff.materials import UNITS, summarize, summarize_by_sheet

router = APIRouter(tags=["reports"])


def _load(db: Session, project_id: str):
    classes = (db.query(Classification).filter(Classification.project_id == project_id, Classification.trade == "drywall")
               .order_by(Classification.sort_order, Classification.created_at).all())
    items = (trade_scope.items_of(db.query(TakeoffItem).join(Sheet, Sheet.id == TakeoffItem.sheet_id)
             .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None))).all())
    ppf = {sid: v for sid, v in db.query(Sheet.id, Sheet.pixels_per_foot).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None))}
    return classes, items, ppf


def _heights(db: Session, project_id: str) -> dict[str, float | None]:
    """The wall height saved for each floor plan, so a wall's area uses the height of the floor it was traced on."""
    return {sid: v for sid, v in db.query(Sheet.id, Sheet.wall_height_ft).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None))}


def _live_sheets(db: Session, project_id: str) -> list[Sheet]:
    return (db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None))
            .order_by(Sheet.sort_order, Sheet.page_index, Sheet.id).all())


@router.get("/projects/{project_id}/summary")
def project_summary(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = get_project(db, project_id, user)
    classes, items, ppf = _load(db, p.id)
    return summarize(classes, items, p.settings or {}, ppf, _heights(db, p.id))


@router.get("/projects/{project_id}/summary/by-sheet")
def summary_by_sheet(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The same quantities split by floor plan, for the viewer's folder tree and its quantity list."""
    p = get_project(db, project_id, user)
    classes, items, _ = _load(db, p.id)
    return {"sheets": summarize_by_sheet(classes, items, p.settings or {}, _live_sheets(db, p.id), _heights(db, p.id))}


@router.get("/projects/{project_id}/export.xlsx")
def export_xlsx(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
                trade: str = "drywall"):
    p = get_project(db, project_id, user)
    if trade == "drywall":
        exports.require_bid(p, "drywall")
    if trade != "drywall":  # another trade, or all of them together (services/exports.py)
        return exports.all_trades(db, p, user, "xlsx") if exports.check_trade(trade) == "all" else exports.other_trade(db, p, user, "xlsx", trade)
    classes, items, ppf = _load(db, p.id)
    ordered = _live_sheets(db, p.id)
    report = takeoff_report(classes, items, p.settings or {}, ppf, _heights(db, p.id), ordered)

    sheets = {s.id: s for s in ordered}
    cmap = {c.id: c for c in classes}
    rows = []
    ids = {i.id for i in items}
    for it in sorted(items, key=lambda i: (sheets[i.sheet_id].sort_order, i.created_at)):
        s, c = sheets[it.sheet_id], cmap.get(it.classification_id)
        rows.append([s.number, s.title, c.name if c else "", it.kind, item_quantity(it, ids), UNITS[it.kind]])

    plans = [{"sheet": s.number or "", "title": s.title or "", "scale": s.scale_text or ("Custom" if s.pixels_per_foot else "Not set"),
              "verified": bool(s.scale_verified and s.pixels_per_foot),
              "walls": sum(w["sheet_id"] == s.id for w in report["walls"]),
              "items": sum(i.sheet_id == s.id for i in items)}
             for s in ordered if any(i.sheet_id == s.id for i in items)]
    data = build_workbook(p, report, rows, {c.id: c.tag or "" for c in classes},
                          notes={c.id: c.notes or "" for c in classes}, plans=plans,
                          prepared_by=getattr(user, "name", "") or user.email)
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{_filename(p, "xlsx")}"'},
    )


def _filename(p, ext: str) -> str:
    return (re.sub(r"[^A-Za-z0-9_-]+", "_", p.name).strip("_") or "project") + f"_drywall_takeoff.{ext}"


CSV_COLUMNS = [("Condition", "name"), ("Kind", "kind"), ("Quantity", "quantity"), ("Unit", "unit"),
               ("Items", "item_count"), ("Wall SF", "wall_sqft"), ("Board SF", "board_sqft"),
               ("Board sheets", "board_sheets"), ("Board size", "board_size"), ("Studs", "studs"),
               ("Track LF", "track_lf"), ("Screws", "screws"), ("Tape LF", "tape_lf"), ("Mud buckets", "mud_buckets")]
CSV_EXTRA = ["Tag", "Heights"]  # after the columns above, so an import that reads them by position still works


@router.get("/projects/{project_id}/export.csv")
def export_csv(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user),
               trade: str = "drywall"):
    """One row per condition with its quantity and materials, for estimating software."""
    p = get_project(db, project_id, user)
    if trade == "drywall":
        exports.require_bid(p, "drywall")
    if trade != "drywall":
        return exports.all_trades(db, p, user, "csv") if exports.check_trade(trade) == "all" else exports.other_trade(db, p, user, "csv", trade)
    classes, items, ppf = _load(db, p.id)
    summary = summarize(classes, items, p.settings or {}, ppf, _heights(db, p.id))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([h for h, _ in CSV_COLUMNS] + CSV_EXTRA)
    tags = {c.id: c.tag or "" for c in classes}
    for r in summary["rows"]:
        if r["item_count"] or r["opening_qty"]:
            w.writerow([r[k] for _, k in CSV_COLUMNS]
                       + [tags.get(r["classification_id"], ""), " / ".join(feet_inches(h) for h in r["heights_ft"])])
    # BOM so Excel opens it as UTF-8 (names with accents or inch marks)
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{_filename(p, "csv")}"'})


@router.get("/projects/{project_id}/export.pdf")
def export_markup_pdf(project_id: str, walls_only: bool = False, db: Session = Depends(get_db),
                      user: User = Depends(get_current_user), trade: str = "drywall"):
    """The plan pages that have takeoff on them, with every item drawn in its condition's color and each wall numbered,
    followed by the wall schedule with floor and project totals.
    walls_only=true leaves ceilings and counts off, for a walls-only bid markup."""
    p = get_project(db, project_id, user)
    if trade == "drywall":
        exports.require_bid(p, "drywall")
    if trade != "drywall":
        return exports.all_trades(db, p, user, "pdf") if exports.check_trade(trade) == "all" else exports.other_trade(db, p, user, "pdf", trade)
    classes, items, ppf = _load(db, p.id)
    if walls_only:
        items = [i for i in items if i.kind == "linear"]
    sheets = _live_sheets(db, p.id)
    report = takeoff_report(classes, items, p.settings or {}, ppf, _heights(db, p.id), sheets)
    paths = {f.id: f.path for f in db.query(PlanFile).filter(PlanFile.project_id == p.id)}
    by_sheet: dict[str, list] = {}
    for it in items:
        by_sheet.setdefault(it.sheet_id, []).append(it)
    try:
        data = build_markup_pdf(p.name, sheets, paths, by_sheet, {c.id: c for c in classes},
                                walls_only=walls_only, report=report)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{_filename(p, "pdf")}"'})


@router.get("/projects/{project_id}/ai/cost")
def ai_cost(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """What this project's AI runs cost, in USD, by task, by model and by UTC day. Runs that used tokens
    but whose model has no listed price are counted in unpriced_runs and left out of the sums."""
    p = get_project(db, project_id, user)
    runs = db.query(AiRun).filter(AiRun.project_id == p.id, AiRun.input_tokens + AiRun.output_tokens > 0).all()
    total, by_kind, by_model, by_day, unpriced = 0.0, {}, {}, {}, 0
    for r in runs:
        if r.cost_usd is None:
            unpriced += 1
            continue
        total += r.cost_usd
        for table, key in ((by_kind, r.kind), (by_model, r.model or "unknown"), (by_day, r.created_at.date().isoformat())):
            table[key] = table.get(key, 0.0) + r.cost_usd
    rnd = lambda d: {k: round(v, 4) for k, v in sorted(d.items())}  # noqa: E731
    return {"total_usd": round(total, 4), "runs": len(runs), "unpriced_runs": unpriced,
            "by_kind": rnd(by_kind), "by_model": rnd(by_model), "by_day": rnd(by_day)}
