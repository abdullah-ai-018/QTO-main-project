"""The numbers of the projects dashboard, counted from what is saved. Nothing here calls a model or starts any work."""

from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.db import get_db
from app.core.deps import project_trade
from app.models import (AiRun, Classification, PlanFile, Project, Sheet, TakeoffItem, User, WallInstance,
                        WallPage)
from app.roofing_models import RoofDocument, RoofDocumentPage, RoofPageClassification

router = APIRouter(tags=["dashboard"])

DAYS = 30          # length of the activity chart
DUE_SOON_DAYS = 7  # an open bid due within this many days (or overdue) needs attention
CLOSED = ("won", "lost", "submitted")
SEGMENT_NAME = "Segment"  # the viewer's measured line that is not a wall (its condition has no board layers)


def _day(moment: datetime | None) -> date | None:
    if moment is None:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).date()


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Totals, the last 30 days of work, the counts of every project and what needs a look."""
    query = db.query(Project).filter(Project.org_id == user.org_id)
    projects = query.all()
    ids = [p.id for p in projects]
    today = datetime.now(timezone.utc).date()
    since = today - timedelta(days=DAYS - 1)
    activity = {since + timedelta(days=i): {"sheets": 0, "marks": 0, "walls": 0} for i in range(DAYS)}
    rows: dict[str, dict] = {
        p.id: {"id": p.id, "name": p.name, "trade": project_trade(p), "sheets": 0, "floor_plans": 0, "verified": 0,
               "marks": 0, "walls": 0, "length_ft": 0.0, "pdfs": 0, "failed_pdfs": 0, "processing": 0,
               "analysis_failed": 0, "to_review": 0}
        for p in projects
    }

    def count_day(moment, key: str) -> None:
        day = _day(moment)
        if day in activity:
            activity[day][key] += 1

    if ids:
        for project_id, status in (db.query(PlanFile.project_id, PlanFile.status)
                                   .filter(PlanFile.project_id.in_(ids), PlanFile.archived_at.is_(None))):
            row = rows[project_id]
            row["pdfs"] += 1
            row["failed_pdfs"] += status == "failed"
            row["processing"] += status in ("uploaded", "processing")

        sheets = (db.query(Sheet.project_id, Sheet.created_at, Sheet.scale_verified, Sheet.pixels_per_foot,
                           WallPage.classification, WallPage.catalog_warning)
                  .outerjoin(WallPage, WallPage.sheet_id == Sheet.id)
                  .filter(Sheet.project_id.in_(ids), Sheet.archived_at.is_(None)))
        for project_id, created, verified, scale, classification, warning in sheets:
            row = rows[project_id]
            row["sheets"] += 1
            row["to_review"] += bool(warning)
            if (classification or {}).get("kind") == "floor_plan":
                row["floor_plans"] += 1
                row["verified"] += bool(verified and scale)
            count_day(created, "sheets")

        marks = (db.query(Sheet.project_id, WallInstance.created_at).join(Sheet, Sheet.id == WallInstance.sheet_id)
                 .filter(Sheet.project_id.in_(ids), Sheet.archived_at.is_(None), WallInstance.review_status != "removed"))
        for project_id, created in marks:
            rows[project_id]["marks"] += 1
            count_day(created, "marks")

        # walls only: linear items, without the measured segments that are not walls
        items = (db.query(Sheet.project_id, TakeoffItem.quantity, TakeoffItem.created_at, Classification.name,
                          Classification.layers)
                 .join(Sheet, Sheet.id == TakeoffItem.sheet_id)
                 .join(Classification, Classification.id == TakeoffItem.classification_id)
                 .filter(Sheet.project_id.in_(ids), Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None),
                         TakeoffItem.kind == "linear"))
        for project_id, quantity, created, condition, layers in items:
            if condition == SEGMENT_NAME and not layers:
                continue
            rows[project_id]["walls"] += 1
            rows[project_id]["length_ft"] += quantity or 0.0
            count_day(created, "walls")

        # only the latest wall analysis of each PDF says whether it failed
        ranked = (db.query(AiRun.project_id, AiRun.status, func.row_number().over(
                    partition_by=AiRun.file_id, order_by=(AiRun.created_at.desc(), AiRun.id.desc())
                ).label("rank"))
                .join(PlanFile, PlanFile.id == AiRun.file_id)
                .filter(AiRun.project_id.in_(ids), AiRun.kind == "wall_catalog", PlanFile.archived_at.is_(None))
                .subquery())
        failures = (db.query(ranked.c.project_id, func.count())
                    .filter(ranked.c.rank == 1, ranked.c.status == "failed").group_by(ranked.c.project_id))
        for project_id, count in failures:
            rows[project_id]["analysis_failed"] = count

        # Roofing documents & pages (counted separately from Drywall sheets/walls)
        for project_id, status in (db.query(RoofDocument.project_id, RoofDocument.status)
                                   .filter(RoofDocument.project_id.in_(ids), RoofDocument.archived_at.is_(None))):
            row = rows[project_id]
            row["pdfs"] += 1
            row["failed_pdfs"] += status == "failed"
            row["processing"] += status in ("uploaded", "rendering", "rendered", "processing")

        roof_pages = (db.query(RoofDocumentPage.project_id, RoofDocumentPage.created_at,
                               RoofPageClassification.review_status)
                      .outerjoin(RoofPageClassification, RoofPageClassification.page_id == RoofDocumentPage.id)
                      .filter(RoofDocumentPage.project_id.in_(ids), RoofDocumentPage.archived_at.is_(None)))
        for project_id, created, review_status in roof_pages:
            row = rows[project_id]
            row["sheets"] += 1
            if review_status in ("unverified", "needs_review"):
                row["to_review"] += 1
            count_day(created, "sheets")

    attention = []
    for p in projects:
        row = rows[p.id]
        row["length_ft"] = round(row["length_ft"], 1)
        due = (p.bid_due_date - today).days if p.bid_due_date and p.status not in CLOSED else None

        def flag(kind: str, label: str, rank: int) -> None:
            attention.append({"project_id": p.id, "name": p.name, "kind": kind, "label": label, "rank": rank})

        if row["failed_pdfs"]:
            flag("failed", f"{row['failed_pdfs']} PDF could not be read", 0)
        elif row["analysis_failed"]:
            flag("failed", "Wall analysis failed", 0)
        elif due is not None and due <= DUE_SOON_DAYS:
            flag("due", "Bid overdue" if due < 0 else "Bid due today" if due == 0 else f"Bid due in {due} days", 1)
        elif row["processing"]:
            flag("processing", "Processing", 2)
        elif row["floor_plans"] > row["verified"]:
            flag("scale", f"{row['floor_plans'] - row['verified']} floor plan scales to verify", 3)
        elif row["to_review"]:
            flag("review", f"{row['to_review']} pages to review", 4)
    attention.sort(key=lambda item: (item["rank"], item["name"].lower()))

    totals = {key: sum(row[key] for row in rows.values())
              for key in ("sheets", "floor_plans", "verified", "marks", "walls", "length_ft", "pdfs")}
    totals["length_ft"] = round(totals["length_ft"], 1)
    totals["projects"] = len(projects)
    totals["open_bids"] = sum(1 for p in projects if p.status not in ("won", "lost"))
    week = [activity[today - timedelta(days=i)] for i in range(7)]
    recent = datetime.now(timezone.utc) - timedelta(days=7)
    return {
        "totals": totals,
        "week": {**{key: sum(day[key] for day in week) for key in ("sheets", "marks", "walls")},
                 "projects": sum(1 for p in projects if p.created_at and _day(p.created_at) >= recent.date())},
        "activity": [{"date": day.isoformat(), **values} for day, values in activity.items()],
        "projects": list(rows.values()),
        "attention": attention,
    }
