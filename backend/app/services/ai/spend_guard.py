"""A soft daily cap on AI spend (settings.ai_soft_daily_budget_usd).

Unlike the strict AI_DAILY_BUDGET_USD (budget.py), this never serialises AI calls and needs every model to be priced: it
is checked when a chat answer, an analysis job or an embedding run is about to start. A call with no listed price is
counted at the dearest listed rate, so the estimate is never low. Work already running is not cut off."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AiRun, Project
from app.services.ai import llm

DEAREST_RATE = (4.00, 20.00)  # USD per million input / output tokens: the dearest listed model (pricing.py)


def estimated_spend_today(db: Session, org_id: str) -> float:
    """USD this company's AI runs cost since 00:00 UTC; runs with no price count at DEAREST_RATE."""
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    base = db.query(AiRun).join(Project, Project.id == AiRun.project_id).filter(Project.org_id == org_id,
                                                                                AiRun.created_at >= start)
    priced = base.with_entities(func.coalesce(func.sum(AiRun.cost_usd), 0.0)).filter(AiRun.cost_usd.isnot(None)).scalar()
    in_tok, out_tok = base.with_entities(func.coalesce(func.sum(AiRun.input_tokens), 0),
                                         func.coalesce(func.sum(AiRun.output_tokens), 0)).filter(
        AiRun.cost_usd.is_(None)).one()
    return float(priced or 0.0) + (float(in_tok) * DEAREST_RATE[0] + float(out_tok) * DEAREST_RATE[1]) / 1_000_000


def reached(db: Session, org_id: str | None) -> str | None:
    """The message to show when today's soft cap is reached, else None."""
    cap = settings.ai_soft_daily_budget_usd
    if cap <= 0 or not org_id:
        return None
    spent = estimated_spend_today(db, org_id)
    if spent < cap:
        return None
    return (f"Today's AI limit of ${cap:,.2f} has been reached (about ${spent:,.2f} used). "
            "It resets at 00:00 UTC. Ask an administrator to raise AI_SOFT_DAILY_BUDGET_USD if more is needed.")


def check_http(db: Session, org_id: str | None) -> None:
    message = reached(db, org_id)
    if message:
        raise HTTPException(402, message)


def check_job(db: Session, org_id: str | None) -> None:
    message = reached(db, org_id)
    if message:
        raise llm.AIError(message)
