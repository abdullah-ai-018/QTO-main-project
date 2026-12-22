"""Tiny additive migrations for columns added after a table was first created.

create_all() creates missing tables but never adds columns to existing ones.
Each statement is idempotent (IF NOT EXISTS) and runs in its own transaction, so a step that stopped half way is
simply run again on the next start. Known: migrations are ad-hoc; Alembic is planned (see docs/ARCHITECTURE.md).

A step that waits too long for a lock (lock_timeout) or loses its connection is retried; after
settings.migrate_max_retries attempts the start stops with a MigrationError that names the step.
"""

import logging
import time
from collections.abc import Callable
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.db import Base, engine

log = logging.getLogger(__name__)


class MigrationError(RuntimeError):
    """A migration step failed for good; the message says which step and what to do."""


STATEMENTS = [
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS tag VARCHAR(30) NOT NULL DEFAULT ''",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS source VARCHAR(10) NOT NULL DEFAULT 'manual'",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS opening_width_ft DOUBLE PRECISION",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS opening_height_ft DOUBLE PRECISION",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS deduct_from_id VARCHAR(36)",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS schedule_qty INTEGER",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS is_drywall BOOLEAN",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS drywall_prob DOUBLE PRECISION",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS drywall_proof JSON",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS build JSON",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS discipline VARCHAR(30)",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS sheet_type VARCHAR(40)",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS walls_complete BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS scale_verified BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS scale_verified_by VARCHAR(36)",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS scale_verified_at TIMESTAMPTZ",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS scale_verification JSON",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS wall_height_ft DOUBLE PRECISION",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS wall_height_note VARCHAR(300)",
    "CREATE INDEX IF NOT EXISTS ix_sheets_file_page ON sheets (file_id, page_index)",
    "ALTER TABLE ai_runs ADD COLUMN IF NOT EXISTS parent_id VARCHAR(36)",
    "ALTER TABLE ai_runs ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION",
    "ALTER TABLE ai_runs ADD COLUMN IF NOT EXISTS file_id VARCHAR(36) REFERENCES plan_files(id) ON DELETE CASCADE",
    "CREATE INDEX IF NOT EXISTS ix_ai_runs_file_id ON ai_runs (file_id)",
    "ALTER TABLE takeoff_items ADD COLUMN IF NOT EXISTS evidence JSON",
    "ALTER TABLE takeoff_items ADD COLUMN IF NOT EXISTS holes JSON",
    "ALTER TABLE takeoff_items ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS ix_takeoff_items_deleted_at ON takeoff_items (deleted_at)",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS sha256 VARCHAR(64)",
    "CREATE INDEX IF NOT EXISTS ix_plan_files_project_sha256 ON plan_files (project_id, sha256)",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS replaces_id VARCHAR(36)",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS context_index_started_at TIMESTAMPTZ",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS context_index_error TEXT",
    "CREATE INDEX IF NOT EXISTS ix_plan_files_archived_at ON plan_files (archived_at)",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS ix_sheets_archived_at ON sheets (archived_at)",
    "ALTER TABLE wall_pages ADD COLUMN IF NOT EXISTS ocr JSON",
    "ALTER TABLE classifications ADD COLUMN IF NOT EXISTS trade VARCHAR(20) NOT NULL DEFAULT 'drywall'",
    "CREATE INDEX IF NOT EXISTS ix_classifications_trade ON classifications (trade)",
    "ALTER TABLE ai_runs ADD COLUMN IF NOT EXISTS trade VARCHAR(20) NOT NULL DEFAULT 'drywall'",
    "CREATE INDEX IF NOT EXISTS ix_ai_runs_trade ON ai_runs (trade)",
    "ALTER TABLE open_questions ADD COLUMN IF NOT EXISTS trade VARCHAR(20) NOT NULL DEFAULT 'drywall'",
    "CREATE INDEX IF NOT EXISTS ix_open_questions_trade ON open_questions (trade)",
    "ALTER TABLE project_facts ADD COLUMN IF NOT EXISTS trade VARCHAR(20) NOT NULL DEFAULT 'drywall'",
    "CREATE INDEX IF NOT EXISTS ix_project_facts_trade ON project_facts (trade)",
    "ALTER TABLE sheet_markups ADD COLUMN IF NOT EXISTS trade VARCHAR(20) NOT NULL DEFAULT 'drywall'",
    # The trades an estimator chose for a project. This block must stay BELOW the `trade` columns above: the backfill
    # reads classifications.trade. Every older project was a drywall job, plus whatever else it holds work for.
    # Added empty first, so the backfill can tell an old project (NULL) from a new one that really chose its trades.
    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS trades JSON",
    """UPDATE projects p SET trades = (
           SELECT json_agg(t.trade ORDER BY t.trade)
           FROM (SELECT 'drywall' AS trade
                 UNION SELECT c.trade FROM classifications c WHERE c.project_id = p.id) t)
       WHERE p.trades IS NULL""",
    """ALTER TABLE projects ALTER COLUMN trades SET DEFAULT '["drywall"]'""",
    "ALTER TABLE projects ALTER COLUMN trades SET NOT NULL",
]


