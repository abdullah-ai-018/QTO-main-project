"""Serialize capped AI spending per company, across API and worker processes."""

import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from threading import Lock

from sqlalchemy import text

from app.core.config import settings
from app.models import AiRun, Project
from app.services.ai import llm
from app.services.ai.pricing import estimate_cost

_held: ContextVar[frozenset] = ContextVar("ai_budget_locks", default=frozenset())
_local_locks: dict[str, Lock] = {}
_local_guard = Lock()


def require_priced(provider: str, model: str) -> None:
    if settings.ai_daily_budget_usd > 0 and estimate_cost(provider, model, 1, 1) is None:
        raise llm.AIError("This model has no verified price. Update its pricing before using a daily AI budget.")


def exhausted(db, org_id: str) -> bool:
    from app.routers.ai import spent_today

    if settings.ai_daily_budget_usd <= 0:
        return False
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    unknown = (db.query(AiRun.id).join(Project, Project.id == AiRun.project_id)
               .filter(Project.org_id == org_id, AiRun.created_at >= start, AiRun.cost_usd.is_(None),
                       AiRun.input_tokens + AiRun.output_tokens > 0).first())
    if unknown:
        raise llm.AIError("Today's AI spend includes an unpriced call. Resolve its price before making more paid calls.")
    return spent_today(db, org_id) >= settings.ai_daily_budget_usd


@contextmanager
def company_lock(db, org_id: str | None):
    """No transaction is held across the provider wait. PostgreSQL releases the session lock on process failure.

    Capped jobs book their usage before releasing this lock. Uncapped local operation keeps its existing parallelism.
    A single already-started provider call can exceed the remaining budget; billing hard caps belong at the provider.
    """
    if settings.ai_daily_budget_usd <= 0 or not org_id or org_id in _held.get():
        yield
        return
    engine = db.get_bind()
    connection = None
    local = None
    acquired = False
    key = int.from_bytes(hashlib.sha256(f"qto-ai:{org_id}".encode()).digest()[:8], "big", signed=True)
    try:
        if engine.dialect.name == "postgresql":
            connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
            acquired = bool(connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}))
        else:  # SQLite test and single-process local deployments
            with _local_guard:
                local = _local_locks.setdefault(org_id, Lock())
            acquired = local.acquire(blocking=False)
        if not acquired:
            raise llm.AIError("Another AI request is using this company's daily budget. Please retry shortly.")
        token = _held.set(_held.get() | {org_id})
        try:
            yield
        finally:
            _held.reset(token)
    finally:
        if connection is not None:
            try:
                if acquired:
                    connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            finally:
                connection.close()
        elif acquired and local is not None:
            local.release()
