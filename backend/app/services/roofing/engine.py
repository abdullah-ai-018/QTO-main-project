"""Phase 3 Roofing Geometry & Deterministic Material Takeoff Engine.

Calculates traceable pitched, flat/parapet, edge-deduplicated, and layered-assembly quantities
from verified inputs, keeping unconfirmed [CONFIRM] rules and missing inputs pending review
and preserving historical snapshots on recalculation and approval locking.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.roofing_models import (
    RoofAssembly,
    RoofCalculationResult,
    RoofCondition,
    RoofDocumentPage,
    RoofLevel,
    RoofMaterialLayer,
    RoofProduct,
    RoofReviewIssue,
    RoofRuleProfile,
    RoofTakeoffItem,
)
from app.services.roofing.quantities import (
    compute_opening_deductions,
    deduplicate_shared_edges,
    detect_overlapping_planes,
    edge_slope_multiplier,
    has_explicit_pitch,
    slope_multiplier,
)
from app.services.roofing.rules import (
    get_effective_project_rule_profile,
    merge_rules_with_definitions,
    record_audit_event,
)

_AREA_LAYER_ROLES = {
    "membrane",
    "shingle",
    "metal_panel",
    "underlayment",
    "ice_water_shield",
    "vapor_barrier",
    "insulation",
    "cover_board",
    "tapered_insulation",
    "tear_off",
    "accessories",
    "fasteners",
}
_LINEAR_LAYER_ROLES = {
    "flashing",
    "edge_metal",
    "coping",
    "termination_bar",
    "drip_edge",
    "starter",
    "ridge_cap",
    "ice_water_shield",
    "accessories",
}
_ROLE_TO_RULE_KEY = {
    "tapered_insulation": "tapered_insulation_method",
    "vapor_barrier": "vapor_barrier_unit",
    "tear_off": "tear_off_layers_disposal",
}


def evaluate_rule(rule_profile: RoofRuleProfile | None, key: str) -> tuple[bool, Any, str | None, dict[str, Any]]:
    """Return `(is_confirmed, value, unit, entry)` for one rule key without fabricating defaults."""
    rules = merge_rules_with_definitions(rule_profile.rules if rule_profile else None)
    entry = rules.get(key) or {}
    return (
        entry.get("status") == "confirmed" and entry.get("value") is not None,
        entry.get("value"),
        entry.get("unit"),
        entry,
    )


def _extract_min_deduction_sqft(rule_profile: RoofRuleProfile | None) -> float | None:
    ok, val, _, _ = evaluate_rule(rule_profile, "opening_deduction_threshold")
    if not ok:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):
        for k in ("min_sqft", "threshold_sqft", "value"):
            if isinstance(val.get(k), (int, float)):
                return float(val[k])
    return None


def _extract_parapet_return_ft(rule_profile: RoofRuleProfile | None) -> tuple[bool, float]:
    ok, val, unit, _ = evaluate_rule(rule_profile, "parapet_membrane_upturn_return")
    if not ok:
        return False, 0.0
    if isinstance(val, (int, float)):
        return True, (float(val) / 12.0 if (unit or "").upper() == "IN" else float(val))
    if isinstance(val, dict):
        if isinstance(val.get("return_ft"), (int, float)):
            return True, float(val["return_ft"])
        if isinstance(val.get("return_in"), (int, float)):
            return True, float(val["return_in"]) / 12.0
    return True, 0.0


def _extract_confirmed_waste_pct(rule_profile: RoofRuleProfile | None, role: str, category: str) -> float | None:
    ok, val, _, _ = evaluate_rule(rule_profile, "material_waste_percentages")
    if not ok:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict):
        for k in (role, category, "default"):
            if isinstance(val.get(k), (int, float)):
                return float(val[k])
    return None


def _extract_ice_water_width_ft(rule_profile: RoofRuleProfile | None) -> tuple[bool, float | None]:
    ok, val, unit, _ = evaluate_rule(rule_profile, "ice_water_shield_width")
    if not ok:
        return False, None
    if isinstance(val, (int, float)):
        return True, (float(val) / 12.0 if (unit or "").upper() in ("IN", "") and val > 10 else float(val))
    if isinstance(val, dict):
        if isinstance(val.get("width_ft"), (int, float)):
            return True, float(val["width_ft"])
        if isinstance(val.get("width_in"), (int, float)):
            return True, float(val["width_in"]) / 12.0
    return False, None


def product_effective_coverage(product: RoofProduct | None) -> tuple[float | None, str, str]:
    """Derive net package coverage per unit (`coverage_per_unit`, `packaging_unit`, `coverage_formula`)
    strictly from verified product fields (never invents missing specs)."""
    if not product:
        return None, "", "no_product"
    pkg = (product.packaging_unit or "unit").strip()
    lap = float(product.lap_pct or 0.0)
    if product.coverage_qty is not None and product.coverage_qty > 0:
        eff = round(float(product.coverage_qty) / (1.0 + lap / 100.0), 4) if lap > 0 else float(product.coverage_qty)
        expr = f"{product.coverage_qty} / (1 + {lap}%)" if lap > 0 else f"{product.coverage_qty}"
        return eff, pkg, expr
    if product.roll_width_in and product.roll_length_ft:
        gross = (float(product.roll_width_in) / 12.0) * float(product.roll_length_ft)
        eff = round(gross / (1.0 + lap / 100.0), 4)
        return eff, pkg, f"({product.roll_width_in}\"/12 * {product.roll_length_ft}') / (1 + {lap}%)"
    if product.board_width_ft and product.board_length_ft:
        area = round(float(product.board_width_ft) * float(product.board_length_ft), 4)
        return area, pkg, f"{product.board_width_ft}' * {product.board_length_ft}'"
    if product.bundle_coverage_sqft:
        return float(product.bundle_coverage_sqft), pkg, f"{product.bundle_coverage_sqft} SF/bundle"
    return None, pkg, "MISSING_COVERAGE"


def _resolve_waste_pct(
    layer: RoofMaterialLayer | None,
    product: RoofProduct | None,
    cond: RoofCondition | None,
    rule_profile: RoofRuleProfile | None,
) -> tuple[float, str]:
    if layer and layer.waste_pct_override is not None:
        return float(layer.waste_pct_override), "layer_override"
    if product and product.default_waste_pct is not None:
        return float(product.default_waste_pct), "product_default"
    role = layer.role if layer else ""
    cat = product.category if product else ""
    rule_w = _extract_confirmed_waste_pct(rule_profile, role, cat)
    if rule_w is not None:
        return rule_w, "confirmed_rule"
    if cond and cond.waste_pct is not None:
        return float(cond.waste_pct), "condition_waste_pct"
    return 0.0, "zero_default"


def _upsert_calc_issue(
    db: Session,
    *,
    project_id: str,
    document_id: str | None,
    page_id: str | None,
    takeoff_item_id: str | None,
    assembly_id: str | None,
    rule_profile_id: str | None,
    issue_type: str,
    severity: str,
    title: str,
    description: str,
    required_action: str,
    source_evidence: dict[str, Any],
) -> None:
    existing = (
        db.query(RoofReviewIssue)
        .filter(
            RoofReviewIssue.project_id == project_id,
            RoofReviewIssue.takeoff_item_id == takeoff_item_id,
            RoofReviewIssue.issue_type == issue_type,
        )
        .first()
    )
    ev = {"auto_generated": True, "phase": 3, **(source_evidence or {})}
    if existing:
        if existing.status in ("resolved", "dismissed") and not (existing.source_evidence or {}).get("auto_generated"):
            return
        existing.status = "open"
        existing.severity = severity
        existing.title = title[:255]
        existing.description = description[:2000]
        existing.required_action = required_action[:2000]
        existing.source_evidence = ev
        existing.resolved_by = None
        existing.resolved_at = None
        return
    db.add(
        RoofReviewIssue(
            project_id=project_id,
            document_id=document_id,
            page_id=page_id,
            takeoff_item_id=takeoff_item_id,
            assembly_id=assembly_id,
            rule_profile_id=rule_profile_id,
            issue_type=issue_type,
            severity=severity,
            status="open",
            title=title[:255],
            description=description[:2000],
            required_action=required_action[:2000],
            source_evidence=ev,
        )
    )


def _resolve_item_calc_issues(db: Session, *, project_id: str, takeoff_item_id: str, active_types: set[str]) -> None:
    open_rows = (
        db.query(RoofReviewIssue)
        .filter(
            RoofReviewIssue.project_id == project_id,
            RoofReviewIssue.takeoff_item_id == takeoff_item_id,
            RoofReviewIssue.status == "open",
        )
        .all()
    )
    now = datetime.now(timezone.utc)
    for row in open_rows:
        if (row.source_evidence or {}).get("phase") == 3 and row.issue_type not in active_types:
            row.status = "resolved"
            row.resolution_note = "Resolved by deterministic recalculation."
            row.resolved_by = "system"
            row.resolved_at = now


def _mark_prior_snapshots_stale(db: Session, takeoff_item_id: str) -> None:
    """Preserve prior non-approved snapshots in history by marking them `stale` instead of deleting."""
    db.query(RoofCalculationResult).filter(
        RoofCalculationResult.takeoff_item_id == takeoff_item_id,
        RoofCalculationResult.approval_status.notin_(("approved", "stale")),
    ).update({RoofCalculationResult.approval_status: "stale"}, synchronize_session=False)


def calculate_item_snapshots(
    db: Session,
    *,
    page: RoofDocumentPage,
    item: RoofTakeoffItem,
    cond: RoofCondition | None,
    level: RoofLevel | None,
    assembly: RoofAssembly | None,
    layers: list[RoofMaterialLayer],
    products_by_id: dict[str, RoofProduct],
    rule_profile: RoofRuleProfile,
    dedup_info: dict[str, float] | None = None,
) -> tuple[list[RoofCalculationResult], list[str]]:
    """Deterministically calculate geometry + flat parapet + material layer snapshots for one item.

    Respects approval lock (returns empty if `item.approval_status == 'approved'`).
    Marks prior non-approved snapshots as `stale` to keep full history.
    Returns `(new_snapshots, pending_reasons)`.
    """
    if item.approval_status == "approved":
        return [], []

    _mark_prior_snapshots_stale(db, item.id)

    pending_reasons: list[str] = []
    issue_specs: list[tuple[str, str, str, str, str]] = []  # (issue_type, severity, title, desc, action)

    eff_system = (
        (cond.roof_system if cond and cond.roof_system else None)
        or (level.roof_system if level and level.roof_system else None)
        or page.roof_system
        or "flat"
    )
    eff_pitch = item.pitch if item.pitch is not None else ((cond.pitch if cond else None) or (level.default_pitch if level else None) or page.default_pitch)
    eff_role = item.edge_role if item.edge_role is not None else (cond.edge_role if cond else None)
    eff_parapet_ht = (
        item.parapet_height_ft
        if item.parapet_height_ft is not None
        else ((cond.parapet_height_ft if cond else None) or (level.parapet_height_ft if level else None))
    )
    item_waste_pct = float(cond.waste_pct or 0.0) if cond and cond.waste_pct is not None else 0.0

    min_ded_sqft = _extract_min_deduction_sqft(rule_profile) if item.kind == "area" and item.holes else None
    missing_scale = item.kind != "count" and not page.pixels_per_foot
    if missing_scale:
        pending_reasons.append("missing_scale")
        issue_specs.append((
            "missing_scale",
            "blocking",
            f"Missing calibrated scale for {cond.name if cond else item.kind}",
            "Page has no calibrated pixels-per-foot scale.",
            "Set and verify drawing scale before approving quantities.",
        ))

    # --- Base Geometry Calculation ---
    gross_qty: float | None = None
    deductions_qty = 0.0
    net_qty: float | None = None
    factor = 1.0
    surf_qty: float | None = None
    method = "count_ea"
    unit = "SF" if item.kind == "area" else "LF" if item.kind == "linear" else "EA"

    if item.kind == "count":
        cnt = float(len(item.points or []))
        gross_qty = cnt
        net_qty = cnt
        surf_qty = cnt
        method = "count_ea"
    elif item.kind == "area" and not missing_scale:
        gross_qty, deductions_qty, ignored_holes, net_qty = compute_opening_deductions(
            item.points, item.holes, page.pixels_per_foot, min_deduction_sqft=min_ded_sqft
        )
        if item.holes and min_ded_sqft is None:
            pending_reasons.append("unconfirmed_rule:opening_deduction_threshold")
        # Require explicit pitch when pitched system
        if eff_system == "pitched" and not has_explicit_pitch(eff_pitch):
            pending_reasons.append("missing_pitch")
            factor = 1.0
            surf_qty = None
            method = "polygon_pending_pitch"
            issue_specs.append((
                "missing_pitch",
                "blocking",
                f"Missing roof pitch on pitched roof plane ({cond.name if cond else 'Plane'})",
                "Pitched roof polygon cannot compute sloped surface area without an explicit pitch.",
                "Enter pitch (e.g. 6:12) on the roof plane, condition, or level.",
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
            from app.services.takeoff.geometry import polyline_length

            gross_qty = round(polyline_length(item.points) / float(page.pixels_per_foot), 3)
            net_qty = gross_qty

        role_l = (eff_role or "").lower()
        if role_l in ("rake", "hip", "valley") and not has_explicit_pitch(eff_pitch):
            pending_reasons.append("missing_pitch")
            factor = 1.0
            surf_qty = None
            method = f"linear_{role_l}_pending_pitch"
            issue_specs.append((
                "missing_pitch",
                "warning",
                f"Missing pitch for {role_l} linear run ({cond.name if cond else item.id[:6]})",
                f"'{role_l}' edge calculation requires roof pitch.",
                "Assign roof pitch to calculate sloped edge length.",
            ))
        else:
            factor, method = edge_slope_multiplier(eff_role, eff_pitch)
            surf_qty = round(net_qty * factor, 3) if net_qty is not None else None
            if role_l in ("hip", "valley"):
                ok_hv, _, _, _ = evaluate_rule(rule_profile, "hip_valley_nonstandard_factor")
                if not ok_hv:
                    pending_reasons.append("unconfirmed_rule:hip_valley_nonstandard_factor")

    # Sync geometry columns back to RoofTakeoffItem
    item.quantity = net_qty
    item.slope_factor = factor
    item.surface_quantity = surf_qty
    item.rule_version = rule_profile.version

    base_pending = [p for p in pending_reasons if p in ("missing_scale", "missing_pitch")]
    base_waste_qty = round(surf_qty * (item_waste_pct / 100.0), 3) if surf_qty is not None and not base_pending else None
    base_total_qty = round(surf_qty + base_waste_qty, 3) if surf_qty is not None and base_waste_qty is not None else None
    base_status = "pending_review" if base_pending else "draft"

    def _source_refs(*, product_id: str | None = None, waste_source: str = "condition_waste_pct", item_pending: list[str] | None = None, extra: dict | None = None) -> dict[str, Any]:
        refs: dict[str, Any] = {
            "document_id": page.document_id,
            "page_id": page.id,
            "page_number": page.page_number,
            "drawing_number": page.drawing_number,
            "takeoff_item_id": item.id,
            "condition_id": item.condition_id,
            "level_id": item.level_id,
            "assembly_id": item.assembly_id,
            "product_id": product_id,
            "scale_text": page.scale_text,
            "pixels_per_foot": page.pixels_per_foot,
            "scale_source": page.scale_source,
            "scale_verified": page.scale_verified,
            "pitch": eff_pitch,
            "measurement_method": method,
            "edge_role": eff_role,
            "scope": item.scope,
            "parapet_height_ft": eff_parapet_ht,
            "waste_source": waste_source,
            "rule_profile_id": rule_profile.id,
            "rule_version": rule_profile.version,
            "pending_reasons": list(item_pending or []),
        }
        if extra:
            refs.update(extra)
        return refs

    base_formula = (
        f"PENDING({', '.join(base_pending)})"
        if base_pending
        else (
            f"({gross_qty} - {deductions_qty}) * {factor}x * (1 + {item_waste_pct}%)"
            if item.kind != "count"
            else f"count({int(net_qty or 0)}) * (1 + {item_waste_pct}%)"
        )
    )

    snapshots: list[RoofCalculationResult] = []
    base_snap = RoofCalculationResult(
        project_id=item.project_id,
        page_id=page.id,
        takeoff_item_id=item.id,
        level_id=item.level_id,
        assembly_id=item.assembly_id,
        rule_profile_id=rule_profile.id,
        rule_version=rule_profile.version,
        material_name=cond.name if cond else item.kind,
        unit=unit,
        gross_quantity=gross_qty,
        deductions_quantity=deductions_qty,
        net_quantity=net_qty,
        slope_factor=factor,
        surface_quantity=surf_qty,
        waste_pct=item_waste_pct,
        waste_quantity=base_waste_qty,
        total_quantity=base_total_qty,
        formula=base_formula,
        source_refs=_source_refs(item_pending=base_pending),
        approval_status=base_status,
    )
    db.add(base_snap)
    snapshots.append(base_snap)

    # --- Flat Roof Parapet Upturn & Return Calculation ---
    if item.kind == "linear" and (eff_role or "").lower() == "parapet":
        parapet_pending: list[str] = []
        if missing_scale:
            parapet_pending.append("missing_scale")
        if eff_parapet_ht is None:
            parapet_pending.append("missing_parapet_height")
            issue_specs.append((
                "missing_parapet_height",
                "warning",
                f"Missing parapet height for {cond.name if cond else 'Parapet run'}",
                "Parapet linear run cannot compute parapet membrane upturn SF without height.",
                "Set parapet_height_ft on the item, condition, or RoofLevel.",
            ))
        ok_return, return_ft = _extract_parapet_return_ft(rule_profile)
        if not ok_return:
            parapet_pending.append("unconfirmed_rule:parapet_membrane_upturn_return")
            issue_specs.append((
                "unconfirmed_rule",
                "warning",
                "Confirm parapet_membrane_upturn_return rule",
                "Parapet membrane upturn/return calculation requires estimator confirmation of parapet_membrane_upturn_return.",
                "Confirm parapet_membrane_upturn_return in Roofing Rules.",
            ))

        upturn_net: float | None = None
        upturn_waste: float | None = None
        upturn_total: float | None = None
        if not parapet_pending and net_qty is not None and eff_parapet_ht is not None:
            eff_height = float(eff_parapet_ht) + return_ft
            upturn_net = round(net_qty * eff_height, 3)
            upturn_waste = round(upturn_net * (item_waste_pct / 100.0), 3)
            upturn_total = round(upturn_net + upturn_waste, 3)
            upturn_formula = f"{net_qty} LF * ({eff_parapet_ht}' + {round(return_ft, 3)}') * (1 + {item_waste_pct}%)"
        else:
            upturn_formula = f"PENDING({', '.join(parapet_pending)})"

        parapet_snap = RoofCalculationResult(
            project_id=item.project_id,
            page_id=page.id,
            takeoff_item_id=item.id,
            level_id=item.level_id,
            assembly_id=item.assembly_id,
            rule_profile_id=rule_profile.id,
            rule_version=rule_profile.version,
            material_name=f"{cond.name if cond else 'Parapet'} — Membrane Upturn & Return",
            unit="SF",
            gross_quantity=upturn_net,
            deductions_quantity=0.0,
            net_quantity=upturn_net,
            slope_factor=1.0,
            surface_quantity=upturn_net,
            waste_pct=item_waste_pct,
            waste_quantity=upturn_waste,
            total_quantity=upturn_total,
            formula=upturn_formula,
            source_refs=_source_refs(
                item_pending=parapet_pending,
                extra={"measurement_method": "parapet_upturn_return", "return_ft": round(return_ft, 4) if ok_return else None},
            ),
            approval_status="pending_review" if parapet_pending else "draft",
        )
        db.add(parapet_snap)
        snapshots.append(parapet_snap)
        for pr in parapet_pending:
            if pr not in pending_reasons:
                pending_reasons.append(pr)

    # --- Material Assembly Layer Explosion ---
    if assembly and layers and item.kind in ("area", "linear"):
        applicable_roles = _AREA_LAYER_ROLES if item.kind == "area" else _LINEAR_LAYER_ROLES
        for layer in layers:
            role = (layer.role or "").lower()
            if role not in applicable_roles:
                continue
            prod = products_by_id.get(layer.product_id) if layer.product_id else None
            layer_pending: list[str] = list(base_pending)

            # Enforce [CONFIRM] rule governance for tapered insulation or layer.rule_key
            governed_key = layer.rule_key or _ROLE_TO_RULE_KEY.get(role)
            if role == "ice_water_shield" and item.kind == "linear" and not governed_key:
                governed_key = "ice_water_shield_width"
            if governed_key:
                ok_r, _, _, _ = evaluate_rule(rule_profile, governed_key)
                if not ok_r:
                    layer_pending.append(f"unconfirmed_rule:{governed_key}")
                    issue_specs.append((
                        "unconfirmed_rule",
                        "warning",
                        f"Confirm rule '{governed_key}' for {layer.material_name}",
                        f"Assembly '{assembly.code}' layer '{layer.material_name}' relies on unconfirmed rule '{governed_key}'.",
                        f"Confirm '{governed_key}' in Roofing Rules before ordering.",
                    ))

            # Determine base quantity for this layer in target unit
            layer_unit = (prod.unit if prod and prod.unit else ("SF" if item.kind == "area" else "LF"))
            layer_base_qty = surf_qty
            if role == "ice_water_shield" and item.kind == "linear":
                ok_w, w_ft = _extract_ice_water_width_ft(rule_profile)
                if ok_w and w_ft and surf_qty is not None:
                    layer_base_qty = round(surf_qty * w_ft, 3)
                    layer_unit = "SF"
                else:
                    layer_base_qty = None

            waste_pct, waste_source = _resolve_waste_pct(layer, prod, cond, rule_profile)
            cov_per_unit, pkg_unit, cov_expr = product_effective_coverage(prod)
            if prod and cov_per_unit is None:
                layer_pending.append("missing_coverage")
                issue_specs.append((
                    "missing_coverage",
                    "warning",
                    f"Missing coverage data on product '{prod.name}'",
                    f"Product '{prod.name}' has no coverage_qty, roll dimensions, board dimensions, or bundle coverage.",
                    "Edit the RoofProduct to specify verified manufacturer coverage.",
                ))

            w_qty: float | None = None
            t_qty: float | None = None
            o_qty: float | None = None
            if not layer_pending and layer_base_qty is not None:
                w_qty = round(layer_base_qty * (waste_pct / 100.0), 3)
                t_qty = round(layer_base_qty + w_qty, 3)
                if cov_per_unit:
                    o_qty = float(math.ceil(t_qty / cov_per_unit))
                l_formula = f"{layer_base_qty} {layer_unit} * (1 + {waste_pct}%)" + (
                    f" -> ceil(total / [{cov_expr}]) {pkg_unit}" if cov_per_unit else ""
                )
            else:
                l_formula = f"PENDING({', '.join(layer_pending)})"

            layer_snap = RoofCalculationResult(
                project_id=item.project_id,
                page_id=page.id,
                takeoff_item_id=item.id,
                level_id=item.level_id,
                assembly_id=assembly.id,
                product_id=prod.id if prod else None,
                rule_profile_id=rule_profile.id,
                rule_version=rule_profile.version,
                material_name=f"{assembly.code}: {layer.material_name}",
                unit=layer_unit,
                gross_quantity=gross_qty,
                deductions_quantity=deductions_qty,
                net_quantity=net_qty,
                slope_factor=factor,
                surface_quantity=layer_base_qty,
                waste_pct=waste_pct,
                waste_quantity=w_qty,
                total_quantity=t_qty,
                coverage_per_unit=cov_per_unit,
                packaging_unit=pkg_unit,
                order_quantity=o_qty,
                formula=l_formula,
                source_refs=_source_refs(
                    product_id=prod.id if prod else None,
                    waste_source=waste_source,
                    item_pending=layer_pending,
                    extra={"layer_id": layer.id, "layer_role": role, "measurement_method": f"assembly_layer:{role}"},
                ),
                approval_status="pending_review" if (layer_pending or (prod is not None and o_qty is None)) else "draft",
            )
            db.add(layer_snap)
            snapshots.append(layer_snap)
            for pr in layer_pending:
                if pr not in pending_reasons:
                    pending_reasons.append(pr)

    # Set item status cleanly without ever auto-approving
    item.approval_status = "pending_review" if (base_pending or pending_reasons) else "draft"

    # Sync item-scoped Phase 3 ReviewIssues
    active_issue_types = {spec[0] for spec in issue_specs}
    for itype, sev, title, desc, action in issue_specs:
        _upsert_calc_issue(
            db,
            project_id=item.project_id,
            document_id=page.document_id,
            page_id=page.id,
            takeoff_item_id=item.id,
            assembly_id=item.assembly_id,
            rule_profile_id=rule_profile.id,
            issue_type=itype,
            severity=sev,
            title=title,
            description=desc,
            required_action=action,
            source_evidence={"page_number": page.page_number, "pending_reasons": pending_reasons},
        )
    _resolve_item_calc_issues(db, project_id=item.project_id, takeoff_item_id=item.id, active_types=active_issue_types)

    return snapshots, pending_reasons


def recalculate_project_takeoff(
    db: Session,
    project_id: str,
    *,
    org_id: str,
    actor_email: str = "system",
) -> dict[str, Any]:
    """Recalculate all non-approved active items across a Roofing project with edge deduplication,
    overlap checks, historical snapshot preservation, and approval-lock enforcement."""
    rule_profile = get_effective_project_rule_profile(db, org_id=org_id, project_id=project_id, actor_email=actor_email)
    pages = (
        db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.project_id == project_id,
            RoofDocumentPage.archived_at.is_(None),
            RoofDocumentPage.is_superseded.is_(False),
        )
        .all()
    )
    conds = {c.id: c for c in db.query(RoofCondition).filter(RoofCondition.project_id == project_id).all()}
    cond_roles = {cid: c.edge_role for cid, c in conds.items()}
    levels = {l.id: l for l in db.query(RoofLevel).filter(RoofLevel.project_id == project_id).all()}
    assemblies = {a.id: a for a in db.query(RoofAssembly).filter(RoofAssembly.project_id == project_id).all()}
    layers_by_asm: dict[str, list[RoofMaterialLayer]] = {}
    for layer in (
        db.query(RoofMaterialLayer)
        .join(RoofAssembly, RoofMaterialLayer.assembly_id == RoofAssembly.id)
        .filter(RoofAssembly.project_id == project_id)
        .order_by(RoofMaterialLayer.layer_order, RoofMaterialLayer.created_at)
        .all()
    ):
        layers_by_asm.setdefault(layer.assembly_id, []).append(layer)
    products_by_id = {p.id: p for p in db.query(RoofProduct).filter(RoofProduct.org_id == org_id).all()}

    recalculated_items = 0
    approved_locked_items = 0
    all_pending_reasons: set[str] = set()
    all_snapshots: list[RoofCalculationResult] = []
    overlapping_planes_count = 0

    for page in pages:
        items = (
            db.query(RoofTakeoffItem)
            .filter(
                RoofTakeoffItem.page_id == page.id,
                RoofTakeoffItem.deleted_at.is_(None),
                RoofTakeoffItem.approval_status != "rejected",
            )
            .order_by(RoofTakeoffItem.created_at)
            .all()
        )
        dedup = deduplicate_shared_edges(items, page.pixels_per_foot, cond_edge_roles=cond_roles)
        overlaps = detect_overlapping_planes(items, page.pixels_per_foot)
        overlapping_planes_count += len(overlaps)
        for ov in overlaps:
            _upsert_calc_issue(
                db,
                project_id=project_id,
                document_id=page.document_id,
                page_id=page.id,
                takeoff_item_id=ov["item_b_id"],
                assembly_id=None,
                rule_profile_id=rule_profile.id,
                issue_type="conflicting_info",
                severity="warning",
                title=f"Overlapping roof plane geometry ({ov['overlap_sqft']} SF overlap)",
                description=f"Roof plane overlaps another polygon by {ov['overlap_sqft']} SF on {page.drawing_number}.",
                required_action="Adjust vertices or assign distinct scopes/levels to avoid double-counting.",
                source_evidence=ov,
            )

        for it in items:
            if it.approval_status == "approved":
                approved_locked_items += 1
                if it.rule_version and it.rule_version != rule_profile.version:
                    _upsert_calc_issue(
                        db,
                        project_id=project_id,
                        document_id=page.document_id,
                        page_id=page.id,
                        takeoff_item_id=it.id,
                        assembly_id=it.assembly_id,
                        rule_profile_id=rule_profile.id,
                        issue_type="conflicting_info",
                        severity="warning",
                        title=f"Approved item pinned to older rule v{it.rule_version} (current v{rule_profile.version})",
                        description="Rule profile changed after this item was approved; approved values were preserved.",
                        required_action="Unlock item to recalculate under current rule version or leave locked.",
                        source_evidence={"item_rule_version": it.rule_version, "current_rule_version": rule_profile.version},
                    )
                continue

            cond = conds.get(it.condition_id)
            lvl = levels.get(it.level_id) if it.level_id else (levels.get(cond.level_id) if cond and cond.level_id else None)
            asm_id = it.assembly_id or (cond.assembly_id if cond else None)
            asm = assemblies.get(asm_id) if asm_id else None
            snaps, reasons = calculate_item_snapshots(
                db,
                page=page,
                item=it,
                cond=cond,
                level=lvl,
                assembly=asm,
                layers=layers_by_asm.get(asm.id, []) if asm else [],
                products_by_id=products_by_id,
                rule_profile=rule_profile,
                dedup_info=dedup.get(it.id),
            )
            all_snapshots.extend(snaps)
            all_pending_reasons.update(reasons)
            recalculated_items += 1

    record_audit_event(
        db,
        org_id=org_id,
        project_id=project_id,
        entity_type="calculation",
        entity_id=project_id,
        action="recalculated",
        actor_email=actor_email,
        after_state={
            "rule_version": rule_profile.version,
            "recalculated_items": recalculated_items,
            "approved_locked_items": approved_locked_items,
            "snapshots_created": len(all_snapshots),
            "pending_reasons": sorted(all_pending_reasons),
        },
    )
    open_issues = (
        db.query(RoofReviewIssue)
        .filter(RoofReviewIssue.project_id == project_id, RoofReviewIssue.status == "open")
        .count()
    )
    return {
        "project_id": project_id,
        "rule_profile_id": rule_profile.id,
        "rule_version": rule_profile.version,
        "recalculated_items": recalculated_items,
        "approved_locked_items": approved_locked_items,
        "snapshots_created": len(all_snapshots),
        "overlapping_planes": overlapping_planes_count,
        "pending_reasons": sorted(all_pending_reasons),
        "open_issues_count": open_issues,
    }
