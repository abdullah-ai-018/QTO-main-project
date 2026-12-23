"""Roofing facts and open questions written to the shared ledger under the `roofing.` namespace.

All dedupe keys and project fact keys start with `roofing.` so they can never collide with Drywall or Flooring.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core import trade_scope
from app.models import Classification, OpenQuestion, Sheet, TakeoffItem
from app.services.facts import store as facts
from app.trades.roofing.models import RoofingCalculation, RoofingItemConfig, RoofingReviewIssue

TRADE = "roofing"


def record_roofing_fact(
    db: Session,
    project_id: str,
    subject_type: str,
    subject_key: str,
    suffix: str,
    value,
    *,
    by: str | None = None,
    status: str = "confirmed",
    source: str = "estimator",
    evidence: dict | None = None,
):
    key = suffix if suffix.startswith("roofing.") else f"roofing.{suffix}"
    safe_source = (source or "roofing_pdf")[:20]
    fact = facts.record(
        db,
        project_id,
        subject_type[:20],
        subject_key[:100],
        key[:60],
        value,
        source=safe_source,
        by=by[:120] if by else None,
        status=status[:12],
        evidence=evidence,
    )
    fact.trade = TRADE
    db.flush()
    return fact


def sync_open_questions(db: Session, project_id: str) -> list[OpenQuestion]:
    """Rebuild Roofing `open_questions` from real open RoofingReviewIssues and unmeasured items."""
    sheets = {
        s.id: s
        for s in db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).all()
    }
    conds = {
        c.id: c
        for c in trade_scope.conditions_of(
            db.query(Classification).filter(Classification.project_id == project_id), TRADE
        ).all()
    }
    items = (
        trade_scope.items_of(
            db.query(TakeoffItem)
            .join(Sheet, Sheet.id == TakeoffItem.sheet_id)
            .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None)),
            TRADE,
        ).all()
    )
    cfgs = {c.item_id: c for c in db.query(RoofingItemConfig).filter(RoofingItemConfig.project_id == project_id).all()}
    issues = (
        db.query(RoofingReviewIssue)
        .filter(RoofingReviewIssue.project_id == project_id, RoofingReviewIssue.status == "open")
        .all()
    )

    desired: dict[str, dict] = {}
    # 1. Scale unverified questions for sheets with Roofing items
    for s_id in {it.sheet_id for it in items}:
        s = sheets.get(s_id)
        if not s:
            continue
        if not s.scale_verified or not s.pixels_per_foot:
            dkey = f"roofing.scale.{s.id}"
            desired[dkey] = {
                "kind": "scale_unverified",
                "subject_type": "sheet",
                "subject_key": facts.sheet_key(s),
                "sheet_id": s.id,
                "prompt": f"Verify or calibrate drawing scale on Roofing sheet {s.number or s.id[:6]}.",
                "options": None,
            }

    # 2. Missing pitch questions
    for it in items:
        cfg = cfgs.get(it.id)
        if cfg and cfg.approval_status == "rejected":
            continue
        calcs = (
            db.query(RoofingCalculation)
            .filter(RoofingCalculation.item_id == it.id, RoofingCalculation.calc_status == "pending")
            .all()
        )
        for c in calcs:
            for reason in (c.pending_reasons or []):
                dkey = f"roofing.{reason}.{it.id}"
                s = sheets.get(it.sheet_id)
                desired[dkey] = {
                    "kind": "roofing_input",
                    "subject_type": "roofing_item",
                    "subject_key": it.id,
                    "sheet_id": it.sheet_id,
                    "prompt": f"{(conds.get(it.classification_id).name if it.classification_id in conds else 'Roofing item')}: {reason.replace('_', ' ')}",
                    "options": None,
                }

    # 3. Critical open issues (scale invalidated, crush under AC, conflicting elevations)
    for iss in issues:
        if iss.issue_type in ("scale_invalidated", "unconfirmed_rule", "missing_pitch", "conflicting_info"):
            dkey = f"roofing.issue.{iss.id}"
            desired[dkey] = {
                "kind": iss.issue_type[:24],
                "subject_type": "sheet" if iss.sheet_id else "project",
                "subject_key": (facts.sheet_key(sheets[iss.sheet_id]) if iss.sheet_id in sheets else project_id)[:100],
                "sheet_id": iss.sheet_id,
                "prompt": iss.title[:400],
                "options": None,
            }

    existing = (
        db.query(OpenQuestion)
        .filter(OpenQuestion.project_id == project_id, OpenQuestion.trade == TRADE)
        .all()
    )
    by_key = {q.dedupe_key: q for q in existing}
    out: list[OpenQuestion] = []

    for dkey, spec in desired.items():
        q = by_key.get(dkey)
        if q is None:
            q = OpenQuestion(
                project_id=project_id,
                trade=TRADE,
                dedupe_key=dkey[:160],
                status="open",
                **spec,
            )
            db.add(q)
        else:
            q.kind = spec["kind"]
            q.prompt = spec["prompt"]
            if q.status == "closed":
                q.status = "open"
        out.append(q)

    for dkey, q in by_key.items():
        if dkey not in desired and q.status == "open":
            q.status = "closed"

    db.flush()
    return out
