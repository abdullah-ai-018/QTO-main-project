"""Versioned Roofing Estimating Rules ([CONFIRM] registry), audit helpers, and AI status classification.

Company-specific estimating rules marked [CONFIRM] start explicitly with `status='pending_confirmation'`
and `value=None`. Nothing here invents company defaults; every rule confirmation creates an immutable
version snapshot and a RoofAuditEvent.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.roofing_models import RoofAuditEvent, RoofReviewIssue, RoofRuleProfile

CONFIRM_RULE_DEFINITIONS: list[dict[str, Any]] = [
    {
        "key": "stack_definition_unit",
        "label": "Stack definition & unit",
        "category": "terminology",
        "description": "Exact estimator definition and takeoff unit (EA, LF pipe boot/height, size) for 'stack'.",
        "allowed_units": ["EA", "LF"],
    },
    {
        "key": "rake_board_rule",
        "label": "Rake board terminology & measurement",
        "category": "pitched_roof",
        "description": "Measurement convention (horizontal plan vs sloped rake LF, trim vs sub-fascia) for 'rake board'.",
        "allowed_units": ["LF", "EA"],
    },
    {
        "key": "counter_flashing_mapping",
        "label": "Counter vs counter flashing mapping",
        "category": "terminology",
        "description": "Mapping between shorthand 'counter' and 'counter flashing' / reglet flashing & unit.",
        "allowed_units": ["LF", "EA"],
    },
    {
        "key": "gate_strip_product",
        "label": "Gate strip actual product & terminology",
        "category": "terminology",
        "description": "Actual roofing product, spec, and unit meant by 'gate strip' in meeting notes.",
        "allowed_units": ["LF", "ROLL", "EA"],
    },
    {
        "key": "metal_coping_terminology",
        "label": "Metal coping terminology & sizing",
        "category": "flat_roof",
        "description": "Cap flashing / parapet coping width, gauge, return rules, and piece vs linear LF convention.",
        "allowed_units": ["LF", "EA"],
    },
    {
        "key": "crush_under_ac_product_unit",
        "label": "Crush under AC product & unit",
        "category": "flat_roof",
        "description": "Exact protection pad / walkway pad / sacrificial sheet / blocking meant by 'crush under AC' and its unit.",
        "allowed_units": ["EA", "SF", "LF"],
    },
    {
        "key": "soffit_unit",
        "label": "Soffit unit",
        "category": "pitched_roof",
        "description": "Whether soffit takeoff uses net area (SF) or overhang length (LF).",
        "allowed_units": ["SF", "LF"],
    },
    {
        "key": "vapor_barrier_unit",
        "label": "Vapor barrier unit",
        "category": "flat_roof",
        "description": "Takeoff and ordering unit (SF, Squares, or rolls including lap allowance) for vapor barrier.",
        "allowed_units": ["SF", "SQ", "ROLL"],
    },
    {
        "key": "ice_water_shield_width",
        "label": "Ice & Water Shield width and placement",
        "category": "pitched_roof",
        "description": "Course width(s) and eave/valley/rake/penetration coverage rules (e.g. 36 in single vs double course).",
        "allowed_units": ["SF", "LF", "ROLL"],
    },
    {
        "key": "material_waste_percentages",
        "label": "Waste percentage per material",
        "category": "materials",
        "description": "Company-approved default waste % per material category (shingles, membrane, iso, flashing, fasteners).",
        "allowed_units": ["%"],
    },
    {
        "key": "hip_valley_nonstandard_factor",
        "label": "Hip/valley factor for non-standard geometry",
        "category": "pitched_roof",
        "description": "Approved geometric calculation or review policy where adjacent roof plane pitches differ.",
        "allowed_units": ["factor"],
    },
    {
        "key": "opening_deduction_threshold",
        "label": "Opening deduction thresholds",
        "category": "calculation",
        "description": "Minimum opening/curb/skylight area (SF) deducted from roof field gross area.",
        "allowed_units": ["SF"],
    },
    {
        "key": "parapet_membrane_upturn_return",
        "label": "Parapet membrane upturn & return rules",
        "category": "flat_roof",
        "description": "Exact parapet upturn height, top-of-wall return wrap, and seam allowance for membrane SF.",
        "allowed_units": ["FT", "IN", "SF"],
    },
    {
        "key": "tapered_insulation_method",
        "label": "Tapered insulation calculation method",
        "category": "flat_roof",
        "description": "Approved method (supplier layout import only vs average-thickness board-ft) for tapered iso & crickets.",
        "allowed_units": ["BF", "SF", "LAYOUT"],
    },
    {
        "key": "steep_roof_labor_adjustments",
        "label": "Steep roof labor adjustments",
        "category": "pitched_roof",
        "description": "Pitch threshold tiers (e.g. >= 7:12) and labor adjustment policy.",
        "allowed_units": ["pitch"],
    },
    {
        "key": "tear_off_layers_disposal",
        "label": "Tear-off layers & disposal rules",
        "category": "demolition",
        "description": "Counting existing roof layers, haul-off weight/Square rules, and deck replacement triggers.",
        "allowed_units": ["SQ", "EA", "TON"],
    },
]

CONFIRM_RULE_KEYS = {item["key"] for item in CONFIRM_RULE_DEFINITIONS}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def default_pending_rules() -> dict[str, dict[str, Any]]:
    """Build an unconfirmed rules dictionary: zero invented defaults, all [CONFIRM] items explicit."""
    out: dict[str, dict[str, Any]] = {}
    for item in CONFIRM_RULE_DEFINITIONS:
        out[item["key"]] = {
            "label": item["label"],
            "category": item["category"],
            "description": item["description"],
            "allowed_units": list(item["allowed_units"]),
            "status": "pending_confirmation",
            "value": None,
            "unit": None,
            "confirmed_by": None,
            "confirmed_at": None,
            "note": "",
        }
    return out


def merge_rules_with_definitions(existing: dict | None) -> dict[str, dict[str, Any]]:
    base = default_pending_rules()
    for key, entry in (existing or {}).items():
        if key in base and isinstance(entry, dict):
            base[key] = {**base[key], **entry}
        elif isinstance(entry, dict):
            base[key] = deepcopy(entry)
    return base


def count_pending_confirmations(rules: dict | None) -> int:
    merged = merge_rules_with_definitions(rules)
    return sum(1 for entry in merged.values() if entry.get("status") != "confirmed")


def record_audit_event(
    db: Session,
    *,
    entity_type: str,
    entity_id: str,
    action: str,
    actor_email: str,
    project_id: str | None = None,
    org_id: str | None = None,
    before_state: dict | None = None,
    after_state: dict | None = None,
    reason: str = "",
) -> RoofAuditEvent:
    ev = RoofAuditEvent(
        project_id=project_id,
        org_id=org_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor_email=actor_email,
        before_state=before_state,
        after_state=after_state,
        reason=reason[:1000],
    )
    db.add(ev)
    return ev


def ensure_company_rule_profile(db: Session, org_id: str, *, actor_email: str = "system") -> RoofRuleProfile:
    """Return the active company-level Roofing rule profile, creating v1 (all pending confirmation) if missing."""
    active = (
        db.query(RoofRuleProfile)
        .filter(
            RoofRuleProfile.org_id == org_id,
            RoofRuleProfile.scope == "company",
            RoofRuleProfile.is_active.is_(True),
        )
        .order_by(RoofRuleProfile.version.desc())
        .first()
    )
    if active:
        merged = merge_rules_with_definitions(active.rules)
        if merged != (active.rules or {}):
            active.rules = merged
            db.flush()
        return active

    profile = RoofRuleProfile(
        org_id=org_id,
        project_id=None,
        scope="company",
        name="Company Roofing Rules",
        version=1,
        is_active=True,
        rules=default_pending_rules(),
        created_by=actor_email,
    )
    db.add(profile)
    db.flush()
    record_audit_event(
        db,
        org_id=org_id,
        entity_type="rule_profile",
        entity_id=profile.id,
        action="created",
        actor_email=actor_email,
        after_state={"version": 1, "scope": "company", "pending_confirmations": len(CONFIRM_RULE_DEFINITIONS)},
        reason="Initialized versioned Roofing company rules ([CONFIRM] items pending estimator confirmation).",
    )
    db.commit()
    db.refresh(profile)
    return profile


def get_effective_project_rule_profile(
    db: Session,
    *,
    org_id: str,
    project_id: str,
    actor_email: str = "system",
) -> RoofRuleProfile:
    """Return active project-pinned rules if overridden, otherwise active company profile."""
    proj_profile = (
        db.query(RoofRuleProfile)
        .filter(
            RoofRuleProfile.project_id == project_id,
            RoofRuleProfile.scope == "project",
            RoofRuleProfile.is_active.is_(True),
        )
        .order_by(RoofRuleProfile.version.desc())
        .first()
    )
    if proj_profile:
        return proj_profile
    return ensure_company_rule_profile(db, org_id, actor_email=actor_email)


def create_new_rule_version(
    db: Session,
    *,
    org_id: str,
    scope: str,
    project_id: str | None,
    updates: dict[str, dict[str, Any]],
    actor_email: str,
    name: str | None = None,
    reason: str = "",
) -> RoofRuleProfile:
    """Create a new immutable version of company or project rules without mutating older snapshots."""
    if scope == "project" and not project_id:
        raise ValueError("project_id is required for project rule scope")

    q = db.query(RoofRuleProfile).filter(RoofRuleProfile.org_id == org_id, RoofRuleProfile.scope == scope)
    if project_id:
        q = q.filter(RoofRuleProfile.project_id == project_id)
    prev = q.order_by(RoofRuleProfile.version.desc()).first()

    if prev is None and scope == "project":
        base_profile = ensure_company_rule_profile(db, org_id, actor_email=actor_email)
        next_rules = merge_rules_with_definitions(base_profile.rules)
        next_version = 1
        parent_id = base_profile.id
    elif prev is None:
        next_rules = default_pending_rules()
        next_version = 1
        parent_id = None
    else:
        next_rules = merge_rules_with_definitions(prev.rules)
        next_version = prev.version + 1
        parent_id = prev.id
        q.filter(RoofRuleProfile.is_active.is_(True)).update({RoofRuleProfile.is_active: False}, synchronize_session=False)

    now_iso = _now().isoformat()
    for key, patch in updates.items():
        if key not in next_rules:
            continue
        entry = dict(next_rules[key])
        if "value" in patch:
            entry["value"] = patch["value"]
        if "unit" in patch:
            entry["unit"] = patch["unit"]
        if "note" in patch and patch["note"] is not None:
            entry["note"] = str(patch["note"])[:500]
        if patch.get("confirm") or patch.get("status") == "confirmed":
            entry["status"] = "confirmed"
            entry["confirmed_by"] = actor_email
            entry["confirmed_at"] = now_iso
        elif patch.get("status") == "pending_confirmation":
            entry["status"] = "pending_confirmation"
            entry["confirmed_by"] = None
            entry["confirmed_at"] = None
        next_rules[key] = entry

    created = RoofRuleProfile(
        org_id=org_id,
        project_id=project_id if scope == "project" else None,
        scope=scope,
        name=name or (prev.name if prev else ("Project Roofing Rules" if scope == "project" else "Company Roofing Rules")),
        version=next_version,
        parent_profile_id=parent_id,
        is_active=True,
        rules=next_rules,
        created_by=actor_email,
    )
    db.add(created)
    db.flush()
    record_audit_event(
        db,
        org_id=org_id,
        project_id=project_id if scope == "project" else None,
        entity_type="rule_profile",
        entity_id=created.id,
        action="version_created",
        actor_email=actor_email,
        before_state={"version": prev.version, "profile_id": prev.id} if prev else None,
        after_state={"version": created.version, "profile_id": created.id, "updated_keys": list(updates.keys())},
        reason=reason or f"Created {scope} rule profile v{created.version}.",
    )
    db.commit()
    db.refresh(created)
    return created


def classify_ai_error(error: Exception | str) -> tuple[str, str]:
    """Classify live Jev / Gemini failures into structured (ai_status, error_code) without masking billing/402 errors."""
    msg = str(error or "")
    low = msg.lower()
    if "402" in low or "payment required" in low or "out of credit" in low or "credit" in low:
        return "payment_required", "jev_payment_required"
    if "429" in low or "rate limit" in low or "too many requests" in low:
        return "degraded", "provider_rate_limited"
    if "401" in low or "403" in low or "unauthorized" in low or "invalid api key" in low:
        return "failed", "provider_auth_failed"
    if "400" in low or "invalid_request" in low:
        return "degraded", "provider_bad_request"
    return "failed", "provider_error"


def configured_ai_diagnostics() -> dict[str, Any]:
    """Report honest runtime AI provider readiness (never fabricates live connectivity)."""
    if settings.ai_mock:
        return {
            "ai_mock": True,
            "jev_configured": False,
            "gemini_configured": False,
            "summary_status": "disabled_mock",
            "message": "AI_MOCK=true is enabled; live Jev/Gemini calls are disabled.",
        }
    jev_ok = bool(settings.typesafe_api_key)
    gem_ok = bool(settings.gemini_api_key)
    if not jev_ok and not gem_ok:
        status = "unconfigured"
    elif jev_ok and gem_ok:
        status = "configured"
    else:
        status = "partial"
    return {
        "ai_mock": False,
        "jev_configured": jev_ok,
        "gemini_configured": gem_ok,
        "jev_model": settings.jev_model if jev_ok else None,
        "gemini_model": (settings.gemini_page_model or settings.gemini_model) if gem_ok else None,
        "summary_status": status,
        "message": "Ready for live execution" if status == "configured" else "Check provider API keys or credits.",
    }


def upsert_ai_provider_issue(
    db: Session,
    *,
    project_id: str,
    document_id: str | None,
    page_id: str | None,
    error_code: str,
    detail: str,
) -> RoofReviewIssue:
    """Create or update an open review issue when live AI (e.g. Jev 402) blocks/degrades document understanding."""
    existing = (
        db.query(RoofReviewIssue)
        .filter(
            RoofReviewIssue.project_id == project_id,
            RoofReviewIssue.document_id == document_id,
            RoofReviewIssue.issue_type == "ai_provider_error",
            RoofReviewIssue.status == "open",
        )
        .first()
    )
    severity = "blocking" if error_code in ("jev_payment_required", "provider_auth_failed") else "warning"
    if existing:
        existing.description = detail[:1000]
        existing.source_evidence = {"error_code": error_code}
        existing.severity = severity
        return existing

    issue = RoofReviewIssue(
        project_id=project_id,
        document_id=document_id,
        page_id=page_id,
        issue_type="ai_provider_error",
        severity=severity,
        status="open",
        title=f"AI Provider Error ({error_code})",
        description=detail[:1000],
        required_action="Resolve provider billing/API key or retry classification with deterministic rules / manual override.",
        source_evidence={"error_code": error_code},
    )
    db.add(issue)
    return issue


PHASE1_ROLLBACK_STATEMENTS: list[str] = [
    "DROP TABLE IF EXISTS roof_audit_events CASCADE",
    "DROP TABLE IF EXISTS roof_review_issues CASCADE",
    "DROP TABLE IF EXISTS roof_calculation_results CASCADE",
    "DROP TABLE IF EXISTS roof_material_layers CASCADE",
    "DROP TABLE IF EXISTS roof_assemblies CASCADE",
    "DROP TABLE IF EXISTS roof_products CASCADE",
    "DROP TABLE IF EXISTS roof_rule_profiles CASCADE",
    "DROP TABLE IF EXISTS roof_levels CASCADE",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS approved_at",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS approved_by",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS approval_status",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS rule_version",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS parapet_height_ft",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS edge_role",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS scope",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS assembly_id",
    "ALTER TABLE roof_takeoff_items DROP COLUMN IF EXISTS level_id",
    "ALTER TABLE roof_conditions DROP COLUMN IF EXISTS parapet_height_ft",
    "ALTER TABLE roof_conditions DROP COLUMN IF EXISTS edge_role",
    "ALTER TABLE roof_conditions DROP COLUMN IF EXISTS scope",
    "ALTER TABLE roof_conditions DROP COLUMN IF EXISTS roof_system",
    "ALTER TABLE roof_conditions DROP COLUMN IF EXISTS assembly_id",
    "ALTER TABLE roof_conditions DROP COLUMN IF EXISTS level_id",
    "ALTER TABLE roof_processing_jobs DROP COLUMN IF EXISTS error_code",
    "ALTER TABLE roof_document_pages DROP COLUMN IF EXISTS superseded_by_page_id",
    "ALTER TABLE roof_document_pages DROP COLUMN IF EXISTS is_superseded",
    "ALTER TABLE roof_document_pages DROP COLUMN IF EXISTS roof_system",
    "ALTER TABLE roof_documents DROP COLUMN IF EXISTS ai_error",
    "ALTER TABLE roof_documents DROP COLUMN IF EXISTS ai_status",
]