LOCK_NOT_AVAILABLE = "55P03"  # lock_timeout ran out
QUERY_CANCELED = "57014"  # statement_timeout ran out


def _reason(error: OperationalError) -> str:
    code = str(getattr(error.orig, "sqlstate", None) or getattr(error.orig, "pgcode", None) or "")
    if code == LOCK_NOT_AVAILABLE:
        return "waiting for a lock on a table (another session holds it)"
    if code == QUERY_CANCELED:
        return "statement timed out"
    return "database not reachable or connection lost"


def _run_step(name: str, action: Callable[[], None]) -> None:
    """Run one migration step, retrying it on a lock wait, a timeout or a lost connection."""
    attempts = settings.migrate_max_retries
    for attempt in range(1, attempts + 1):
        try:
            action()
            return
        except OperationalError as error:
            reason = _reason(error)
            if attempt == attempts:
                raise MigrationError(
                    f"Migration step failed after {attempts} attempts: {name}. Last error: {reason}. Stop the session "
                    f"that holds the table (an idle transaction is ended after {settings.db_idle_in_transaction_timeout_s} s) "
                    "and start the backend again."
                ) from error
            log.warning("Migration step %r: %s (attempt %d of %d), retrying in %.1f s", name, reason, attempt, attempts,
                        settings.migrate_retry_delay_s)
            time.sleep(settings.migrate_retry_delay_s)


def _run_statement(sql: str) -> None:
    """One statement in its own transaction. Postgres: a longer statement limit than the app's, the same lock limit."""
    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text(f"SET LOCAL statement_timeout = {int(settings.migrate_statement_timeout_s * 1000)}"))
            conn.execute(text(f"SET LOCAL lock_timeout = {int(settings.db_lock_timeout_s * 1000)}"))
        conn.execute(text(sql))


def _short(sql: str) -> str:
    flat = " ".join(sql.split())
    return flat if len(flat) <= 90 else flat[:87] + "..."


@contextmanager
def _one_at_a_time():
    """Several API processes start together: only one runs the migration steps at a time (the steps are idempotent, so
    the others then find nothing left to do). PostgreSQL only; other databases (tests) run without it."""
    if engine.dialect.name != "postgresql":
        yield
        return
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    key = 727_001
    try:
        waited = 0.0
        # try-lock in a loop: the session's lock_timeout (a few seconds) would cut a plain blocking wait short
        while not connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}):
            if waited > settings.migrate_max_retries * settings.migrate_retry_delay_s:
                raise MigrationError("Another process has held the migration lock for too long. Restart once it finishes.")
            time.sleep(1.0)
            waited += 1.0
        try:
            yield
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
    finally:
        connection.close()


def migrate() -> None:
    with _one_at_a_time():
        _migrate()


def _migrate() -> None:
    from app.trades import registry

    statements = STATEMENTS + registry.all_migrations()  # then each trade's own tables (trades/<trade>/migrations.py)
    total = len(statements) + 1
    log.info("Migrations: %d steps", total)
    log.info("Migration 1/%d: create missing tables", total)
    _run_step("create missing tables", lambda: Base.metadata.create_all(engine))
    log.info("Migration 1/%d done", total)
    for number, sql in enumerate(statements, start=2):
        log.info("Migration %d/%d: %s", number, total, _short(sql))
        _run_step(_short(sql), lambda sql=sql: _run_statement(sql))
        log.info("Migration %d/%d done", number, total)
    log.info("Migrations finished")
