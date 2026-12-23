"""Roofing Condition Types, Complete Pitch Registry, [CONFIRM] Rules, and Audit Helpers.

Strict policy:
- Zero fabricated automatic waste percentages (such as 10% or 5%): unconfirmed waste stays Pending.
- Zero invented construction rules: unconfirmed rules start as `pending_confirmation` with `value=None`.
- Pitch list retains all standard presets and adds 1:12, 7:12, 9:12, 11:12.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.trades.roofing.models import RoofingAuditEvent, RoofingRuleProfile

# Complete pitch options (includes required 1:12, 7:12, 9:12, 11:12 and low-slope / steep presets)
ROOF_PITCH_OPTIONS: list[str] = [
    "0:12",
    "1/4\" / ft",
    "1/2\" / ft",
    "1:12",
    "2:12",
    "3:12",
    "4:12",
    "5:12",
    "6:12",
    "7:12",
    "8:12",
    "9:12",
    "10:12",
    "11:12",
    "12:12",
]

ROOF_SCOPES: tuple[str, ...] = ("new", "demo", "existing_to_remain")

# Served dynamically at `/trades/roofing/condition-types` so frontend never hard-codes condition types.
CONDITION_TYPES: tuple[dict[str, Any], ...] = (
    # Area / Surface planes
    {"key": "membrane_field", "label": "Flat Roof Membrane Field", "kind": "area", "unit": "SF", "color": "#eab308",
     "roof_system": "flat", "hint": "Flat/low-slope TPO/EPDM/PVC field membrane area (separate from parapet upturns)."},
    {"key": "pitched_roof_plane", "label": "Pitched Roof Plane", "kind": "area", "unit": "SF", "color": "#38bdf8",
     "roof_system": "pitched", "hint": "Distinct sloped roof plane polygon adjusted by actual sheet/plane pitch."},
    {"key": "insulation", "label": "Roof Insulation", "kind": "area", "unit": "SF", "color": "#06b6d4",
     "roof_system": "flat", "hint": "Polyiso or rigid insulation board area."},
    {"key": "tapered_insulation", "label": "Tapered Insulation", "kind": "area", "unit": "SF", "color": "#0891b2",
     "roof_system": "flat", "hint": "Tapered insulation / crickets (Pending without verified layout or approved method)."},
    {"key": "cover_board", "label": "Cover Board", "kind": "area", "unit": "SF", "color": "#64748b",
     "roof_system": "flat", "hint": "Gypsum / high-density cover board layer."},
    {"key": "vapor_barrier", "label": "Vapor Barrier", "kind": "area", "unit": "SF", "color": "#475569",
     "roof_system": "flat", "hint": "Vapor retarder / barrier (Pending until vapor_barrier_unit confirmed)."},
    {"key": "underlayment", "label": "Underlayment", "kind": "area", "unit": "SF", "color": "#8b5cf6",
     "roof_system": "pitched", "hint": "Synthetic or felt roofing underlayment."},
    {"key": "soffit", "label": "Soffit", "kind": "linear", "unit": "SF", "color": "#14b8a6",
     "roof_system": "pitched", "hint": "Trace overhang eave length; area = length x overhang width (SF)."},
    {"key": "tear_off", "label": "Tear-Off / Demolition", "kind": "area", "unit": "SF", "color": "#ef4444",
     "default_scope": "demo", "hint": "Existing roof area scheduled for tear-off and disposal."},
    {"key": "existing_to_remain", "label": "Existing to Remain (Roof Area)", "kind": "area", "unit": "SF", "color": "#6b7280",
     "default_scope": "existing_to_remain", "hint": "Existing roof area to remain untouched (excluded from new material ordering)."},

    # Linear edge, flashing & Ice & Water Shield conditions
    {"key": "ridge", "label": "Ridge", "kind": "linear", "unit": "LF", "color": "#f97316",
     "edge_role": "ridge", "roof_system": "pitched", "hint": "Horizontal ridge peak run (no pitch elongation factor)."},
    {"key": "hip", "label": "Hip", "kind": "linear", "unit": "LF", "color": "#fb923c",
     "edge_role": "hip", "roof_system": "pitched", "hint": "Diagonal sloped hip run: length * sqrt(1 + (rise/12)^2 / 2)."},
    {"key": "valley", "label": "Valley", "kind": "linear", "unit": "LF", "color": "#a855f7",
     "edge_role": "valley", "roof_system": "pitched", "hint": "Interior valley run adjusted for 3D valley slope geometry."},
    {"key": "eave", "label": "Eave", "kind": "linear", "unit": "LF", "color": "#22c55e",
     "edge_role": "eave", "roof_system": "pitched", "hint": "Horizontal lower eave edge (no pitch elongation factor)."},
    {"key": "rake", "label": "Rake", "kind": "linear", "unit": "LF", "color": "#84cc16",
     "edge_role": "rake", "roof_system": "pitched", "hint": "Sloped gable rake edge adjusted by roof pitch slope factor."},
    {"key": "rake_board", "label": "Rake Board", "kind": "linear", "unit": "LF", "color": "#65a30d",
     "edge_role": "rake_board", "roof_system": "pitched", "hint": "Rake trim / sub-fascia (governed by rake_board_rule)."},
    {"key": "ice_water_shield", "label": "Ice & Water Shield", "kind": "linear", "unit": "SF", "color": "#0ea5e9",
     "edge_role": "eave", "roof_system": "pitched", "hint": "Trace eaves/valleys; SF = length x confirmed shield width."},
    {"key": "parapet", "label": "Parapet Wall & Upturn", "kind": "linear", "unit": "LF", "color": "#10b981",
     "edge_role": "parapet", "roof_system": "flat", "hint": "Parapet perimeter LF plus traceable parapet membrane upturn + return SF."},
    {"key": "coping", "label": "Metal Coping", "kind": "linear", "unit": "LF", "color": "#34d399",
     "edge_role": "coping", "roof_system": "flat", "hint": "Parapet metal coping cap flashing."},
    {"key": "counter_flashing", "label": "Counter Flashing", "kind": "linear", "unit": "LF", "color": "#2dd4bf",
     "edge_role": "counter_flashing", "hint": "Counterflashing / reglet flashing at walls and curbs."},
    {"key": "flashing", "label": "Base / Wall Flashing", "kind": "linear", "unit": "LF", "color": "#059669",
     "edge_role": "flashing", "hint": "Roof-wall base flashing, termination bar, or curb flashing."},
    {"key": "drip_edge", "label": "Drip Edge", "kind": "linear", "unit": "LF", "color": "#16a34a",
     "edge_role": "drip_edge", "hint": "Perimeter metal drip edge along eaves and rakes."},
    {"key": "gutter", "label": "Gutter", "kind": "linear", "unit": "LF", "color": "#0284c7",
     "edge_role": "gutter", "hint": "Roof eave gutter run."},
    {"key": "fascia", "label": "Fascia", "kind": "linear", "unit": "LF", "color": "#2563eb",
     "edge_role": "fascia", "hint": "Perimeter fascia board / metal fascia."},
    {"key": "starter", "label": "Starter Strip", "kind": "linear", "unit": "LF", "color": "#d97706",
     "edge_role": "starter", "roof_system": "pitched", "hint": "Starter strip course along eaves/rakes."},

    # Count & Vertical / Penetration items
    {"key": "downspout", "label": "Downspout", "kind": "count", "unit": "LF", "color": "#3b82f6",
     "hint": "Click each downspout location; total LF = height x count."},
    {"key": "roof_drain", "label": "Roof Drain", "kind": "count", "unit": "EA", "color": "#ef4444",
     "hint": "Primary interior roof drain assembly."},
    {"key": "overflow_drain", "label": "Overflow Drain", "kind": "count", "unit": "EA", "color": "#f43f5e",
     "hint": "Secondary / emergency overflow roof drain."},
    {"key": "scupper", "label": "Scupper", "kind": "count", "unit": "EA", "color": "#fb7185",
     "hint": "Parapet wall scupper or collector head."},
    {"key": "stack", "label": "Stack / Vent", "kind": "count", "unit": "EA", "color": "#f59e0b",
     "hint": "Plumbing vent stack / boot (unit governed by stack_definition_unit)."},
    {"key": "skylight", "label": "Skylight / Hatch", "kind": "count", "unit": "EA", "color": "#ec4899",
     "hint": "Skylight or roof access hatch unit."},
    {"key": "hvac_curb", "label": "HVAC Curb / RTU", "kind": "count", "unit": "EA", "color": "#d946ef",
     "hint": "Rooftop mechanical unit or equipment curb."},
    {"key": "penetration", "label": "Roof Penetration", "kind": "count", "unit": "EA", "color": "#e11d48",
     "hint": "Miscellaneous pitch pocket, conduit, or roof penetration."},
    {"key": "crush_under_ac", "label": "Crush Under AC (Pending Rule)", "kind": "count", "unit": "PENDING", "color": "#9ca3af",
     "pending_rule": "crush_under_ac_product_unit",
     "hint": "Unconfirmed terminology: stays Pending until estimator confirms product & unit."},
)

CONDITION_TYPE_MAP: dict[str, dict[str, Any]] = {c["key"]: c for c in CONDITION_TYPES}

CONFIRM_RULE_DEFINITIONS: list[dict[str, Any]] = [
    {"key": "stack_definition_unit", "label": "Stack definition & unit", "category": "terminology",
     "description": "Exact estimator definition and takeoff unit (EA, LF, pipe boot) for 'stack'.",
     "allowed_units": ["EA", "LF"]},
    {"key": "rake_board_rule", "label": "Rake board terminology & measurement", "category": "pitched_roof",
     "description": "Measurement convention (horizontal plan vs sloped rake LF, trim vs sub-fascia) for 'rake board'.",
     "allowed_units": ["LF", "EA"]},
    {"key": "counter_flashing_mapping", "label": "Counter vs counter flashing mapping", "category": "terminology",
     "description": "Mapping between shorthand 'counter' and 'counter flashing' / reglet flashing & unit.",
     "allowed_units": ["LF", "EA"]},
    {"key": "gate_strip_product", "label": "Gate strip actual product & terminology", "category": "terminology",
     "description": "Actual roofing product and unit meant by 'gate strip'.",
     "allowed_units": ["LF", "ROLL", "EA"]},
    {"key": "metal_coping_terminology", "label": "Metal coping terminology & sizing", "category": "flat_roof",
     "description": "Cap flashing / parapet coping width, return rules, and LF vs EA convention.",
     "allowed_units": ["LF", "EA"]},
    {"key": "crush_under_ac_product_unit", "label": "Crush under AC product & unit", "category": "flat_roof",
     "description": "Exact sacrificial pad / protection mat / blocking product & unit meant by 'crush under AC'.",
     "allowed_units": ["EA", "SF", "LF"]},
    {"key": "soffit_unit", "label": "Soffit unit & default overhang width", "category": "pitched_roof",
     "description": "Soffit billing unit (SF = length * overhang_width or LF) and standard overhang width when omitted.",
     "allowed_units": ["SF", "LF", "FT"]},
    {"key": "downspout_default_height", "label": "Downspout default drop height", "category": "accessories",
     "description": "Confirmed building eave-to-grade drop height (FT) when not set per item or RoofLevel.",
     "allowed_units": ["FT"]},
    {"key": "vapor_barrier_unit", "label": "Vapor barrier unit", "category": "flat_roof",
     "description": "Takeoff & order unit (SF, SQ, or ROLL with lap allowance) for vapor barrier.",
     "allowed_units": ["SF", "SQ", "ROLL"]},
    {"key": "ice_water_shield_width", "label": "Ice & Water Shield course width (inches)", "category": "pitched_roof",
     "description": "Confirmed course width in inches (e.g. 6, 18, 36 in) applied to eaves/valleys/penetrations.",
     "allowed_units": ["IN", "FT"]},
    {"key": "material_waste_percentages", "label": "Waste percentage per material (%)", "category": "materials",
     "description": "Confirmed waste % (per category dict or global %); zero automatic default until confirmed.",
     "allowed_units": ["%"]},
    {"key": "hip_valley_nonstandard_factor", "label": "Hip/valley non-standard geometry policy", "category": "pitched_roof",
     "description": "Policy for unequal adjacent pitches at hip/valley intersections.",
     "allowed_units": ["factor", "policy"]},
    {"key": "opening_deduction_threshold", "label": "Opening deduction threshold (SF)", "category": "calculation",
     "description": "Minimum cutout/opening area (SF) deducted from gross roof plane area.",
     "allowed_units": ["SF"]},
    {"key": "parapet_membrane_upturn_return", "label": "Parapet membrane upturn return allowance", "category": "flat_roof",
     "description": "Confirmed top-of-wall return wrap (FT or IN) added to parapet wall height for membrane SF.",
     "allowed_units": ["FT", "IN"]},
    {"key": "tapered_insulation_method", "label": "Tapered insulation calculation method", "category": "flat_roof",
     "description": "Approved method (supplier layout import vs average-thickness BF) for tapered iso & crickets.",
     "allowed_units": ["BF", "SF", "LAYOUT"]},
    {"key": "steep_roof_labor_adjustments", "label": "Steep roof labor adjustments", "category": "pitched_roof",
     "description": "Steep slope threshold tiers (e.g. >= 7:12) and labor adjustment policy.",
     "allowed_units": ["pitch"]},
    {"key": "tear_off_layers_disposal", "label": "Tear-off layers & disposal rules", "category": "demolition",
     "description": "Existing roof layer multiplier and disposal unit rules.",
     "allowed_units": ["SQ", "EA", "TON"]},
]

CONFIRM_RULE_KEYS = {item["key"] for item in CONFIRM_RULE_DEFINITIONS}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def default_pending_rules() -> dict[str, dict[str, Any]]:
    """Build unconfirmed rules dictionary: zero invented defaults; every [CONFIRM] item starts pending."""
    return {
        item["key"]: {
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
        for item in CONFIRM_RULE_DEFINITIONS
    }


def merge_rules_with_definitions(existing: dict | None) -> dict[str, dict[str, Any]]:
    """Ensure every registry rule key is present without overwriting estimator confirmations."""
    base = default_pending_rules()
    if not existing:
        return base
    for key, row in existing.items():
        if key not in base or not isinstance(row, dict):
            continue
        merged = dict(base[key])
        merged.update({
            "status": row.get("status") or "pending_confirmation",
            "value": row.get("value"),
            "unit": row.get("unit"),
            "confirmed_by": row.get("confirmed_by"),
            "confirmed_at": row.get("confirmed_at"),
            "note": row.get("note") or "",
        })
        base[key] = merged
    return base


def count_pending_confirmations(rules: dict | None) -> int:
    merged = merge_rules_with_definitions(rules)
    return sum(1 for v in merged.values() if v.get("status") != "confirmed")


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
) -> RoofingAuditEvent:
    ev = RoofingAuditEvent(
        project_id=project_id,
        org_id=org_id,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor_email=actor_email,
        before_state=before_state,
        after_state=after_state,
        reason=(reason or "")[:1000],
    )
    db.add(ev)
    return ev


def ensure_company_rule_profile(db: Session, org_id: str, *, actor_email: str = "system") -> RoofingRuleProfile:
    active = (
        db.query(RoofingRuleProfile)
        .filter(
            RoofingRuleProfile.org_id == org_id,
            RoofingRuleProfile.scope == "company",
            RoofingRuleProfile.is_active.is_(True),
        )
        .order_by(RoofingRuleProfile.version.desc())
        .first()
    )
    if active:
        merged = merge_rules_with_definitions(active.rules)
        if merged != (active.rules or {}):
            active.rules = merged
            db.flush()
        return active

    profile = RoofingRuleProfile(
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
    return profile


def get_effective_project_rule_profile(
    db: Session,
    *,
    org_id: str,
    project_id: str,
    actor_email: str = "system",
) -> RoofingRuleProfile:
    proj_profile = (
        db.query(RoofingRuleProfile)
        .filter(
            RoofingRuleProfile.project_id == project_id,
            RoofingRuleProfile.scope == "project",
            RoofingRuleProfile.is_active.is_(True),
        )
        .order_by(RoofingRuleProfile.version.desc())
        .first()
    )
    if proj_profile:
        merged = merge_rules_with_definitions(proj_profile.rules)
        if merged != (proj_profile.rules or {}):
            proj_profile.rules = merged
            db.flush()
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
) -> RoofingRuleProfile:
    """Create a new immutable version of company/project rules without mutating older snapshots."""
    if scope == "project" and not project_id:
        raise ValueError("project_id is required for project rule scope")

    q = db.query(RoofingRuleProfile).filter(RoofingRuleProfile.org_id == org_id, RoofingRuleProfile.scope == scope)
    if project_id:
        q = q.filter(RoofingRuleProfile.project_id == project_id)
    prev = q.order_by(RoofingRuleProfile.version.desc()).first()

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
        next_rules = merge_rules_with_definitions(deepcopy(prev.rules))
        next_version = prev.version + 1
        parent_id = prev.id
        prev.is_active = False

    now_iso = _now().isoformat()
    changed_keys: list[str] = []
    for key, patch in updates.items():
        if key not in CONFIRM_RULE_KEYS:
            raise ValueError(f"Unknown Roofing rule key: {key}")
        entry = dict(next_rules[key])
        if "value" in patch:
            entry["value"] = patch["value"]
        if "unit" in patch and patch["unit"] is not None:
            entry["unit"] = patch["unit"]
        if "note" in patch and patch["note"] is not None:
            entry["note"] = str(patch["note"])[:500]
        if patch.get("confirm") or patch.get("status") == "confirmed":
            if entry["value"] is None or entry["value"] == "":
                raise ValueError(f"Rule '{key}' requires an explicit value before confirmation.")
            entry["status"] = "confirmed"
            entry["confirmed_by"] = actor_email
            entry["confirmed_at"] = now_iso
        elif patch.get("status") in ("pending_confirmation", "rejected"):
            entry["status"] = patch["status"]
            if patch["status"] == "rejected":
                entry["value"] = None
            entry["confirmed_by"] = None
            entry["confirmed_at"] = None
        next_rules[key] = entry
        changed_keys.append(key)

    new_profile = RoofingRuleProfile(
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
    db.add(new_profile)
    db.flush()
    record_audit_event(
        db,
        org_id=org_id,
        project_id=project_id,
        entity_type="rule_profile",
        entity_id=new_profile.id,
        action="version_created",
        actor_email=actor_email,
        before_state={"version": prev.version if prev else 0, "id": prev.id if prev else None},
        after_state={"version": new_profile.version, "changed_keys": changed_keys},
        reason=reason or f"Updated rules ({', '.join(changed_keys)})",
    )
    return new_profile


def classify_ai_error(exc: Exception | str) -> tuple[str, str]:
    """Map an AI provider exception/message honestly into `(ai_status, error_code)`."""
    msg = str(exc or "").strip()
    low = msg.lower()
    if "402" in low or "out of credit" in low or "payment required" in low:
        return "payment_required", "jev_payment_required" if "jev" in low else "payment_required"
    if "401" in low or "403" in low or "api key" in low or "unauthorized" in low:
        return "auth_error", "auth_error"
    if "429" in low or "rate limit" in low:
        return "rate_limited", "rate_limited"
    if "timeout" in low or "timed out" in low or isinstance(exc, TimeoutError):
        return "timeout", "timeout"
    return "error", "provider_error"


def configured_ai_diagnostics() -> dict[str, Any]:
    return {
        "ai_mock": bool(settings.ai_mock),
        "jev_configured": bool((settings.typesafe_api_key or "").strip()),
        "jev_model": settings.jev_model,
        "gemini_configured": bool((settings.gemini_api_key or "").strip()),
        "gemini_model": settings.gemini_page_model or settings.gemini_model,
    }
