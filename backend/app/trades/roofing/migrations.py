"""Idempotent PostgreSQL/SQLite additive migrations for Roofing trade tables (`roofing_*`).

Every statement uses `IF NOT EXISTS` and runs inside core/migrate.py after shared tables are ensured.
"""

from __future__ import annotations

ROOFING_MIGRATIONS: tuple[str, ...] = (
    # Column upgrades for pre-existing tables if earlier drafts existed
    "ALTER TABLE roofing_levels ADD COLUMN IF NOT EXISTS overhang_width_ft DOUBLE PRECISION",
    "ALTER TABLE roofing_levels ADD COLUMN IF NOT EXISTS downspout_height_ft DOUBLE PRECISION",
    "ALTER TABLE roofing_products ADD COLUMN IF NOT EXISTS confirmed_waste_pct DOUBLE PRECISION",
    "ALTER TABLE roofing_products ADD COLUMN IF NOT EXISTS coverage_verified BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE roofing_products ADD COLUMN IF NOT EXISTS verified_by VARCHAR(255)",
    "ALTER TABLE roofing_products ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ",
    "ALTER TABLE roofing_assemblies ADD COLUMN IF NOT EXISTS verified_by VARCHAR(255)",
    "ALTER TABLE roofing_assemblies ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ",
    "ALTER TABLE roofing_material_layers ADD COLUMN IF NOT EXISTS confirmed_waste_pct DOUBLE PRECISION",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS overhang_width_ft DOUBLE PRECISION",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS downspout_height_ft DOUBLE PRECISION",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS ice_water_width_in DOUBLE PRECISION",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS waste_pct_override DOUBLE PRECISION",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS waste_confirmed BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS rejection_reason VARCHAR(500) NOT NULL DEFAULT ''",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS ai_suggestion JSON",
    "ALTER TABLE roofing_calculations ADD COLUMN IF NOT EXISTS component_key VARCHAR(64) NOT NULL DEFAULT 'base'",
    "ALTER TABLE roofing_calculations ADD COLUMN IF NOT EXISTS category VARCHAR(48) NOT NULL DEFAULT 'Flat / Low-Slope Roof'",
    "ALTER TABLE roofing_calculations ADD COLUMN IF NOT EXISTS scope VARCHAR(24) NOT NULL DEFAULT 'new'",
    "ALTER TABLE roofing_calculations ADD COLUMN IF NOT EXISTS pending_reasons JSON NOT NULL DEFAULT '[]'",
    "ALTER TABLE roofing_calculations ADD COLUMN IF NOT EXISTS missing_inputs JSON NOT NULL DEFAULT '[]'",
    "ALTER TABLE roofing_products ADD COLUMN IF NOT EXISTS units_per_package DOUBLE PRECISION",
    "ALTER TABLE roofing_products ADD COLUMN IF NOT EXISTS min_order_qty DOUBLE PRECISION",
    "ALTER TABLE roofing_assemblies ADD COLUMN IF NOT EXISTS confirmed_waste_pct DOUBLE PRECISION",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS secondary_pitch VARCHAR(24)",
    "ALTER TABLE roofing_item_configs ADD COLUMN IF NOT EXISTS valley_angle_deg DOUBLE PRECISION",
)
