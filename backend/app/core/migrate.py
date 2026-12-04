"""Tiny additive migrations for columns added after a table was first created.

create_all() creates missing tables but never adds columns to existing ones.
Each statement is idempotent. Replace with Alembic before production.
"""

from sqlalchemy import text

from app.core.db import Base, engine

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
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS replaces_id VARCHAR(36)",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS context_index_started_at TIMESTAMPTZ",
    "ALTER TABLE plan_files ADD COLUMN IF NOT EXISTS context_index_error TEXT",
    "CREATE INDEX IF NOT EXISTS ix_plan_files_archived_at ON plan_files (archived_at)",
    "ALTER TABLE sheets ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ",
    "CREATE INDEX IF NOT EXISTS ix_sheets_archived_at ON sheets (archived_at)",
    "ALTER TABLE wall_pages ADD COLUMN IF NOT EXISTS ocr JSON",
]


def migrate() -> None:
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        for s in STATEMENTS:
            conn.execute(text(s))
