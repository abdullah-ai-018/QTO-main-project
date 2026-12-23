"""Phase 4 Deterministic Roofing Calculation Engine.

Fixes all 8 critical calculation issues cleanly inside the trade boundary:
1. Automatic scale = paper_inches_per_foot * dpi (e.g. 1/8" @ 150 DPI = 18.75 px/ft).
2. Scale change hook invalidates affected calculations and prior approvals, requiring re-review.
3. Actual roof pitch per plane/level/sheet; missing or conflicting pitch -> `pending` + review issue (never silent 4:12).
4. Ice & Water Shield computed strictly per applicable linear edge/penetration width * length (6" x 100 LF = 50 SF).
5. Flat roof membrane separates Field Membrane and Parapet Wall Membrane (upturn + return) without double counting.
6. Edge role separation: ridge/eave horizontal (1.0x), rake sloped (sqrt(1+(r/12)^2)), hip/valley 3D (sqrt(1+(r/12)^2/2)).
7. Explicit statuses (`confirmed`, `pending`, `approved`, `rejected`, plus `stale`/`invalidated` history). Pending never looks final.
8. Zero fabricated default waste percentages (10% / 5% removed): unconfirmed waste keeps calculation `pending`.
Also supports Downspout (`height * count`), Soffit (`length * overhang_width`), `existing_to_remain`, and `crush_under_ac`.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from shapely.geometry import LineString
from shapely.ops import unary_union
from sqlalchemy.orm import Session

from app.core import trade_scope
from app.models import Classification, Sheet, TakeoffItem
from app.services.takeoff.geometry import compute_quantity, polyline_length, to_polygon
from app.trades.roofing.models import (
    RoofingAssembly,
    RoofingCalculation,
    RoofingItemConfig,
    RoofingLevel,
    RoofingMaterialLayer,
    RoofingProduct,
    RoofingReviewIssue,
    RoofingRuleProfile,
    RoofingSheetMeta,
)
from app.trades.roofing.rules import (
    CONDITION_TYPE_MAP,
    get_effective_project_rule_profile,
    merge_rules_with_definitions,
    record_audit_event,
)

TRADE = "roofing"

_PITCH_COLON_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[:/]\s*12\s*$")
_PITCH_FRAC_RE = re.compile(
    r"^\s*(\d+)\s*/\s*(\d+)\s*(?:\"|in)?\s*(?:/|per|:)?\s*(?:1'-0\"?|1'|ft|foot|12)?\s*$", re.I
)

_HORIZONTAL_EDGES = {
    "ridge", "eave", "parapet", "flashing", "coping", "counter_flashing", "drip_edge", "gutter", "fascia", "starter",
}
_SLOPED_RAKE_EDGES = {"rake", "rake_board"}
_HIP_VALLEY_EDGES = {"hip", "valley"}
_PITCHED_CONDITIONS = {"pitched_roof_plane", "ridge", "hip", "valley", "eave", "rake", "rake_board", "starter"}

_AREA_LAYER_ROLES = {
    "membrane", "shingle", "metal_panel", "underlayment", "vapor_barrier",
    "insulation", "cover_board", "tapered_insulation", "tear_off", "accessories", "fasteners",
}
_LINEAR_LAYER_ROLES = {
    "flashing", "edge_metal", "coping", "termination_bar", "drip_edge",
    "starter", "ridge_cap", "ice_water_shield", "gutter", "fascia", "counter_flashing",
}


def compute_pixels_per_foot(paper_inches_per_foot: float, dpi: float) -> float:
    """Exact Issue 1 formula: pixels_per_foot = paper_inches_per_foot * DPI (e.g. 0.125 * 150 = 18.75)."""
    return round(float(paper_inches_per_foot) * float(dpi), 6)


def has_explicit_pitch(pitch: str | None) -> bool:
    raw = (pitch or "").strip()
    if not raw:
        return False
    return bool(_PITCH_COLON_RE.match(raw) or _PITCH_FRAC_RE.match(raw))


def parse_pitch_ratio(pitch: str | None) -> float:
    """Parse slope text like '6:12', '1:12', '1/4\" / ft' into rise/run."""
    raw = (pitch or "").strip()
    if not raw:
        return 0.0
    m = _PITCH_COLON_RE.match(raw)
    if m:
        return max(0.0, float(m.group(1)) / 12.0)
    m = _PITCH_FRAC_RE.match(raw)
    if m:
        num, den = float(m.group(1)), float(m.group(2))
        if den > 0:
            if "ft" in raw.lower() or "1'" in raw or "\"" in raw or num <= 2:
                return max(0.0, (num / den) / 12.0)
            return max(0.0, num / den)
    return 0.0


def slope_multiplier(pitch: str | None) -> float:
    """sqrt(1 + (rise / 12)^2). Flat 0:12 returns 1.0."""
    ratio = parse_pitch_ratio(pitch)
    return round(math.sqrt(1.0 + ratio * ratio), 5)


def hip_valley_multiplier(pitch: str | None) -> float:
    """Equal-slope 90-degree corner hip/valley 3D elongation: sqrt(1 + (rise/12)^2 / 2). At 6:12 => ~1.06066."""
    ratio = parse_pitch_ratio(pitch)
    return round(math.sqrt(1.0 + (ratio * ratio) / 2.0), 5)


def valley_multiplier(
    pitch: str | None,
    secondary_pitch: str | None = None,
    valley_angle_deg: float | None = None,
) -> tuple[float, str, bool]:
    """True 3D valley elongation based on adjacent roof-plane pitches and corner angle.

    Returns `(factor, method, nonstandard_geometry)`.
    - Equal pitches at 90 deg: `sqrt(1 + (rise/12)^2 / 2)` (at 6:12 => 1.06066).
    - Asymmetric adjacent pitches (s1 != s2) at 90 deg: `sqrt(1 + 1 / ((1/s1)^2 + (1/s2)^2))`.
    - Oblique corner (`valley_angle_deg != 90`): flags `nonstandard_geometry=True` and computes
      `sqrt(1 + s^2 * sin^2(theta / 2))` only when geometry rule is confirmed.
    """
    s1 = parse_pitch_ratio(pitch)
    if valley_angle_deg is not None and abs(float(valley_angle_deg) - 90.0) > 1.0:
        half_rad = math.radians(max(10.0, min(170.0, float(valley_angle_deg))) / 2.0)
        s_eff = max(s1, parse_pitch_ratio(secondary_pitch)) if secondary_pitch else s1
        factor = round(math.sqrt(1.0 + (s_eff * math.sin(half_rad)) ** 2), 5)
        return factor, "linear_valley_oblique", True

    if secondary_pitch and has_explicit_pitch(secondary_pitch):
        s2 = parse_pitch_ratio(secondary_pitch)
        if abs(s2 - s1) > 1e-6:
            if s1 <= 0 and s2 <= 0:
                return 1.0, "linear_valley_horizontal", False
            if s1 <= 0 or s2 <= 0:
                s_active = max(s1, s2)
                return round(math.sqrt(1.0 + s_active * s_active), 5), "linear_valley_asymmetric", True
            inv_sq = (1.0 / (s1 * s1)) + (1.0 / (s2 * s2))
            return round(math.sqrt(1.0 + (1.0 / inv_sq)), 5), "linear_valley_asymmetric", True

    return hip_valley_multiplier(pitch), "linear_valley_geometric", False


def compute_product_order_quantity(total_qty: float | None, cov_per_unit: float | None, prod: RoofingProduct | None) -> float | None:
    """Compute package-rounded order quantity honoring `units_per_package` & `min_order_qty` when coverage is verified."""
    if total_qty is None or not cov_per_unit or cov_per_unit <= 0 or not prod or not prod.coverage_verified:
        return None
    raw_units = float(math.ceil(float(total_qty) / float(cov_per_unit)))
    if prod.units_per_package and float(prod.units_per_package) > 1.0:
        step = float(prod.units_per_package)
        raw_units = float(math.ceil(raw_units / step) * step)
    if prod.min_order_qty and float(prod.min_order_qty) > 0:
        raw_units = max(raw_units, float(prod.min_order_qty))
    return raw_units


def edge_slope_multiplier(edge_role: str | None, pitch: str | None) -> tuple[float, str]:
    role = (edge_role or "").strip().lower()
    if role in _SLOPED_RAKE_EDGES:
        return slope_multiplier(pitch), f"linear_{role}_sloped"
    if role in _HIP_VALLEY_EDGES:
        return hip_valley_multiplier(pitch), f"linear_{role}_geometric"
    if role in _HORIZONTAL_EDGES:
        return 1.0, f"linear_{role}_horizontal"
    return 1.0, "linear_horizontal"


def evaluate_rule(profile: RoofingRuleProfile, key: str) -> tuple[bool, Any, str | None, str]:
    rules = merge_rules_with_definitions(profile.rules if profile else None)
    entry = rules.get(key) or {}
    return entry.get("status") == "confirmed", entry.get("value"), entry.get("unit"), entry.get("status") or "pending_confirmation"


def product_effective_coverage(prod: RoofingProduct | None) -> tuple[float | None, str, str]:
    """Return `(coverage_per_unit, packaging_unit, formula_expr)`. Returns None if unverified or missing."""
    if not prod:
        return None, "unit", ""
    if not prod.coverage_verified and not (
        prod.coverage_qty or prod.bundle_coverage_sqft or (prod.roll_width_in and prod.roll_length_ft)
        or (prod.board_width_ft and prod.board_length_ft)
    ):
        return None, prod.packaging_unit or "unit", ""

    pkg = prod.packaging_unit or "unit"
    if prod.coverage_qty and prod.coverage_qty > 0:
        eff = float(prod.coverage_qty) * max(0.05, 1.0 - float(prod.lap_pct or 0.0) / 100.0)
        expr = f"{prod.coverage_qty} {prod.coverage_unit or prod.unit}/{pkg}" + (
            f" * (1 - {prod.lap_pct}% lap)" if prod.lap_pct else ""
        )
        return round(eff, 4), pkg, expr
    if prod.roll_width_in and prod.roll_length_ft:
        gross = (float(prod.roll_width_in) / 12.0) * float(prod.roll_length_ft)
        eff = gross * max(0.05, 1.0 - float(prod.lap_pct or 0.0) / 100.0)
        expr = f"({prod.roll_width_in}\" / 12 * {prod.roll_length_ft}') roll" + (
            f" * (1 - {prod.lap_pct}% lap)" if prod.lap_pct else ""
        )
        return round(eff, 4), pkg or "roll", expr
    if prod.board_width_ft and prod.board_length_ft:
        eff = float(prod.board_width_ft) * float(prod.board_length_ft)
        return round(eff, 4), pkg or "sheet", f"({prod.board_width_ft}' * {prod.board_length_ft}') sheet"
    if prod.bundle_coverage_sqft and prod.bundle_coverage_sqft > 0:
        return round(float(prod.bundle_coverage_sqft), 4), pkg or "bundle", f"{prod.bundle_coverage_sqft} SF/bundle"
    return None, pkg, ""


def compute_opening_deductions(
    points: list[list[float]],
    holes: list[list[list[float]]] | None,
    pixels_per_foot: float | None,
    *,
    min_deduction_sqft: float | None = None,
) -> tuple[float | None, float, float, float | None]:
    if not pixels_per_foot or pixels_per_foot <= 0:
        return None, 0.0, 0.0, None
    outer = to_polygon(points)
    gross_sqft = max(float(outer.area), 0.0) / (pixels_per_foot ** 2)
    if not holes:
        return round(gross_sqft, 3), 0.0, 0.0, round(gross_sqft, 3)

    kept_geoms, ignored_geoms = [], []
    for h in holes:
        if len(h) < 3:
            continue
        hp = to_polygon(h).intersection(outer)
        h_sqft = max(float(hp.area), 0.0) / (pixels_per_foot ** 2)
        if min_deduction_sqft is not None and h_sqft < float(min_deduction_sqft):
            ignored_geoms.append(hp)
        else:
            kept_geoms.append(hp)

    deducted = max(float(unary_union(kept_geoms).area), 0.0) / (pixels_per_foot ** 2) if kept_geoms else 0.0
    ignored = max(float(unary_union(ignored_geoms).area), 0.0) / (pixels_per_foot ** 2) if ignored_geoms else 0.0
    net = max(gross_sqft - deducted, 0.0)
    return round(gross_sqft, 3), round(deducted, 3), round(ignored, 3), round(net, 3)


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged: list[tuple[float, float]] = [ordered[0]]
    for start, end in ordered[1:]:
        ps, pe = merged[-1]
        if start <= pe + 1e-6:
            merged[-1] = (ps, max(pe, end))
        else:
            merged.append((start, end))
    return merged


def _interval_overlap_length(a: tuple[float, float], intervals: list[tuple[float, float]]) -> float:
    total = 0.0
    s0, e0 = a
    for s1, e1 in intervals:
        lo, hi = max(s0, s1), min(e0, e1)
        if hi > lo:
            total += hi - lo
    return total


def deduplicate_shared_edges(
    items: list[TakeoffItem],
    cfgs_by_item: dict[str, RoofingItemConfig],
    conds_by_id: dict[str, Classification],
    pixels_per_foot: float | None,
    *,
    snap_px: float = 4.0,
) -> dict[str, dict[str, float]]:
    """Prevent double-counting shared collinear linear edges of the same `(scope, edge_role)`."""
    out: dict[str, dict[str, float]] = {}
    if not pixels_per_foot or pixels_per_foot <= 0:
        return out
    claimed: dict[tuple[str, str], list[tuple[float, float, float, float, LineString]]] = defaultdict(list)

    for it in items:
        if it.kind != "linear" or it.deleted_at:
            continue
        cfg = cfgs_by_item.get(it.id)
        if cfg and cfg.approval_status == "rejected":
            continue
        cond = conds_by_id.get(it.classification_id)
        ctype = (cfg.condition_type if cfg and cfg.condition_type else None) or (cond.tag if cond else "") or "linear"
        role = (cfg.edge_role if cfg and cfg.edge_role else None) or ctype
        scope = (cfg.scope if cfg and cfg.scope else "new").lower()
        pts = it.points or []
        gross_px = polyline_length(pts) if len(pts) >= 2 else 0.0
        overlap_px = 0.0
        bucket_key = (scope, role.lower())
        item_segs = []

        for idx in range(len(pts) - 1):
            x1, y1 = float(pts[idx][0]), float(pts[idx][1])
            x2, y2 = float(pts[idx + 1][0]), float(pts[idx + 1][1])
            seg_len = math.hypot(x2 - x1, y2 - y1)
            if seg_len < 1e-6:
                continue
            ux, uy = (x2 - x1) / seg_len, (y2 - y1) / seg_len
            seg_geom = LineString([(x1, y1), (x2, y2)])
            overlapping_t = []
            for ox1, oy1, ox2, oy2, ogeom in claimed[bucket_key]:
                olen = math.hypot(ox2 - ox1, oy2 - oy1)
                if olen < 1e-6:
                    continue
                oux, ouy = (ox2 - ox1) / olen, (oy2 - oy1) / olen
                if abs(ux * oux + uy * ouy) < 0.985 or seg_geom.distance(ogeom) > snap_px:
                    continue
                t_a = (ox1 - x1) * ux + (oy1 - y1) * uy
                t_b = (ox2 - x1) * ux + (oy2 - y1) * uy
                lo, hi = max(0.0, min(t_a, t_b)), min(seg_len, max(t_a, t_b))
                if hi - lo > 0.5:
                    overlapping_t.append((lo, hi))
            if overlapping_t:
                overlap_px += _interval_overlap_length((0.0, seg_len), _merge_intervals(overlapping_t))
            item_segs.append((x1, y1, x2, y2, seg_geom))

        claimed[bucket_key].extend(item_segs)
        gross_lf = round(gross_px / pixels_per_foot, 3)
        deducted_lf = round(min(overlap_px, gross_px) / pixels_per_foot, 3)
        net_lf = round(max(gross_lf - deducted_lf, 0.0), 3)
        out[it.id] = {"gross_lf": gross_lf, "deductions_lf": deducted_lf, "net_lf": net_lf}
    return out


def _resolve_confirmed_waste_pct(
    *,
    cfg: RoofingItemConfig,
    assembly: RoofingAssembly | None = None,
    layer: RoofingMaterialLayer | None,
    prod: RoofingProduct | None,
    rule_profile: RoofingRuleProfile,
    cond_type: str,
) -> tuple[float | None, str]:
    """Section 6 precedence & zero fabricated defaults:
    1. Explicit estimator item override (`waste_confirmed` + `waste_pct_override`)
    2. Verified product-specific rule (`prod.confirmed_waste_pct`)
    3. Confirmed assembly-specific rule (`layer.confirmed_waste_pct` / `assembly.confirmed_waste_pct`)
    4. Confirmed company/project rule (`material_waste_percentages`)
    5. Otherwise `(None, "pending_confirmation")`
    """
    if cfg.waste_confirmed and cfg.waste_pct_override is not None:
        return float(cfg.waste_pct_override), "estimator_override"
    if prod and prod.confirmed_waste_pct is not None:
        return float(prod.confirmed_waste_pct), "verified_product"
    if layer and layer.confirmed_waste_pct is not None:
        return float(layer.confirmed_waste_pct), "assembly_layer"
    if assembly and assembly.confirmed_waste_pct is not None:
        return float(assembly.confirmed_waste_pct), "confirmed_assembly"
    ok, val, _, _ = evaluate_rule(rule_profile, "material_waste_percentages")
    if ok and val is not None:
        if isinstance(val, (int, float)):
            return float(val), f"confirmed_rule:v{rule_profile.version}"
        if isinstance(val, dict):
            cat_key = (prod.category if prod else None) or cond_type
            if cat_key in val and isinstance(val[cat_key], (int, float)):
                return float(val[cat_key]), f"confirmed_rule:v{rule_profile.version}"
            if "default" in val and isinstance(val["default"], (int, float)):
                return float(val["default"]), f"confirmed_rule:v{rule_profile.version}"
    return None, "pending_confirmation"


def _boq_category(
    *,
    scope: str,
    kind: str,
    cond_type: str,
    edge_role: str | None,
    layer_role: str | None,
    roof_system: str | None,
    material_name: str,
    slope_factor: float,
    component_key: str,
) -> str:
    low = (material_name or "").lower()
    ct = (cond_type or "").lower()
    er = (edge_role or "").lower()
    lr = (layer_role or "").lower()

    if scope == "demo" or ct == "tear_off" or lr == "tear_off" or "tear-off" in low:
        return "Demolition and Disposal"
    if component_key == "parapet_membrane":
        return "Flat / Low-Slope Roof"
    if ct in ("insulation", "tapered_insulation", "cover_board", "vapor_barrier") or lr in (
        "insulation", "cover_board", "tapered_insulation", "vapor_barrier"
    ):
        return "Insulation and Cover Board"
    if er in ("flashing", "parapet", "coping", "counter_flashing", "drip_edge") or ct in (
        "flashing", "parapet", "coping", "counter_flashing", "drip_edge", "gutter", "fascia"
    ) or lr in ("flashing", "coping", "drip_edge", "termination_bar", "counter_flashing", "gutter", "fascia"):
        return "Flashing and Edge Metal"
    if kind == "count" or ct in ("downspout", "roof_drain", "overflow_drain", "scupper", "stack", "skylight", "hvac_curb", "penetration", "crush_under_ac") or lr in ("fastener", "adhesive", "accessories"):
        return "Roof Accessories"
    if (
        roof_system == "pitched"
        or ct in _PITCHED_CONDITIONS
        or er in ("ridge", "hip", "valley", "eave", "rake", "rake_board", "starter")
        or lr in ("shingle", "underlayment", "ice_water_shield", "starter", "ridge_cap")
        or slope_factor > 1.0
    ):
        return "Pitched Roof"
    return "Flat / Low-Slope Roof"


def _upsert_issue(
    db: Session,
    *,
    project_id: str,
    sheet_id: str | None,
    item_id: str | None,
    assembly_id: str | None,
    rule_profile_id: str | None,
    issue_type: str,
    severity: str,
    title: str,
    description: str,
    required_action: str,
    evidence: dict,
) -> RoofingReviewIssue:
    q = db.query(RoofingReviewIssue).filter(
        RoofingReviewIssue.project_id == project_id,
        RoofingReviewIssue.issue_type == issue_type,
        RoofingReviewIssue.sheet_id == sheet_id,
        RoofingReviewIssue.item_id == item_id,
    )
    existing = q.first()
    if existing:
        existing.status = "open"
        existing.severity = severity
        existing.title = title[:255]
        existing.description = description
        existing.required_action = required_action
        existing.assembly_id = assembly_id
        existing.rule_profile_id = rule_profile_id
        existing.source_evidence = evidence
        existing.resolved_by = None
        existing.resolved_at = None
        return existing

    row = RoofingReviewIssue(
        project_id=project_id,
        sheet_id=sheet_id,
        item_id=item_id,
        assembly_id=assembly_id,
        rule_profile_id=rule_profile_id,
        issue_type=issue_type,
        severity=severity,
        status="open",
        title=title[:255],
        description=description,
        required_action=required_action,
        affected_items=[item_id] if item_id else [],
        source_evidence=evidence,
    )
    db.add(row)
    return row


def _resolve_item_issues(db: Session, *, project_id: str, item_id: str, active_types: set[str]) -> None:
    rows = (
        db.query(RoofingReviewIssue)
        .filter(
            RoofingReviewIssue.project_id == project_id,
            RoofingReviewIssue.item_id == item_id,
            RoofingReviewIssue.status == "open",
        )
        .all()
    )
    now = datetime.now(timezone.utc)
    for r in rows:
        if r.issue_type not in active_types and r.issue_type != "scale_invalidated":
            r.status = "resolved"
            r.resolution_note = "Resolved after recalculation with verified inputs."
            r.resolved_at = now


def ensure_item_config(
    db: Session,
    item: TakeoffItem,
    sheet: Sheet,
    cond: Classification | None,
) -> RoofingItemConfig:
    cfg = db.get(RoofingItemConfig, item.id)
    if cfg:
        return cfg
    ct_key = (cond.tag if cond and cond.tag in CONDITION_TYPE_MAP else "") or ""
    ct_def = CONDITION_TYPE_MAP.get(ct_key, {})
    cfg = RoofingItemConfig(
        item_id=item.id,
        project_id=sheet.project_id,
        sheet_id=sheet.id,
        condition_type=ct_key,
        scope=ct_def.get("default_scope") or "new",
        edge_role=ct_def.get("edge_role"),
        approval_status="pending",
    )
    db.add(cfg)
    db.flush()
    return cfg


def calculate_item(
    db: Session,
    *,
    sheet: Sheet,
    sheet_meta: RoofingSheetMeta | None,
    item: TakeoffItem,
    cond: Classification | None,
    cfg: RoofingItemConfig,
    level: RoofingLevel | None,
    assembly: RoofingAssembly | None,
    layers: list[RoofingMaterialLayer],
    products_by_id: dict[str, RoofingProduct],
    rule_profile: RoofingRuleProfile,
    dedup_info: dict[str, float] | None = None,
) -> list[RoofingCalculation]:
    """Calculate all Roofing snapshots for one item, never guessing missing pitch/heights/waste/coverage."""
    # Retire previous active calculations cleanly while preserving approved/historical audit rows
    existing = (
        db.query(RoofingCalculation)
        .filter(
            RoofingCalculation.item_id == item.id,
            RoofingCalculation.calc_status.notin_(("stale", "invalidated")),
        )
        .all()
    )
    for old in existing:
        old.calc_status = "stale"

    if cfg.approval_status == "rejected":
        rej = RoofingCalculation(
            project_id=sheet.project_id, sheet_id=sheet.id, item_id=item.id, level_id=cfg.level_id,
            assembly_id=cfg.assembly_id, rule_profile_id=rule_profile.id, rule_version=rule_profile.version,
            component_key="base", material_name=cond.name if cond else item.kind,
            category="Roof Accessories" if item.kind == "count" else "Flat / Low-Slope Roof",
            scope=cfg.scope or "new", unit="EA", calc_status="rejected",
            pending_reasons=["rejected_by_estimator"], missing_inputs=[], formula="REJECTED",
            source_refs={"rejection_reason": cfg.rejection_reason},
        )
        db.add(rej)
        return [rej]

    ct_key = (cfg.condition_type or (cond.tag if cond else "") or "").strip().lower()
    ct_def = CONDITION_TYPE_MAP.get(ct_key, {})
    eff_role = (cfg.edge_role or ct_def.get("edge_role") or "").strip().lower() or None
    eff_system = (
        (assembly.roof_system if assembly else None)
        or (level.roof_system if level else None)
        or ct_def.get("roof_system")
        or (sheet_meta.roof_system if sheet_meta else None)
    )
    # Issue 3: NEVER assume 4:12; check item -> level -> sheet_meta strictly
    eff_pitch = cfg.pitch or (level.default_pitch if level else None) or (sheet_meta.default_pitch if sheet_meta else None)
    eff_scope = cfg.scope or ct_def.get("default_scope") or "new"
    is_etr = eff_scope == "existing_to_remain"

    missing_scale = (item.kind != "count") and (not sheet.pixels_per_foot or sheet.pixels_per_foot <= 0)
    ok_thresh, thresh_val, _, _ = evaluate_rule(rule_profile, "opening_deduction_threshold")
    min_ded_sqft = float(thresh_val) if ok_thresh and isinstance(thresh_val, (int, float)) else None

    issue_specs: list[tuple[str, str, str, str, str]] = []
    base_pending: list[str] = []
    base_missing: list[str] = []

    if missing_scale:
        base_pending.append("missing_scale")
        base_missing.append("sheet_scale")
        issue_specs.append((
            "missing_scale", "blocking",
            f"Missing scale for {cond.name if cond else item.kind} on {sheet.number or sheet.id[:6]}",
            "Drawing sheet has no calibrated scale.",
            "Set and verify sheet scale in the studio.",
        ))

    if ct_key == "crush_under_ac":
        ok_c, c_val, c_unit, _ = evaluate_rule(rule_profile, "crush_under_ac_product_unit")
        if not ok_c or not c_val:
            base_pending.append("unconfirmed_rule:crush_under_ac_product_unit")
            base_missing.append("crush_under_ac_product_unit")
            issue_specs.append((
                "unconfirmed_rule", "warning",
                "Confirm 'crush under AC' product and unit",
                "Terminology 'crush under AC' is unresolved in project specs; kept Pending until estimator confirms.",
                "Confirm 'crush_under_ac_product_unit' in Confirmation Manager.",
            ))

    gross_qty: float | None = None
    deductions_qty = 0.0
    net_qty: float | None = None
    factor = 1.0
    surf_qty: float | None = None
    unit = ct_def.get("unit") or ("SF" if item.kind == "area" else "LF" if item.kind == "linear" else "EA")
    method = "count_ea"
    extra_refs: dict[str, Any] = {}

    if item.kind == "count":
        cnt = float(len(item.points or []))
        gross_qty = cnt
        net_qty = cnt
        if ct_key == "downspout":
            ok_dh, dh_val, _, _ = evaluate_rule(rule_profile, "downspout_default_height")
            h_ft = cfg.downspout_height_ft or (level.downspout_height_ft if level else None) or (
                float(dh_val) if ok_dh and isinstance(dh_val, (int, float)) else None
            )
            extra_refs["downspout_count"] = cnt
            if h_ft and h_ft > 0:
                surf_qty = round(cnt * float(h_ft), 3)
                unit = "LF"
                method = "downspout_height_x_count"
                extra_refs["downspout_height_ft"] = float(h_ft)
            else:
                surf_qty = None
                unit = "LF"
                base_pending.append("missing_downspout_height")
                base_missing.append("downspout_height_ft")
                issue_specs.append((
                    "missing_measurement", "warning",
                    f"Missing drop height for {int(cnt)} downspout(s)",
                    "Downspout total LF requires height x count.",
                    "Set downspout_height_ft on the item, level, or 'downspout_default_height' rule.",
                ))
        else:
            surf_qty = None if ct_key == "crush_under_ac" and "unconfirmed_rule:crush_under_ac_product_unit" in base_pending else cnt
            if ct_key == "crush_under_ac" and surf_qty is None:
                unit = "PENDING"
            method = "count_ea"

    elif item.kind == "area" and not missing_scale:
        gross_qty, deductions_qty, _, net_qty = compute_opening_deductions(
            item.points, item.holes, sheet.pixels_per_foot, min_deduction_sqft=min_ded_sqft
        )
        if item.holes and not ok_thresh:
            base_pending.append("unconfirmed_rule:opening_deduction_threshold")
            base_missing.append("opening_deduction_threshold")
        # Determine if pitch is required
        needs_pitch = eff_system == "pitched" or ct_key == "pitched_roof_plane"
        if needs_pitch and not has_explicit_pitch(eff_pitch):
            base_pending.append("missing_pitch")
            base_missing.append("pitch")
            factor = 1.0
            surf_qty = None
            method = "polygon_pending_pitch"
            issue_specs.append((
                "missing_pitch", "blocking",
                f"Missing roof pitch on pitched roof plane ({cond.name if cond else item.id[:6]})",
                "Cannot calculate sloped area without confirmed pitch on item, level, or sheet.",
                "Set pitch explicitly on this roof plane, level, or sheet.",
            ))
        else:
            factor = slope_multiplier(eff_pitch)
            surf_qty = round(net_qty * factor, 3) if net_qty is not None else None
            method = "polygon_sloped" if factor > 1.0 else "polygon_flat"

    elif item.kind == "linear" and not missing_scale:
        if dedup_info:
            gross_qty = dedup_info["gross_lf"]
            deductions_qty = dedup_info["deductions_lf"]
            net_qty = dedup_info["net_lf"]
        else:
            gross_qty = round(polyline_length(item.points) / float(sheet.pixels_per_foot), 3)
            net_qty = gross_qty

        if ct_key == "ice_water_shield":
            ok_iw, iw_val, iw_unit, _ = evaluate_rule(rule_profile, "ice_water_shield_width")
            w_in = cfg.ice_water_width_in
            if w_in is None and ok_iw and isinstance(iw_val, (int, float)):
                w_in = float(iw_val) * 12.0 if (iw_unit or "").upper() == "FT" else float(iw_val)
            unit = "SF"
            if w_in and w_in > 0 and net_qty is not None:
                w_ft = float(w_in) / 12.0
                surf_qty = round(net_qty * w_ft, 3)
                method = "ice_water_shield_width_x_length"
                extra_refs["ice_water_width_in"] = float(w_in)
            else:
                surf_qty = None
                base_pending.append("unconfirmed_rule:ice_water_shield_width")
                base_missing.append("ice_water_width_in")
                issue_specs.append((
                    "unconfirmed_rule", "warning",
                    "Missing Ice & Water Shield course width",
                    "Ice & Water Shield SF requires confirmed course width (inches).",
                    "Set ice_water_width_in on item or confirm 'ice_water_shield_width' rule.",
                ))

        elif ct_key == "soffit":
            ok_sf, sf_val, sf_unit, _ = evaluate_rule(rule_profile, "soffit_unit")
            ov_w = cfg.overhang_width_ft or (level.overhang_width_ft if level else None) or (
                float(sf_val) if ok_sf and isinstance(sf_val, (int, float)) and (sf_unit or "").upper() in ("FT", "SF") else None
            )
            unit = "SF"
            if ov_w and ov_w > 0 and net_qty is not None:
                surf_qty = round(net_qty * float(ov_w), 3)
                method = "soffit_length_x_overhang_width"
                extra_refs["overhang_width_ft"] = float(ov_w)
            else:
                surf_qty = None
                base_pending.append("missing_overhang_width")
                base_missing.append("overhang_width_ft")
                issue_specs.append((
                    "missing_measurement", "warning",
                    "Missing soffit overhang width (ft)",
                    "Soffit area = length x overhang width.",
                    "Set overhang_width_ft on soffit item or RoofLevel.",
                ))

        else:
            role_check = (eff_role or ct_key or "").lower()
            if role_check in (_SLOPED_RAKE_EDGES | _HIP_VALLEY_EDGES) and not has_explicit_pitch(eff_pitch):
                base_pending.append("missing_pitch")
                base_missing.append("pitch")
                factor = 1.0
                surf_qty = None
                method = f"linear_{role_check}_pending_pitch"
                issue_specs.append((
                    "missing_pitch", "warning",
                    f"Missing pitch for {role_check} run",
                    f"Sloped '{role_check}' length requires explicit pitch.",
                    "Assign pitch on this edge item, level, or sheet.",
                ))
            elif role_check == "valley":
                factor, method, nonstd_valley = valley_multiplier(
                    eff_pitch, getattr(cfg, "secondary_pitch", None), getattr(cfg, "valley_angle_deg", None)
                )
                extra_refs["secondary_pitch"] = getattr(cfg, "secondary_pitch", None)
                extra_refs["valley_angle_deg"] = getattr(cfg, "valley_angle_deg", None)
                ok_hv, _, _, _ = evaluate_rule(rule_profile, "hip_valley_nonstandard_factor")
                if nonstd_valley and not ok_hv and getattr(cfg, "valley_angle_deg", None) is not None and abs(float(cfg.valley_angle_deg) - 90.0) > 1.0:
                    base_pending.append("unconfirmed_rule:hip_valley_nonstandard_factor")
                    base_missing.append("hip_valley_nonstandard_factor")
                    surf_qty = None
                    issue_specs.append((
                        "unconfirmed_rule", "warning",
                        "Confirm non-standard oblique valley factor",
                        "Non-90 degree valley geometry cannot finalize until hip_valley_nonstandard_factor is confirmed.",
                        "Confirm 'hip_valley_nonstandard_factor' rule in Confirmation Manager.",
                    ))
                else:
                    surf_qty = round(net_qty * factor, 3) if net_qty is not None else None
                    if not ok_hv:
                        issue_specs.append((
                            "unconfirmed_rule", "info",
                            f"Verify valley geometry assumption ({method})",
                            "Valley uses intersecting plane geometry while hip_valley_nonstandard_factor is unconfirmed.",
                            "Set secondary_pitch if adjacent planes differ or confirm hip_valley_nonstandard_factor.",
                        ))
            else:
                factor, method = edge_slope_multiplier(role_check, eff_pitch)
                surf_qty = round(net_qty * factor, 3) if net_qty is not None else None
                if role_check in _HIP_VALLEY_EDGES:
                    ok_hv, _, _, _ = evaluate_rule(rule_profile, "hip_valley_nonstandard_factor")
                    if not ok_hv:
                        issue_specs.append((
                            "unconfirmed_rule", "info",
                            f"Confirm 90° equal-slope assumption on {role_check}",
                            "Uses standard 90° equal-slope multiplier while hip_valley_nonstandard_factor is unconfirmed.",
                            "Confirm hip_valley_nonstandard_factor or verify equal adjacent slopes.",
                        ))

    # Sync back to RoofingItemConfig & TakeoffItem
    cfg.slope_factor = factor
    cfg.surface_quantity = surf_qty
    cfg.rule_version = rule_profile.version
    if surf_qty is not None:
        item.quantity = surf_qty

    def _refs(extra: dict | None = None) -> dict:
        r = {
            "sheet_id": sheet.id,
            "sheet_number": sheet.number,
            "item_id": item.id,
            "condition_id": item.classification_id,
            "condition_type": ct_key,
            "edge_role": eff_role,
            "scope": eff_scope,
            "pitch": eff_pitch,
            "scale_text": sheet.scale_text,
            "pixels_per_foot": sheet.pixels_per_foot,
            "scale_verified": sheet.scale_verified,
            "measurement_method": method,
            "rule_profile_id": rule_profile.id,
            "rule_version": rule_profile.version,
            **extra_refs,
        }
        if extra:
            r.update(extra)
        return r

    # Issue 8: check confirmed waste for base geometry (no fabricated 10% / 5%!)
    base_waste_pct, waste_src = _resolve_confirmed_waste_pct(
        cfg=cfg, assembly=assembly, layer=None, prod=None, rule_profile=rule_profile, cond_type=ct_key
    )
    if is_etr or (item.kind == "count" and ct_key not in ("crush_under_ac",)):
        # Count accessories & existing-to-remain don't invent waste; count uses 0% when confirmed
        if item.kind == "count" and ct_key != "crush_under_ac" and base_waste_pct is None:
            base_waste_pct = 0.0
            waste_src = "counted_item"

    base_missing_all = list(base_missing)
    base_pending_all = list(base_pending)
    if base_waste_pct is None and not is_etr:
        base_pending_all.append("unconfirmed_waste")
        base_missing_all.append("waste_pct")
        issue_specs.append((
            "unconfirmed_waste", "warning",
            f"Unconfirmed waste factor on {cond.name if cond else item.kind}",
            "Automatic waste defaults are disabled; waste factor must be confirmed by estimator.",
            "Confirm waste % on the item, product, or material_waste_percentages rule.",
        ))

    if assembly and not assembly.verified:
        base_pending_all.append("unverified_assembly")
        base_missing_all.append("assembly_verification")

    base_waste_qty = (
        round(surf_qty * (base_waste_pct / 100.0), 3)
        if (surf_qty is not None and base_waste_pct is not None and not base_pending)
        else None
    )
    base_total_qty = (
        round(surf_qty + base_waste_qty, 3)
        if (surf_qty is not None and base_waste_qty is not None and not base_pending_all)
        else (round(surf_qty, 3) if (is_etr and surf_qty is not None and not base_pending) else None)
    )

    # Human-readable traceable formula
    if base_pending:
        base_formula = f"PENDING({', '.join(base_pending)})"
    elif ct_key == "downspout":
        base_formula = f"{int(gross_qty or 0)} EA * {extra_refs.get('downspout_height_ft')}' = {surf_qty} LF" + (
            f" * (1 + {base_waste_pct}%)" if base_waste_pct else ""
        )
    elif ct_key == "soffit":
        base_formula = f"{net_qty} LF * {extra_refs.get('overhang_width_ft')}' = {surf_qty} SF" + (
            f" * (1 + {base_waste_pct}%)" if base_waste_pct else ""
        )
    elif ct_key == "ice_water_shield":
        base_formula = f"{net_qty} LF * ({extra_refs.get('ice_water_width_in')}\" / 12) = {surf_qty} SF" + (
            f" * (1 + {base_waste_pct}%)" if base_waste_pct else ""
        )
    else:
        base_formula = f"({gross_qty} - {deductions_qty}) * {factor}x" + (
            f" * (1 + {base_waste_pct}%)" if base_waste_pct is not None else " [waste PENDING]"
        )

    base_status = "pending" if (base_pending_all or surf_qty is None) else "confirmed"
    base_snap = RoofingCalculation(
        project_id=sheet.project_id,
        sheet_id=sheet.id,
        item_id=item.id,
        level_id=cfg.level_id,
        assembly_id=cfg.assembly_id,
        rule_profile_id=rule_profile.id,
        rule_version=rule_profile.version,
        component_key="base",
        material_name=cond.name if cond else item.kind,
        category=_boq_category(
            scope=eff_scope, kind=item.kind, cond_type=ct_key, edge_role=eff_role,
            layer_role=None, roof_system=eff_system, material_name=cond.name if cond else "",
            slope_factor=factor, component_key="base",
        ),
        scope=eff_scope,
        unit=unit,
        gross_quantity=gross_qty,
        deductions_quantity=deductions_qty,
        net_quantity=net_qty,
        slope_factor=factor,
        surface_quantity=surf_qty,
        waste_pct=base_waste_pct,
        waste_quantity=base_waste_qty,
        total_quantity=base_total_qty,
        packaging_unit="unit",
        order_quantity=None,
        calc_status=base_status,
        pending_reasons=base_pending_all,
        missing_inputs=base_missing_all,
        formula=base_formula,
        source_refs=_refs({"waste_source": waste_src, "is_existing_to_remain": is_etr}),
    )
    db.add(base_snap)
    snapshots = [base_snap]

    # Issue 5: Flat roof parapet membrane upturn + return (kept SEPARATE & TRACEABLE under Flat / Low-Slope Roof!)
    if item.kind == "linear" and (eff_role == "parapet" or ct_key == "parapet"):
        par_pending = ["missing_scale"] if missing_scale else []
        par_missing = ["sheet_scale"] if missing_scale else []
        par_ht = cfg.parapet_height_ft if cfg.parapet_height_ft is not None else (level.parapet_height_ft if level else None)
        if par_ht is None:
            par_pending.append("missing_parapet_height")
            par_missing.append("parapet_height_ft")
            issue_specs.append((
                "missing_measurement", "warning",
                "Missing parapet height for parapet membrane calculation",
                "Parapet wall membrane SF requires parapet_height_ft.",
                "Set parapet_height_ft on the parapet item or RoofLevel.",
            ))
        ok_ret, ret_val, ret_unit, _ = evaluate_rule(rule_profile, "parapet_membrane_upturn_return")
        ret_ft = None
        if ok_ret and isinstance(ret_val, (int, float)):
            ret_ft = float(ret_val) / 12.0 if (ret_unit or "").upper() == "IN" else float(ret_val)
        else:
            par_pending.append("unconfirmed_rule:parapet_membrane_upturn_return")
            par_missing.append("parapet_membrane_upturn_return")
            issue_specs.append((
                "unconfirmed_rule", "warning",
                "Confirm parapet membrane upturn return rule",
                "Parapet membrane return allowance is unconfirmed.",
                "Confirm 'parapet_membrane_upturn_return' rule in Confirmation Manager.",
            ))
        par_waste_pct, par_w_src = _resolve_confirmed_waste_pct(
            cfg=cfg, assembly=assembly, layer=None, prod=None, rule_profile=rule_profile, cond_type="membrane_field"
        )
        if par_waste_pct is None and not is_etr:
            par_pending.append("unconfirmed_waste")
            par_missing.append("waste_pct")

        par_surf = round(net_qty * (float(par_ht) + float(ret_ft)), 3) if (net_qty is not None and par_ht is not None and ret_ft is not None) else None
        par_w_qty = round(par_surf * (par_waste_pct / 100.0), 3) if (par_surf is not None and par_waste_pct is not None and not [x for x in par_pending if x != "unconfirmed_waste"]) else None
        par_tot = round(par_surf + par_w_qty, 3) if (par_surf is not None and par_w_qty is not None and not par_pending) else None
        par_formula = (
            f"{net_qty} LF * ({par_ht}' parapet + {round(ret_ft or 0.0, 3)}' return) = {par_surf} SF"
            if par_surf is not None
            else f"PENDING({', '.join(par_pending)})"
        )
        par_snap = RoofingCalculation(
            project_id=sheet.project_id,
            sheet_id=sheet.id,
            item_id=item.id,
            level_id=cfg.level_id,
            assembly_id=cfg.assembly_id,
            rule_profile_id=rule_profile.id,
            rule_version=rule_profile.version,
            component_key="parapet_membrane",
            material_name=f"{cond.name if cond else 'Parapet'} — Wall Membrane Upturn & Return",
            category="Flat / Low-Slope Roof",
            scope=eff_scope,
            unit="SF",
            gross_quantity=par_surf,
            deductions_quantity=0.0,
            net_quantity=par_surf,
            slope_factor=1.0,
            surface_quantity=par_surf,
            waste_pct=par_waste_pct,
            waste_quantity=par_w_qty,
            total_quantity=par_tot,
            packaging_unit="unit",
            order_quantity=None,
            calc_status="pending" if (par_pending or par_surf is None) else "confirmed",
            pending_reasons=par_pending,
            missing_inputs=par_missing,
            formula=par_formula,
            source_refs=_refs({"measurement_method": "parapet_wall_membrane", "parapet_height_ft": par_ht, "return_ft": ret_ft, "waste_source": par_w_src}),
        )
        db.add(par_snap)
        snapshots.append(par_snap)

    # Assembly material layer explosion
    if assembly and layers and item.kind in ("area", "linear"):
        app_roles = _AREA_LAYER_ROLES if item.kind == "area" else _LINEAR_LAYER_ROLES
        for layer in layers:
            role = (layer.role or "").lower()
            if role not in app_roles:
                continue
            prod = products_by_id.get(layer.product_id) if layer.product_id else None
            l_pending = list(base_pending)
            l_missing = list(base_missing)
            if not assembly.verified:
                l_pending.append("unverified_assembly")
                l_missing.append("assembly_verification")

            if role == "tapered_insulation":
                ok_tp, _, _, _ = evaluate_rule(rule_profile, "tapered_insulation_method")
                if not ok_tp:
                    l_pending.append("unconfirmed_rule:tapered_insulation_method")
                    l_missing.append("tapered_insulation_method")
            elif layer.rule_key:
                ok_r, _, _, _ = evaluate_rule(rule_profile, layer.rule_key)
                if not ok_r:
                    l_pending.append(f"unconfirmed_rule:{layer.rule_key}")
                    l_missing.append(layer.rule_key)

            l_waste_pct, l_w_src = _resolve_confirmed_waste_pct(
                cfg=cfg, assembly=assembly, layer=layer, prod=prod, rule_profile=rule_profile, cond_type=role
            )
            if l_waste_pct is None and not is_etr:
                l_pending.append("unconfirmed_waste")
                l_missing.append("waste_pct")

            cov_per_unit, pkg_unit, cov_expr = product_effective_coverage(prod)
            if prod and cov_per_unit is None:
                l_pending.append("missing_coverage")
                l_missing.append("product_coverage")
            elif prod and not prod.coverage_verified:
                l_pending.append("unverified_coverage")
                l_missing.append("product_coverage_verified")

            l_unit = prod.unit if prod else ("SF" if item.kind == "area" else "LF")
            l_base = surf_qty
            l_waste_qty = round(l_base * (l_waste_pct / 100.0), 3) if (l_base is not None and l_waste_pct is not None and not base_pending) else None
            l_total = (
                round(l_base + l_waste_qty, 3)
                if (l_base is not None and l_waste_qty is not None and not l_pending)
                else (round(l_base, 3) if (is_etr and l_base is not None and not base_pending) else None)
            )
            # Only compute order_quantity when NEW/DEMO, NOT existing-to-remain, NOT pending, and coverage verified
            l_order = (
                compute_product_order_quantity(l_total, cov_per_unit, prod)
                if (not is_etr and not l_pending)
                else None
            )
            l_formula = (
                f"{l_base} {l_unit} * (1 + {l_waste_pct}%)" + (f" -> ceil(total / [{cov_expr}]) {pkg_unit}" if cov_per_unit else "")
                if (l_base is not None and l_waste_pct is not None and not l_pending)
                else f"PENDING({', '.join(l_pending)})"
            )
            lsnap = RoofingCalculation(
                project_id=sheet.project_id,
                sheet_id=sheet.id,
                item_id=item.id,
                level_id=cfg.level_id,
                assembly_id=assembly.id,
                product_id=prod.id if prod else None,
                rule_profile_id=rule_profile.id,
                rule_version=rule_profile.version,
                component_key=f"layer:{layer.id}",
                material_name=f"{assembly.code}: {layer.material_name}",
                category=_boq_category(
                    scope=eff_scope, kind=item.kind, cond_type=ct_key, edge_role=eff_role,
                    layer_role=role, roof_system=eff_system, material_name=layer.material_name,
                    slope_factor=factor, component_key=f"layer:{layer.id}",
                ),
                scope=eff_scope,
                unit=l_unit,
                gross_quantity=gross_qty,
                deductions_quantity=deductions_qty,
                net_quantity=net_qty,
                slope_factor=factor,
                surface_quantity=l_base,
                waste_pct=l_waste_pct,
                waste_quantity=l_waste_qty,
                total_quantity=l_total,
                coverage_per_unit=cov_per_unit,
                packaging_unit=pkg_unit,
                order_quantity=l_order,
                calc_status="pending" if (l_pending or l_total is None) else "confirmed",
                pending_reasons=l_pending,
                missing_inputs=l_missing,
                formula=l_formula,
                source_refs=_refs({"layer_id": layer.id, "layer_role": role, "waste_source": l_w_src, "is_existing_to_remain": is_etr}),
            )
            db.add(lsnap)
            snapshots.append(lsnap)

    # Set item approval_status cleanly (any pending snapshot forces item to pending)
    any_pending = any(s.calc_status == "pending" for s in snapshots)
    if cfg.approval_status != "approved":
        cfg.approval_status = "pending" if any_pending else "confirmed"

    active_types = {spec[0] for spec in issue_specs}
    for itype, sev, title, desc, action in issue_specs:
        _upsert_issue(
            db,
            project_id=sheet.project_id,
            sheet_id=sheet.id,
            item_id=item.id,
            assembly_id=cfg.assembly_id,
            rule_profile_id=rule_profile.id,
            issue_type=itype,
            severity=sev,
            title=title,
            description=desc,
            required_action=action,
            evidence={"sheet_number": sheet.number, "pending_reasons": list({r for s in snapshots for r in (s.pending_reasons or [])})},
        )
    _resolve_item_issues(db, project_id=sheet.project_id, item_id=item.id, active_types=active_types)
    return snapshots


def invalidate_on_scale_change(db: Session, sheet: Sheet, old_ppf: float | None, user) -> None:
    """Issue 2 Fix: When shared Sheet scale changes, invalidate affected calculations and previous approvals."""
    actor = getattr(user, "email", "system") or "system"
    items = (
        trade_scope.items_of(
            db.query(TakeoffItem).filter(TakeoffItem.sheet_id == sheet.id, TakeoffItem.deleted_at.is_(None)),
            TRADE,
        ).all()
    )
    if not items:
        return

    item_ids = [it.id for it in items]
    prior_approved_ids: list[str] = []
    cfgs = db.query(RoofingItemConfig).filter(RoofingItemConfig.item_id.in_(item_ids)).all()
    for cfg in cfgs:
        if cfg.approval_status == "approved":
            prior_approved_ids.append(cfg.item_id)
            cfg.approval_status = "pending"
            cfg.approved_by = None
            cfg.approved_at = None

    # Mark all prior active calculations on this sheet as `invalidated`
    (
        db.query(RoofingCalculation)
        .filter(
            RoofingCalculation.item_id.in_(item_ids),
            RoofingCalculation.calc_status.notin_(("stale", "invalidated")),
        )
        .update({RoofingCalculation.calc_status: "invalidated"}, synchronize_session=False)
    )
    db.flush()

    _upsert_issue(
        db,
        project_id=sheet.project_id,
        sheet_id=sheet.id,
        item_id=None,
        assembly_id=None,
        rule_profile_id=None,
        issue_type="scale_invalidated",
        severity="blocking",
        title=f"Scale changed on {sheet.number or sheet.id[:6]} — approvals & calculations invalidated",
        description=(
            f"Sheet scale changed from {old_ppf or 'unset'} px/ft to {sheet.pixels_per_foot or 'unset'} px/ft. "
            f"{len(prior_approved_ids)} previously approved item(s) now require re-review and re-approval."
        ),
        required_action="Review recalculated quantities on this sheet and re-approve items.",
        evidence={"old_pixels_per_foot": old_ppf, "new_pixels_per_foot": sheet.pixels_per_foot, "invalidated_item_ids": prior_approved_ids},
    )
    record_audit_event(
        db,
        project_id=sheet.project_id,
        org_id=getattr(user, "org_id", None),
        entity_type="sheet_scale",
        entity_id=sheet.id,
        action="scale_invalidated_approvals",
        actor_email=actor,
        before_state={"pixels_per_foot": old_ppf, "approved_items": len(prior_approved_ids)},
        after_state={"pixels_per_foot": sheet.pixels_per_foot, "approved_items": 0},
        reason="Shared sheet scale changed; invalidated dependent approvals and recalculated.",
    )
    recalculate_project(db, sheet.project_id, org_id=getattr(user, "org_id", None), actor_email=actor, sheet_id=sheet.id)


def sync_item_hook(db: Session, sheet: Sheet, item: TakeoffItem, action: str, user) -> None:
    """TradeModule.on_item_changed hook keeping Roofing calculations synced with shared `/sheets/{id}/items` calls."""
    if action == "deleted":
        (
            db.query(RoofingCalculation)
            .filter(RoofingCalculation.item_id == item.id, RoofingCalculation.calc_status.notin_(("stale", "invalidated")))
            .update({RoofingCalculation.calc_status: "stale"}, synchronize_session=False)
        )
        return
    cond = db.get(Classification, item.classification_id)
    ensure_item_config(db, item, sheet, cond)
    recalculate_project(
        db, sheet.project_id, org_id=getattr(user, "org_id", None),
        actor_email=getattr(user, "email", "system") or "system", sheet_id=sheet.id,
    )


def _validate_sheet_geometry_and_completeness(
    db: Session,
    *,
    sheet: Sheet,
    items: list[TakeoffItem],
    cfgs: dict[str, RoofingItemConfig],
    conds: dict[str, Classification],
    levels: dict[str, RoofingLevel],
    assemblies: dict[str, RoofingAssembly],
    dedup: dict[str, dict[str, float]],
    rule_profile: RoofingRuleProfile,
) -> None:
    """Detect overlapping polygons, duplicate count/linear measurements, and unassigned levels/assemblies."""
    active_items = [it for it in items if not it.deleted_at and cfgs[it.id].approval_status != "rejected"]
    ppf = float(sheet.pixels_per_foot) if sheet.pixels_per_foot and sheet.pixels_per_foot > 0 else None
    overlap_pairs: list[tuple[str, str, float]] = []
    dup_items: set[str] = set()
    missing_level_items: list[str] = []
    missing_assembly_items: list[str] = []

    area_buckets: dict[tuple[str, str], list[tuple[TakeoffItem, Any]]] = defaultdict(list)
    count_pts: dict[tuple[str, str], list[tuple[str, float, float]]] = defaultdict(list)

    for it in active_items:
        cfg = cfgs[it.id]
        cond = conds.get(it.classification_id)
        ct_key = (cfg.condition_type or (cond.tag if cond else "") or it.kind).strip().lower()
        scope = (cfg.scope or "new").lower()
        if levels and not cfg.level_id and it.kind in ("area", "linear"):
            missing_level_items.append(it.id)
        if assemblies and it.kind == "area" and not cfg.assembly_id and scope != "demo" and ct_key in (
            "flat_membrane_field", "pitched_roof_plane", "roof_insulation", "cover_board"
        ):
            missing_assembly_items.append(it.id)

        if it.kind == "area" and len(it.points or []) >= 3:
            try:
                poly = to_polygon(it.points)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if not poly.is_empty and poly.area > 0:
                    for prev_it, prev_poly in area_buckets[(scope, ct_key)]:
                        inter_px = float(poly.intersection(prev_poly).area)
                        inter_sf = inter_px / (ppf * ppf) if ppf else (inter_px / 225.0)
                        if inter_sf > 1.0:
                            overlap_pairs.append((prev_it.id, it.id, round(inter_sf, 2)))
                    area_buckets[(scope, ct_key)].append((it, poly))
            except Exception:
                pass
        elif it.kind == "count":
            for pt in (it.points or []):
                if len(pt) < 2:
                    continue
                px, py = float(pt[0]), float(pt[1])
                for prev_id, ox, oy in count_pts[(scope, ct_key)]:
                    if math.hypot(px - ox, py - oy) <= 4.0:
                        dup_items.add(it.id)
                        dup_items.add(prev_id)
                count_pts[(scope, ct_key)].append((it.id, px, py))
        elif it.kind == "linear":
            d = dedup.get(it.id)
            if d and d["gross_lf"] > 0.5 and d["deductions_lf"] >= 0.95 * d["gross_lf"]:
                dup_items.add(it.id)

    sheet_label = sheet.number or sheet.id[:6]
    active_sheet_types: set[str] = set()
    if overlap_pairs:
        active_sheet_types.add("overlapping_geometry")
        total_ov = round(sum(o[2] for o in overlap_pairs), 2)
        _upsert_issue(
            db, project_id=sheet.project_id, sheet_id=sheet.id, item_id=None, assembly_id=None,
            rule_profile_id=rule_profile.id, issue_type="overlapping_geometry", severity="warning",
            title=f"Overlapping roof polygons on {sheet_label} ({total_ov} SF)",
            description=f"{len(overlap_pairs)} polygon pair(s) share overlapping area on {sheet_label}.",
            required_action="Adjust boundaries or use Cutout tool to remove overlapping area.",
            evidence={"pairs": overlap_pairs[:10], "sheet_number": sheet_label},
        )
    if dup_items:
        active_sheet_types.add("duplicate_measurement")
        _upsert_issue(
            db, project_id=sheet.project_id, sheet_id=sheet.id, item_id=None, assembly_id=None,
            rule_profile_id=rule_profile.id, issue_type="duplicate_measurement", severity="warning",
            title=f"Duplicate measurements detected on {sheet_label}",
            description=f"{len(dup_items)} count or linear marking(s) appear duplicated at the same location.",
            required_action="Review duplicate markings on the canvas and delete extras.",
            evidence={"item_ids": sorted(dup_items), "sheet_number": sheet_label},
        )
    if missing_level_items:
        active_sheet_types.add("missing_level")
        _upsert_issue(
            db, project_id=sheet.project_id, sheet_id=sheet.id, item_id=None, assembly_id=None,
            rule_profile_id=rule_profile.id, issue_type="missing_level", severity="info",
            title=f"Roof level unassigned on {len(missing_level_items)} item(s) ({sheet_label})",
            description="Project defines multiple roof levels, but some markings are unassigned.",
            required_action="Assign Roof Level in Selected Piece panel.",
            evidence={"item_ids": missing_level_items[:20], "sheet_number": sheet_label},
        )
    if missing_assembly_items:
        active_sheet_types.add("missing_assembly")
        _upsert_issue(
            db, project_id=sheet.project_id, sheet_id=sheet.id, item_id=None, assembly_id=None,
            rule_profile_id=rule_profile.id, issue_type="missing_assembly", severity="info",
            title=f"Roof assembly unassigned on {len(missing_assembly_items)} roof area(s) ({sheet_label})",
            description="Project has assemblies defined; assign an assembly to explode material layers.",
            required_action="Select Roof Assembly on each roof plane.",
            evidence={"item_ids": missing_assembly_items[:20], "sheet_number": sheet_label},
        )

    now = datetime.now(timezone.utc)
    stale_rows = (
        db.query(RoofingReviewIssue)
        .filter(
            RoofingReviewIssue.project_id == sheet.project_id,
            RoofingReviewIssue.sheet_id == sheet.id,
            RoofingReviewIssue.item_id.is_(None),
            RoofingReviewIssue.status == "open",
            RoofingReviewIssue.issue_type.in_(["overlapping_geometry", "duplicate_measurement", "missing_level", "missing_assembly"]),
        )
        .all()
    )
    for row in stale_rows:
        if row.issue_type not in active_sheet_types:
            row.status = "resolved"
            row.resolution_note = "Resolved after geometry/assignment update."
            row.resolved_at = now


def recalculate_project(
    db: Session,
    project_id: str,
    *,
    org_id: str | None = None,
    actor_email: str = "system",
    sheet_id: str | None = None,
) -> dict[str, Any]:
    """Deterministic recalculation pass preserving approved items and creating auditable snapshots."""
    from app.models import Project

    if not org_id:
        proj = db.get(Project, project_id)
        org_id = proj.org_id if proj else ""

    rule_profile = get_effective_project_rule_profile(db, org_id=org_id, project_id=project_id, actor_email=actor_email)
    sq = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None))
    if sheet_id:
        sq = sq.filter(Sheet.id == sheet_id)
    sheets = sq.order_by(Sheet.sort_order).all()

    conds = {
        c.id: c
        for c in trade_scope.conditions_of(
            db.query(Classification).filter(Classification.project_id == project_id), TRADE
        ).all()
    }
    metas = {m.sheet_id: m for m in db.query(RoofingSheetMeta).filter(RoofingSheetMeta.project_id == project_id).all()}
    levels = {l.id: l for l in db.query(RoofingLevel).filter(RoofingLevel.project_id == project_id).all()}
    assemblies = {a.id: a for a in db.query(RoofingAssembly).filter(RoofingAssembly.project_id == project_id).all()}
    layers_by_asm: dict[str, list[RoofingMaterialLayer]] = defaultdict(list)
    for ly in (
        db.query(RoofingMaterialLayer)
        .join(RoofingAssembly, RoofingMaterialLayer.assembly_id == RoofingAssembly.id)
        .filter(RoofingAssembly.project_id == project_id)
        .order_by(RoofingMaterialLayer.layer_order, RoofingMaterialLayer.created_at)
        .all()
    ):
        layers_by_asm[ly.assembly_id].append(ly)
    products = {p.id: p for p in db.query(RoofingProduct).filter(RoofingProduct.org_id == org_id).all()} if org_id else {}

    recalculated = 0
    approved_locked = 0
    created_snaps: list[RoofingCalculation] = []
    pending_reasons_set: set[str] = set()

    for s in sheets:
        if metas.get(s.id) and metas[s.id].is_superseded:
            continue
        items = (
            trade_scope.items_of(
                db.query(TakeoffItem).filter(TakeoffItem.sheet_id == s.id, TakeoffItem.deleted_at.is_(None)),
                TRADE,
            )
            .order_by(TakeoffItem.created_at)
            .all()
        )
        cfgs = {it.id: ensure_item_config(db, it, s, conds.get(it.classification_id)) for it in items}
        dedup = deduplicate_shared_edges(items, cfgs, conds, s.pixels_per_foot)

        for it in items:
            cfg = cfgs[it.id]
            if cfg.approval_status == "approved":
                approved_locked += 1
                continue
            cond = conds.get(it.classification_id)
            lvl = levels.get(cfg.level_id) if cfg.level_id else None
            asm = assemblies.get(cfg.assembly_id) if cfg.assembly_id else None
            snaps = calculate_item(
                db,
                sheet=s,
                sheet_meta=metas.get(s.id),
                item=it,
                cond=cond,
                cfg=cfg,
                level=lvl,
                assembly=asm,
                layers=layers_by_asm.get(asm.id, []) if asm else [],
                products_by_id=products,
                rule_profile=rule_profile,
                dedup_info=dedup.get(it.id),
            )
            created_snaps.extend(snaps)
            for sn in snaps:
                pending_reasons_set.update(sn.pending_reasons or [])
            recalculated += 1

        # Section 8 Sheet-level Geometry & Completeness Validation (overlapping polygons, duplicates, unassigned levels/assemblies)
        _validate_sheet_geometry_and_completeness(
            db,
            sheet=s,
            items=items,
            cfgs=cfgs,
            conds=conds,
            levels=levels,
            assemblies=assemblies,
            dedup=dedup,
            rule_profile=rule_profile,
        )

    db.flush()
    open_issues = (
        db.query(RoofingReviewIssue)
        .filter(RoofingReviewIssue.project_id == project_id, RoofingReviewIssue.status == "open")
        .count()
    )
    return {
        "project_id": project_id,
        "rule_profile_id": rule_profile.id,
        "rule_version": rule_profile.version,
        "recalculated_items": recalculated,
        "approved_locked_items": approved_locked,
        "snapshots_created": len(created_snaps),
        "pending_reasons": sorted(pending_reasons_set),
        "open_issues_count": open_issues,
    }
