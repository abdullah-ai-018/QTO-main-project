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
    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS trade VARCHAR(20) NOT NULL DEFAULT 'drywall'",
    "CREATE INDEX IF NOT EXISTS ix_projects_trade ON projects (trade)",
    "CREATE INDEX IF NOT EXISTS ix_roof_documents_project_sha256 ON roof_documents (project_id, sha256)",
    "CREATE INDEX IF NOT EXISTS ix_roof_documents_project_archived ON roof_documents (project_id, archived_at)",
    "CREATE INDEX IF NOT EXISTS ix_roof_pages_project_doc ON roof_document_pages (project_id, document_id)",
    "CREATE INDEX IF NOT EXISTS ix_roof_classifications_project_type ON roof_page_classifications (project_id, detected_page_type)",
    "CREATE INDEX IF NOT EXISTS ix_roof_entities_doc_cat_type ON roof_extracted_entities (document_id, category, entity_type)",
    "CREATE INDEX IF NOT EXISTS ix_roof_entities_project_cat ON roof_extracted_entities (project_id, category)",
    "CREATE INDEX IF NOT EXISTS ix_roof_refs_project_target ON roof_document_references (project_id, target_sheet_key)",
    "CREATE INDEX IF NOT EXISTS ix_roof_refs_doc_source ON roof_document_references (document_id, source_page_id)",
    "CREATE INDEX IF NOT EXISTS ix_roof_jobs_doc_type_status ON roof_processing_jobs (document_id, job_type, status)",
    "ALTER TABLE roof_document_pages ADD COLUMN IF NOT EXISTS scale_source VARCHAR(24) NOT NULL DEFAULT 'none'",
    "ALTER TABLE roof_document_pages ADD COLUMN IF NOT EXISTS scale_verified BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE roof_document_pages ADD COLUMN IF NOT EXISTS default_pitch VARCHAR(24)",
    "ALTER TABLE roof_document_pages ADD COLUMN IF NOT EXISTS roof_system VARCHAR(16)",
    "ALTER TABLE roof_document_pages ADD COLUMN IF NOT EXISTS is_superseded BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE roof_document_pages ADD COLUMN IF NOT EXISTS superseded_by_page_id VARCHAR(36)",
    "ALTER TABLE roof_documents ADD COLUMN IF NOT EXISTS ai_status VARCHAR(32) NOT NULL DEFAULT 'pending'",
    "ALTER TABLE roof_documents ADD COLUMN IF NOT EXISTS ai_error TEXT",
    "ALTER TABLE roof_processing_jobs ADD COLUMN IF NOT EXISTS error_code VARCHAR(48)",
    "ALTER TABLE roof_conditions ADD COLUMN IF NOT EXISTS level_id VARCHAR(36)",
    "ALTER TABLE roof_conditions ADD COLUMN IF NOT EXISTS assembly_id VARCHAR(36)",
    "ALTER TABLE roof_conditions ADD COLUMN IF NOT EXISTS roof_system VARCHAR(16)",
    "ALTER TABLE roof_conditions ADD COLUMN IF NOT EXISTS scope VARCHAR(16) NOT NULL DEFAULT 'new'",
    "ALTER TABLE roof_conditions ADD COLUMN IF NOT EXISTS edge_role VARCHAR(32)",
    "ALTER TABLE roof_conditions ADD COLUMN IF NOT EXISTS parapet_height_ft DOUBLE PRECISION",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS level_id VARCHAR(36)",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS assembly_id VARCHAR(36)",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS scope VARCHAR(16) NOT NULL DEFAULT 'new'",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS edge_role VARCHAR(32)",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS parapet_height_ft DOUBLE PRECISION",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS rule_version INTEGER",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS approval_status VARCHAR(24) NOT NULL DEFAULT 'draft'",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS approved_by VARCHAR(255)",
    "ALTER TABLE roof_takeoff_items ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS ix_roof_conditions_project ON roof_conditions (project_id, sort_order)",
    "CREATE INDEX IF NOT EXISTS ix_roof_takeoff_page_deleted ON roof_takeoff_items (page_id, deleted_at)",
    "CREATE INDEX IF NOT EXISTS ix_roof_markups_page_deleted ON roof_markups (page_id, deleted_at)",
    "CREATE INDEX IF NOT EXISTS ix_roof_levels_project_order ON roof_levels (project_id, sort_order)",
    "CREATE INDEX IF NOT EXISTS ix_roof_rules_org_active ON roof_rule_profiles (org_id, scope, is_active)",
    "CREATE INDEX IF NOT EXISTS ix_roof_rules_project_version ON roof_rule_profiles (project_id, version)",
    "CREATE INDEX IF NOT EXISTS ix_roof_products_org_cat ON roof_products (org_id, category)",
    "CREATE INDEX IF NOT EXISTS ix_roof_assemblies_project_code ON roof_assemblies (project_id, code)",
    "CREATE INDEX IF NOT EXISTS ix_roof_layers_assembly_order ON roof_material_layers (assembly_id, layer_order)",
    "CREATE INDEX IF NOT EXISTS ix_roof_calc_project_item ON roof_calculation_results (project_id, takeoff_item_id)",
    "CREATE INDEX IF NOT EXISTS ix_roof_calc_status ON roof_calculation_results (project_id, approval_status)",
    "CREATE INDEX IF NOT EXISTS ix_roof_issues_project_status ON roof_review_issues (project_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_roof_issues_page ON roof_review_issues (page_id, status)",
    "CREATE INDEX IF NOT EXISTS ix_roof_audit_project_entity ON roof_audit_events (project_id, entity_type, entity_id)",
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


def migrate() -> None:
    total = len(STATEMENTS) + 1
    log.info("Migrations: %d steps", total)
    log.info("Migration 1/%d: create missing tables", total)
    _run_step("create missing tables", lambda: Base.metadata.create_all(engine))
    log.info("Migration 1/%d done", total)
    for number, sql in enumerate(STATEMENTS, start=2):
        log.info("Migration %d/%d: %s", number, total, _short(sql))
        _run_step(_short(sql), lambda sql=sql: _run_statement(sql))
        log.info("Migration %d/%d done", number, total)
    log.info("Migrations finished")
