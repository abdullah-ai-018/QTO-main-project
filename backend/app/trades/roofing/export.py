"""Roofing BOQ aggregation, 9-sheet Excel workbook generation, CSV export, and TradeModule adapters.

Rules enforced:
- Categories: Pitched Roof, Flat / Low-Slope Roof, Roof Accessories, Flashing and Edge Metal,
  Insulation and Cover Board, Demolition and Disposal.
- Items with status `pending`, `rejected`, or scope `existing_to_remain` are NEVER included in
  final approved BOQ totals or material order quantities.
- Missing product coverage never produces fabricated order quantities (`order_quantity = None`).
- Export retains the 9-sheet workbook structure and marks formula-injection safety via `safe_cell`.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core import trade_scope
from app.models import Classification, Project, Sheet, TakeoffItem
from app.services.exports import safe_cell
from app.trades.roofing.calculations import compute_product_order_quantity
from app.trades.roofing.models import (
    RoofingAssembly,
    RoofingCalculation,
    RoofingItemConfig,
    RoofingLevel,
    RoofingMaterialLayer,
    RoofingProduct,
    RoofingReviewIssue,
    RoofingSheetMeta,
)
from app.trades.roofing.rules import (
    CONFIRM_RULE_DEFINITIONS,
    CONDITION_TYPE_MAP,
    ensure_company_rule_profile,
    get_effective_project_rule_profile,
)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

BOQ_CATEGORIES: tuple[str, ...] = (
    "Pitched Roof",
    "Flat / Low-Slope Roof",
    "Roof Accessories",
    "Flashing and Edge Metal",
    "Insulation and Cover Board",
    "Demolition and Disposal",
)

_INSULATION_ROLES = {"insulation", "cover_board", "tapered_insulation", "vapor_barrier"}
_FLASHING_ROLES = {"flashing", "coping", "drip_edge", "termination", "counter_flashing"}
_PITCHED_ROLES = {"shingle", "underlayment", "ice_water_shield", "starter", "rake_board"}


def classify_boq_category(
    *,
    scope: str,
    kind: str,
    edge_role: str | None,
    layer_role: str | None,
    roof_system: str | None,
    material_name: str,
    component_key: str | None,
    slope_factor: float,
) -> str:
    low = (material_name or "").lower()
    erole = (edge_role or "").lower()
    lrole = (layer_role or "").lower()
    ckey = (component_key or "").lower()

    if (scope or "").lower() == "demo" or lrole == "tear_off" or "tear-off" in low or "demolition" in low:
        return "Demolition and Disposal"

    if lrole in _INSULATION_ROLES or any(
        k in low for k in ("polyiso", "insulation", "cover board", "coverboard", "vapor barrier", "tapered")
    ):
        return "Insulation and Cover Board"

    if (
        erole in ("flashing", "parapet", "counter_flashing", "coping", "drip_edge", "gutter", "fascia")
        or lrole in _FLASHING_ROLES
        or ckey == "parapet_membrane"
        or any(k in low for k in ("flashing", "coping", "termination bar", "drip edge", "reglet", "counter", "parapet"))
    ):
        return "Flashing and Edge Metal"

    if kind == "count" or ckey == "downspout" or lrole in ("fastener", "adhesive", "downspout", "scupper", "stack", "drain") or any(
        k in low for k in ("drain", "scupper", "skylight", "hatch", "vent", "curb", "pipe boot", "walkway", "crush", "downspout", "stack")
    ):
        return "Roof Accessories"

    if (
        (roof_system or "").lower() == "pitched"
        or lrole in _PITCHED_ROLES
        or erole in ("ridge", "hip", "valley", "rake", "eave", "rake_board", "starter")
        or slope_factor > 1.0
        or ckey in ("ice_water_shield", "soffit")
        or any(k in low for k in ("shingle", "ridge cap", "ice & water", "ice and water", "underlayment", "starter", "soffit", "rake"))
    ):
        return "Pitched Roof"

    return "Flat / Low-Slope Roof"


def build_roofing_boq(db: Session, project_id: str) -> dict[str, Any]:
    proj = db.get(Project, project_id)
    if not proj:
        raise ValueError(f"Project {project_id} not found")

    rule_profile = get_effective_project_rule_profile(db, org_id=proj.org_id, project_id=project_id, actor_email="system")
    if not rule_profile:
        rule_profile = ensure_company_rule_profile(db, proj.org_id, actor_email="system")

    sheets = {s.id: s for s in db.query(Sheet).filter(Sheet.project_id == project_id).all()}
    metas = {m.sheet_id: m for m in db.query(RoofingSheetMeta).filter(RoofingSheetMeta.project_id == project_id).all()}
    levels = {l.id: l for l in db.query(RoofingLevel).filter(RoofingLevel.project_id == project_id).all()}
    assemblies = {a.id: a for a in db.query(RoofingAssembly).filter(RoofingAssembly.project_id == project_id).all()}
    products = {p.id: p for p in db.query(RoofingProduct).filter(RoofingProduct.org_id == proj.org_id).all()}
    layers = {
        ly.id: ly
        for ly in db.query(RoofingMaterialLayer)
        .join(RoofingAssembly, RoofingMaterialLayer.assembly_id == RoofingAssembly.id)
        .filter(RoofingAssembly.project_id == project_id)
        .all()
    }
    configs = {c.item_id: c for c in db.query(RoofingItemConfig).filter(RoofingItemConfig.project_id == project_id).all()}
    conds = {
        c.id: c
        for c in trade_scope.conditions_of(
            db.query(Classification).filter(Classification.project_id == project_id),
            "roofing",
        ).all()
    }
    items_all = (
        trade_scope.items_of(
            db.query(TakeoffItem)
            .join(Sheet, Sheet.id == TakeoffItem.sheet_id)
            .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None)),
            "roofing",
        )
        .order_by(TakeoffItem.created_at)
        .all()
    )
    items_by_id = {it.id: it for it in items_all}

    all_calcs = (
        db.query(RoofingCalculation)
        .filter(RoofingCalculation.project_id == project_id)
        .order_by(RoofingCalculation.calculated_at.desc())
        .all()
    )
    active_calcs = [c for c in all_calcs if c.calc_status not in ("stale", "invalidated")]

    items_with_layers: set[str] = {
        c.item_id for c in active_calcs if str(c.component_key or "").startswith("layer:")
    }

    lines: list[dict[str, Any]] = []
    for c in active_calcs:
        it = items_by_id.get(c.item_id)
        if not it:
            continue
        cfg = configs.get(it.id)
        if (cfg and cfg.approval_status == "rejected") or c.calc_status == "rejected":
            continue
        sheet = sheets.get(c.sheet_id)
        meta = metas.get(c.sheet_id)
        if meta and meta.is_superseded:
            continue

        lvl = levels.get(c.level_id or (cfg.level_id if cfg else None) or "")
        asm = assemblies.get(c.assembly_id or (cfg.assembly_id if cfg else None) or "")
        prod = products.get(c.product_id or "")
        refs = dict(c.source_refs or {})
        layer_id = refs.get("layer_id")
        layer = layers.get(layer_id) if layer_id else None
        layer_role = refs.get("layer_role") or (layer.role if layer else None)
        scope = c.scope or (cfg.scope if cfg else "new") or "new"
        edge_role = refs.get("edge_role") or (cfg.edge_role if cfg else None)
        roof_system = (asm.roof_system if asm else None) or (lvl.roof_system if lvl else None) or (meta.roof_system if meta else None)

        pending_reasons = list(c.pending_reasons or [])
        if asm and not asm.verified and "unverified_assembly" not in pending_reasons:
            pending_reasons.append("unverified_assembly")
        if prod and (not prod.coverage_verified or not c.coverage_per_unit) and "missing_coverage" not in pending_reasons:
            pending_reasons.append("missing_coverage")

        is_pending = bool(c.calc_status == "pending" or pending_reasons or c.total_quantity is None)
        is_existing = scope == "existing_to_remain"
        include_in_approved_totals = bool(not is_pending and not is_existing and c.calc_status in ("confirmed", "approved"))

        safe_order_qty = (
            compute_product_order_quantity(float(c.total_quantity), float(c.coverage_per_unit or 0.0), prod)
            if include_in_approved_totals and c.total_quantity is not None
            else None
        )

        cat = c.category or classify_boq_category(
            scope=scope,
            kind=it.kind,
            edge_role=edge_role,
            layer_role=layer_role,
            roof_system=roof_system,
            material_name=c.material_name,
            component_key=c.component_key,
            slope_factor=float(c.slope_factor or 1.0),
        )

        is_layer_row = str(c.component_key or "").startswith("layer:")
        include_in_material = bool((is_layer_row or it.id not in items_with_layers) and not is_existing)
        cond = conds.get(it.classification_id)
        cond_meta = CONDITION_TYPE_MAP.get(cfg.condition_type if cfg else "", {})
        plane_label = f"{cond_meta.get('label', it.kind)} · {(cond.name if cond else '') or it.id[:6]}"

        lines.append({
            "calc_id": c.id,
            "item_id": it.id,
            "sheet_id": c.sheet_id,
            "sheet_number": (meta.drawing_number if meta else "") or (sheet.number if sheet else "") or f"P-{(sheet.page_index + 1) if sheet else 1}",
            "sheet_title": (meta.extracted_title if meta else "") or (sheet.title if sheet else "") or "",
            "category": cat,
            "level_id": lvl.id if lvl else None,
            "level_name": f"{lvl.code} · {lvl.name}".strip(" ·") if lvl else "Unassigned Level",
            "roof_plane_label": plane_label,
            "kind": it.kind,
            "component_key": c.component_key,
            "assembly_id": asm.id if asm else None,
            "assembly_code": asm.code if asm else "",
            "assembly_name": asm.name if asm else "",
            "assembly_verified": bool(asm.verified) if asm else True,
            "material_name": c.material_name or plane_label,
            "scope": scope,
            "edge_role": edge_role,
            "pitch": refs.get("pitch") or (cfg.pitch if cfg else None) or (meta.default_pitch if meta else None) or "",
            "gross_quantity": round(float(c.gross_quantity), 3) if c.gross_quantity is not None else None,
            "deduction_quantity": round(float(c.deductions_quantity or 0.0), 3),
            "net_quantity": round(float(c.net_quantity), 3) if c.net_quantity is not None else None,
            "slope_factor": round(float(c.slope_factor or 1.0), 4),
            "surface_quantity": round(float(c.surface_quantity), 3) if c.surface_quantity is not None else None,
            "waste_pct": round(float(c.waste_pct), 2) if c.waste_pct is not None else None,
            "waste_quantity": round(float(c.waste_quantity), 3) if c.waste_quantity is not None else None,
            "total_quantity": round(float(c.total_quantity), 3) if c.total_quantity is not None else None,
            "unit": c.unit,
            "product_id": prod.id if prod else None,
            "product_name": prod.name if prod else "",
            "manufacturer": prod.manufacturer if prod else "",
            "coverage_per_unit": c.coverage_per_unit,
            "packaging_unit": c.packaging_unit or (prod.packaging_unit if prod else "unit"),
            "order_quantity": safe_order_qty,
            "rule_version": c.rule_version,
            "calc_status": c.calc_status,
            "is_pending": is_pending,
            "is_existing_to_remain": is_existing,
            "include_in_approved_totals": include_in_approved_totals,
            "pending_reasons": pending_reasons,
            "missing_inputs": list(c.missing_inputs or []),
            "include_in_material": include_in_material,
            "formula": c.formula or "",
            "calculated_at": c.calculated_at.isoformat() if c.calculated_at else "",
        })

    # Final approved & confirmed totals by unit (STRICTLY excludes Pending, E.T.R., and redundant exploded base rows)
    final_approved_totals: dict[str, float] = defaultdict(float)
    final_order_totals: dict[str, float] = defaultdict(float)
    for ln in lines:
        if ln["include_in_approved_totals"] and ln["include_in_material"] and ln["total_quantity"] is not None:
            final_approved_totals[ln["unit"]] += float(ln["total_quantity"])
            if ln["order_quantity"] is not None:
                final_order_totals[f"{ln['material_name']} ({ln['packaging_unit']})"] += float(ln["order_quantity"])

    def _group_by(key_fn) -> list[dict[str, Any]]:
        buckets: dict[str, dict[str, Any]] = {}
        for ln in lines:
            k = key_fn(ln)
            b = buckets.setdefault(k, {
                "group": k,
                "line_count": 0,
                "pending_count": 0,
                "confirmed_count": 0,
                "approved_count": 0,
                "existing_to_remain_count": 0,
                "totals_by_unit": defaultdict(float),
            })
            b["line_count"] += 1
            if ln["is_pending"]:
                b["pending_count"] += 1
            if ln["is_existing_to_remain"]:
                b["existing_to_remain_count"] += 1
            if ln["calc_status"] == "confirmed":
                b["confirmed_count"] += 1
            if ln["calc_status"] == "approved":
                b["approved_count"] += 1
            if ln["include_in_approved_totals"] and ln["total_quantity"] is not None and ln["include_in_material"]:
                b["totals_by_unit"][ln["unit"]] += float(ln["total_quantity"])
        return [{**b, "totals_by_unit": {u: round(v, 2) for u, v in b["totals_by_unit"].items()}} for b in buckets.values()]

    mat_buckets: dict[tuple, dict[str, Any]] = {}
    for ln in lines:
        if not ln["include_in_material"]:
            continue
        mkey = (
            ln["material_name"], ln["unit"], ln["product_name"], ln["manufacturer"],
            ln["coverage_per_unit"] or 0.0, ln["packaging_unit"], ln["category"], ln["scope"],
        )
        mb = mat_buckets.setdefault(mkey, {
            "category": ln["category"],
            "scope": ln["scope"],
            "material_name": ln["material_name"],
            "unit": ln["unit"],
            "product_name": ln["product_name"],
            "manufacturer": ln["manufacturer"],
            "coverage_per_unit": ln["coverage_per_unit"],
            "packaging_unit": ln["packaging_unit"],
            "line_count": 0,
            "net_quantity": 0.0,
            "waste_quantity": 0.0,
            "total_quantity": 0.0,
            "has_pending": False,
            "pending_reasons": set(),
            "rule_versions": set(),
            "calc_statuses": set(),
        })
        mb["line_count"] += 1
        mb["rule_versions"].add(ln["rule_version"])
        mb["calc_statuses"].add(ln["calc_status"])
        if ln["is_pending"] or ln["total_quantity"] is None:
            mb["has_pending"] = True
            mb["pending_reasons"].update(ln["pending_reasons"] or ["pending"])
        else:
            mb["net_quantity"] += float(ln["surface_quantity"] or ln["net_quantity"] or 0.0)
            mb["waste_quantity"] += float(ln["waste_quantity"] or 0.0)
            mb["total_quantity"] += float(ln["total_quantity"] or 0.0)

    material_breakdown: list[dict[str, Any]] = []
    for mb in mat_buckets.values():
        cov = mb["coverage_per_unit"]
        prod_obj = next(
            (
                p for p in products.values()
                if p.name == mb["product_name"] and (p.manufacturer or "") == (mb["manufacturer"] or "")
            ),
            None,
        )
        can_order = bool(cov and cov > 0 and mb["product_name"] and prod_obj and prod_obj.coverage_verified and not mb["has_pending"])
        order_qty = compute_product_order_quantity(mb["total_quantity"], cov, prod_obj) if can_order else None
        material_breakdown.append({
            "category": mb["category"],
            "scope": mb["scope"],
            "material_name": mb["material_name"],
            "unit": mb["unit"],
            "product_name": mb["product_name"] or "Unlinked (no product)",
            "manufacturer": mb["manufacturer"],
            "coverage_per_unit": cov,
            "packaging_unit": mb["packaging_unit"],
            "line_count": mb["line_count"],
            "net_quantity": None if mb["has_pending"] else round(mb["net_quantity"], 2),
            "waste_quantity": None if mb["has_pending"] else round(mb["waste_quantity"], 2),
            "total_quantity": None if mb["has_pending"] else round(mb["total_quantity"], 2),
            "order_quantity": order_qty,
            "is_pending": mb["has_pending"] or not can_order,
            "pending_reasons": sorted(mb["pending_reasons"]) + ([] if cov or not mb["product_name"] else ["missing_coverage"]),
            "rule_versions": sorted(mb["rule_versions"]),
            "calc_statuses": sorted(mb["calc_statuses"]),
        })

    open_issues = (
        db.query(RoofingReviewIssue)
        .filter(RoofingReviewIssue.project_id == project_id, RoofingReviewIssue.status == "open")
        .order_by(RoofingReviewIssue.created_at.desc())
        .all()
    )

    rules_merged = dict(rule_profile.rules or {})
    rule_rows: list[dict[str, Any]] = []
    for rdef in CONFIRM_RULE_DEFINITIONS:
        rstate = rules_merged.get(rdef["key"], {})
        rule_rows.append({
            "key": rdef["key"],
            "label": rdef["label"],
            "category": rdef["category"],
            "status": rstate.get("status") or "pending_confirmation",
            "value": rstate.get("value"),
            "unit": rstate.get("unit"),
            "confirmed_by": rstate.get("confirmed_by"),
            "confirmed_at": rstate.get("confirmed_at"),
            "note": rstate.get("note") or "",
        })

    traceability_rows = [
        {
            "calc_id": c.id,
            "item_id": c.item_id,
            "sheet_number": (metas[c.sheet_id].drawing_number if c.sheet_id in metas else "") or c.sheet_id[:8],
            "component_key": c.component_key,
            "material_name": c.material_name,
            "unit": c.unit,
            "gross_quantity": c.gross_quantity,
            "deductions_quantity": c.deductions_quantity,
            "net_quantity": c.net_quantity,
            "slope_factor": c.slope_factor,
            "surface_quantity": c.surface_quantity,
            "waste_pct": c.waste_pct,
            "waste_quantity": c.waste_quantity,
            "total_quantity": c.total_quantity,
            "order_quantity": c.order_quantity if c.calc_status in ("confirmed", "approved") and not c.pending_reasons else None,
            "coverage_per_unit": c.coverage_per_unit,
            "rule_version": c.rule_version,
            "calc_status": c.calc_status,
            "formula": c.formula,
            "source_refs": c.source_refs or {},
            "calculated_at": c.calculated_at.isoformat() if c.calculated_at else "",
        }
        for c in all_calcs
    ]

    approved_items_count = sum(1 for it in items_all if (configs.get(it.id) and configs[it.id].approval_status == "approved"))
    confirmed_items_count = sum(1 for it in items_all if (configs.get(it.id) and configs[it.id].approval_status == "confirmed"))
    pending_items_count = sum(1 for it in items_all if (not configs.get(it.id) or configs[it.id].approval_status == "pending"))
    rejected_items_count = sum(1 for it in items_all if (configs.get(it.id) and configs[it.id].approval_status == "rejected"))

    return {
        "project": {
            "id": proj.id,
            "name": proj.name,
            "client": proj.client or "",
            "address": proj.address or "",
            "bid_due_date": str(proj.bid_due_date or ""),
            "status": proj.status,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "rule_profile_id": rule_profile.id,
            "rule_version": rule_profile.version,
        },
        "summary": {
            "total_items": len(items_all),
            "approved_items": approved_items_count,
            "confirmed_items": confirmed_items_count,
            "pending_items": pending_items_count,
            "rejected_items": rejected_items_count,
            "total_boq_lines": len(lines),
            "pending_boq_lines": sum(1 for ln in lines if ln["is_pending"]),
            "approved_boq_lines": sum(1 for ln in lines if ln["calc_status"] == "approved"),
            "existing_to_remain_lines": sum(1 for ln in lines if ln["is_existing_to_remain"]),
            "stale_historical_snapshots": sum(1 for c in all_calcs if c.calc_status in ("stale", "invalidated")),
            "open_issues_count": len(open_issues),
            "unconfirmed_rules_count": sum(1 for r in rule_rows if r["status"] != "confirmed"),
            "final_approved_totals": {u: round(v, 2) for u, v in final_approved_totals.items()},
            "final_order_totals": {k: round(v, 2) for k, v in final_order_totals.items()},
        },
        "groups": {
            "by_category": _group_by(lambda ln: ln["category"]),
            "by_level": _group_by(lambda ln: ln["level_name"]),
            "by_plane": _group_by(lambda ln: ln["roof_plane_label"]),
            "by_assembly": _group_by(lambda ln: f"{ln['assembly_code']} · {ln['assembly_name']}".strip(" ·") or "No Assembly"),
            "by_scope": _group_by(lambda ln: ln["scope"]),
        },
        "lines": lines,
        "material_breakdown": material_breakdown,
        "pending_items": [ln for ln in lines if ln["is_pending"]],
        "open_issues": [
            {
                "id": iss.id,
                "sheet_number": metas[iss.sheet_id].drawing_number if iss.sheet_id and iss.sheet_id in metas else "",
                "issue_type": iss.issue_type,
                "severity": iss.severity,
                "title": iss.title,
                "description": iss.description,
                "required_action": iss.required_action,
                "status": iss.status,
            }
            for iss in open_issues
        ],
        "traceability": traceability_rows,
        "rules": rule_rows,
    }


def export_roof_boq_csv(boq: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Category", "Sheet", "Level", "Roof Plane", "Assembly", "Material", "Scope", "Pitch",
        "Gross Qty", "Deduction", "Net Qty", "Slope Factor", "Surface Qty",
        "Waste %", "Waste Qty", "Total Qty", "Roofing Squares", "Order Qty", "Unit",
        "Product", "Manufacturer", "Coverage", "Packaging",
        "Rule Version", "Calc Status", "Pending Reasons", "Formula",
    ])
    for ln in boq.get("lines", []):
        sq = round(float(ln["total_quantity"]) / 100.0, 2) if (ln["kind"] in ("polygon", "area") and not ln["is_pending"] and ln["total_quantity"] is not None) else ""
        writer.writerow([
            safe_cell(ln["category"]), safe_cell(ln["sheet_number"]), safe_cell(ln["level_name"]),
            safe_cell(ln["roof_plane_label"]),
            safe_cell(f"{ln['assembly_code']} {ln['assembly_name']}".strip()),
            safe_cell(ln["material_name"]), safe_cell(ln["scope"]), safe_cell(ln["pitch"]),
            ln["gross_quantity"], ln["deduction_quantity"], ln["net_quantity"], ln["slope_factor"], ln["surface_quantity"],
            ln["waste_pct"] if ln["waste_pct"] is not None else "PENDING",
            ln["waste_quantity"] if not ln["is_pending"] else "PENDING",
            ln["total_quantity"] if not ln["is_pending"] else "PENDING",
            sq,
            ln["order_quantity"] if ln["order_quantity"] is not None else ("PENDING" if ln["is_pending"] or ln["product_name"] else ""),
            safe_cell(ln["unit"]),
            safe_cell(ln["product_name"]), safe_cell(ln["manufacturer"]),
            ln["coverage_per_unit"] or "", safe_cell(ln["packaging_unit"]),
            f"v{ln['rule_version']}", safe_cell(ln["calc_status"]),
            safe_cell("; ".join(ln["pending_reasons"])), safe_cell(ln["formula"]),
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def export_roof_xlsx_boq(boq: dict[str, Any]) -> bytes:
    """Generate the 9-sheet professional Roofing BOQ Excel workbook."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    NAVY_FILL = PatternFill("solid", fgColor="141A23")
    GOLD_FILL = PatternFill("solid", fgColor="FCE011")
    SUBHDR_FILL = PatternFill("solid", fgColor="212B38")
    PENDING_FILL = PatternFill("solid", fgColor="FEF3C7")
    APPROVED_FILL = PatternFill("solid", fgColor="DCFCE7")
    ETR_FILL = PatternFill("solid", fgColor="E2E8F0")
    THIN_SIDE = Side(style="thin", color="CBD5E1")
    THIN_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
    TITLE_FONT = Font(bold=True, size=14, color="FCE011")
    SUBTITLE_FONT = Font(size=10, color="E2E8F0")
    HDR_FONT = Font(bold=True, size=10, color="FFFFFF")
    TEXT_FONT = Font(size=10, color="0F172A")
    BOLD_FONT = Font(bold=True, size=10, color="0F172A")
    WARN_FONT = Font(bold=True, size=10, color="B45309")
    OK_FONT = Font(bold=True, size=10, color="15803D")

    def _style_banner(ws, title: str, subtitle: str, col_count: int) -> None:
        ws.append([title])
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(col_count, 2))
        c1 = ws.cell(row=1, column=1)
        c1.font = TITLE_FONT
        c1.fill = NAVY_FILL
        c1.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[1].height = 28

        ws.append([subtitle])
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max(col_count, 2))
        c2 = ws.cell(row=2, column=1)
        c2.font = SUBTITLE_FONT
        c2.fill = SUBHDR_FILL
        c2.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[2].height = 20
        ws.append([])

    def _style_header_row(ws, row_idx: int, col_count: int) -> None:
        ws.row_dimensions[row_idx].height = 22
        for col in range(1, col_count + 1):
            c = ws.cell(row=row_idx, column=col)
            c.font = HDR_FONT
            c.fill = NAVY_FILL
            c.alignment = Alignment(horizontal="center" if col >= 8 else "left", vertical="center", wrap_text=True)
            c.border = THIN_BORDER

    def _auto_fit(ws, max_width: int = 44) -> None:
        for col_idx in range(1, ws.max_column + 1):
            col_letter = get_column_letter(col_idx)
            longest = 10
            for r in range(3, ws.max_row + 1):
                val = ws.cell(row=r, column=col_idx).value
                if val is not None:
                    longest = max(longest, min(max_width, len(str(val)) + 3))
            ws.column_dimensions[col_letter].width = longest

    def _write_boq_table(ws, title: str, subtitle: str, rows: list[dict[str, Any]]) -> None:
        headers = [
            "Sheet", "Roof Level", "Roof Plane / Item", "Assembly", "Material / Layer",
            "Scope", "Pitch", "Gross Qty", "Deduction", "Net Qty", "Slope Factor",
            "Surface Qty", "Waste %", "Waste Qty", "Total Qty", "Squares (SQ)",
            "Product", "Coverage", "Order Qty", "Unit", "Status", "Pending Blocker", "Formula",
        ]
        _style_banner(ws, title, subtitle, len(headers))
        ws.append(headers)
        hdr_row = ws.max_row
        _style_header_row(ws, hdr_row, len(headers))
        ws.freeze_panes = f"A{hdr_row + 1}"

        if not rows:
            ws.append(["No items in this category yet."])
            _auto_fit(ws)
            return

        first_data = hdr_row + 1
        for r in rows:
            is_pend = r["is_pending"]
            is_etr = r["is_existing_to_remain"]
            sq = round(float(r["total_quantity"]) / 100.0, 2) if (r["kind"] in ("polygon", "area") and not is_pend and not is_etr and r["total_quantity"] is not None) else None
            ws.append([
                safe_cell(r["sheet_number"]),
                safe_cell(r["level_name"]),
                safe_cell(r["roof_plane_label"]),
                safe_cell(f"{r['assembly_code']} {r['assembly_name']}".strip() or "—"),
                safe_cell(r["material_name"]),
                safe_cell(r["scope"]),
                safe_cell(r["pitch"] or "PENDING"),
                r["gross_quantity"],
                r["deduction_quantity"],
                r["net_quantity"],
                r["slope_factor"],
                r["surface_quantity"],
                r["waste_pct"] if r["waste_pct"] is not None else "PENDING",
                "PENDING" if is_pend else r["waste_quantity"],
                "PENDING" if is_pend else r["total_quantity"],
                sq,
                safe_cell(r["product_name"] or "—"),
                r["coverage_per_unit"],
                r["order_quantity"] if r["order_quantity"] is not None else ("EXISTING (NO ORDER)" if is_etr else ("PENDING" if is_pend or r["product_name"] else "—")),
                safe_cell(r["unit"]),
                safe_cell(r["calc_status"]),
                safe_cell("; ".join(r["pending_reasons"]) if r["pending_reasons"] else "—"),
                safe_cell(r["formula"]),
            ])
            rnum = ws.max_row
            row_fill = PENDING_FILL if is_pend else (ETR_FILL if is_etr else (APPROVED_FILL if r["calc_status"] == "approved" else None))
            for col in range(1, len(headers) + 1):
                c = ws.cell(row=rnum, column=col)
                c.border = THIN_BORDER
                c.font = WARN_FONT if (is_pend and col in (15, 19, 21, 22)) else (OK_FONT if (r["calc_status"] == "approved" and col == 21) else TEXT_FONT)
                if row_fill:
                    c.fill = row_fill
                if col in (8, 9, 10, 12, 14, 15, 16, 18, 19) and isinstance(c.value, (int, float)):
                    c.number_format = "#,##0.00"
                elif col in (11, 13) and isinstance(c.value, (int, float)):
                    c.number_format = "0.00"

        last_data = ws.max_row
        total_row = last_data + 1
        ws.cell(row=total_row, column=1, value="CONFIRMED / APPROVED SUBTOTAL (EXCLUDES PENDING & E.T.R.)").font = BOLD_FONT
        for idx, col in enumerate((8, 10, 12, 14, 15, 19)):
            letter = get_column_letter(col)
            cell = ws.cell(
                row=total_row,
                column=col,
                value=f'=SUMIFS({letter}{first_data}:{letter}{last_data},$U${first_data}:$U${last_data},"<>pending",$F${first_data}:$F${last_data},"<>existing_to_remain")',
            )
            cell.font = BOLD_FONT
            cell.fill = GOLD_FILL if idx in (4, 5) else SUBHDR_FILL
            if idx not in (4, 5):
                cell.font = HDR_FONT
            cell.number_format = "#,##0.00"
            cell.border = THIN_BORDER
        _auto_fit(ws)

    proj = boq["project"]
    summary = boq["summary"]
    lines = boq["lines"]
    project_line = (
        f"Project: {proj['name']} | Client: {proj['client'] or '—'} | "
        f"Rule Profile v{proj['rule_version']} | Exported: {proj['exported_at'][:19]}Z"
    )

    wb = Workbook()

    # 1. Executive Summary
    ws1 = wb.active
    ws1.title = "Executive Summary"
    _style_banner(ws1, "CONTRACTORSLIST PROTAKE — ROOFING BOQ EXECUTIVE SUMMARY", project_line, 5)
    kpi_rows = [
        ("Total Takeoff Items", summary["total_items"], "Active non-deleted roofing takeoff items"),
        ("Approved Items", summary["approved_items"], "Locked approved items (snapshot-verified)"),
        ("Confirmed Items", summary["confirmed_items"], "Deterministic inputs confirmed, ready for final approval"),
        ("Pending / Blocked Items", summary["pending_items"], "Excluded from final approved BOQ totals and material ordering"),
        ("Existing-to-Remain Lines", summary["existing_to_remain_lines"], "Trackable scope excluded from new material ordering"),
        ("Open Estimator Issues", summary["open_issues_count"], "Missing pitch, scale, height, coverage, or AI notices"),
        ("Unconfirmed Rules", summary["unconfirmed_rules_count"], "Company [CONFIRM] rules awaiting estimator sign-off"),
        ("Historical / Stale Snapshots", summary["stale_historical_snapshots"], "Preserved audit trail snapshots"),
    ]
    ws1.append(["Metric", "Count", "Notes"])
    _style_header_row(ws1, ws1.max_row, 3)
    for k, v, note in kpi_rows:
        ws1.append([k, v, note])
    ws1.append([])
    ws1.append(["Final Approved & Confirmed Totals (Excludes Pending & Existing-to-Remain)", "Total Qty", "Unit"])
    _style_header_row(ws1, ws1.max_row, 3)
    for u, tot in summary["final_approved_totals"].items():
        ws1.append([f"Approved + Confirmed ({u})", tot, u])
    ws1.append([])
    ws1.append(["BOQ Category Breakdown", "Lines", "Pending", "Approved", "Confirmed Totals By Unit (excl. Pending/ETR)"])
    _style_header_row(ws1, ws1.max_row, 5)
    for grp in boq["groups"]["by_category"]:
        ws1.append([
            grp["group"], grp["line_count"], grp["pending_count"], grp["approved_count"],
            ", ".join(f"{v:,.2f} {u}" for u, v in grp["totals_by_unit"].items()) or "0",
        ])
    _auto_fit(ws1, max_width=54)

    billable_lines = [l for l in lines if l["include_in_material"] or l["is_existing_to_remain"]]

    # 2. Pitched Roof BOQ
    ws2 = wb.create_sheet("Pitched Roof BOQ")
    _write_boq_table(ws2, "PITCHED ROOF TAKEOFF SCHEDULE", project_line, [l for l in billable_lines if l["category"] == "Pitched Roof"])

    # 3. Flat Roof BOQ
    ws3 = wb.create_sheet("Flat Roof BOQ")
    _write_boq_table(
        ws3, "FLAT / LOW-SLOPE, FLASHING & INSULATION BOQ", project_line,
        [l for l in billable_lines if l["category"] in ("Flat / Low-Slope Roof", "Flashing and Edge Metal", "Insulation and Cover Board")],
    )

    # 4. Material Breakdown
    ws4 = wb.create_sheet("Material Breakdown")
    mb_headers = [
        "Category", "Scope", "Material", "Product", "Manufacturer", "Lines",
        "Net Qty", "Waste Qty", "Total Qty", "Unit", "Coverage", "Order Qty",
        "Packaging Unit", "Rule Ver", "Status", "Pending Reasons",
    ]
    _style_banner(ws4, "ROOFING MATERIAL ORDERING & COVERAGE BREAKDOWN", project_line, len(mb_headers))
    ws4.append(mb_headers)
    mh_row = ws4.max_row
    _style_header_row(ws4, mh_row, len(mb_headers))
    ws4.freeze_panes = f"A{mh_row + 1}"
    for mb in boq["material_breakdown"]:
        ws4.append([
            safe_cell(mb["category"]), safe_cell(mb["scope"]), safe_cell(mb["material_name"]),
            safe_cell(mb["product_name"]), safe_cell(mb["manufacturer"] or "—"), mb["line_count"],
            "PENDING" if mb["is_pending"] and mb["net_quantity"] is None else mb["net_quantity"],
            "PENDING" if mb["is_pending"] and mb["waste_quantity"] is None else mb["waste_quantity"],
            "PENDING" if mb["is_pending"] and mb["total_quantity"] is None else mb["total_quantity"],
            safe_cell(mb["unit"]),
            mb["coverage_per_unit"] if mb["coverage_per_unit"] else "UNVERIFIED",
            mb["order_quantity"] if mb["order_quantity"] is not None else "PENDING",
            safe_cell(mb["packaging_unit"]),
            ",".join(f"v{v}" for v in mb["rule_versions"]),
            ",".join(mb["calc_statuses"]),
            safe_cell("; ".join(mb["pending_reasons"]) if mb["pending_reasons"] else "—"),
        ])
        rnum = ws4.max_row
        fill = PENDING_FILL if mb["is_pending"] else APPROVED_FILL
        for col in range(1, len(mb_headers) + 1):
            c = ws4.cell(row=rnum, column=col)
            c.border = THIN_BORDER
            c.fill = fill
            c.font = WARN_FONT if (mb["is_pending"] and col in (9, 12, 16)) else TEXT_FONT
            if col in (7, 8, 9, 12) and isinstance(c.value, (int, float)):
                c.number_format = "#,##0.00"
    _auto_fit(ws4)

    # 5. Roof Accessories
    ws5 = wb.create_sheet("Roof Accessories")
    _write_boq_table(ws5, "ROOF ACCESSORIES, DOWNSPOUTS, DRAINS & PENETRATIONS", project_line, [l for l in billable_lines if l["category"] == "Roof Accessories"])

    # 6. Demolition
    ws6 = wb.create_sheet("Demolition")
    _write_boq_table(ws6, "DEMOLITION & TEAR-OFF SCOPE", project_line, [l for l in billable_lines if l["category"] == "Demolition and Disposal"])

    # 7. Pending & Unverified
    ws7 = wb.create_sheet("Pending & Unverified")
    pend_headers = ["Source", "Sheet", "Item / Issue", "Severity / Status", "Missing / Pending Reason", "Required Estimator Action"]
    _style_banner(ws7, "PENDING, UNVERIFIED ITEMS & OPEN REVIEW ISSUES", project_line, len(pend_headers))
    ws7.append(pend_headers)
    ph_row = ws7.max_row
    _style_header_row(ws7, ph_row, len(pend_headers))
    for p_ln in boq["pending_items"]:
        ws7.append([
            "BOQ Line", safe_cell(p_ln["sheet_number"]),
            safe_cell(f"{p_ln['roof_plane_label']} -> {p_ln['material_name']}"),
            safe_cell(p_ln["calc_status"]),
            safe_cell("; ".join(p_ln["pending_reasons"]) or "pending"),
            safe_cell("; ".join(p_ln["missing_inputs"]) or "Resolve missing input or confirm governing company rule and recalculate."),
        ])
    for iss in boq["open_issues"]:
        ws7.append([
            safe_cell(f"Issue ({iss['issue_type']})"), safe_cell(iss["sheet_number"] or "Project"),
            safe_cell(iss["title"]), safe_cell(iss["severity"]),
            safe_cell(iss["description"]), safe_cell(iss["required_action"]),
        ])
    for rnum in range(ph_row + 1, ws7.max_row + 1):
        for col in range(1, len(pend_headers) + 1):
            c = ws7.cell(row=rnum, column=col)
            c.border = THIN_BORDER
            c.fill = PENDING_FILL
            c.font = WARN_FONT if col == 4 else TEXT_FONT
    _auto_fit(ws7, max_width=52)

    # 8. Calculation Traceability
    ws8 = wb.create_sheet("Calculation Traceability")
    tr_headers = [
        "Calc Snapshot ID", "Item ID", "Sheet", "Component", "Material", "Unit", "Gross", "Deduction", "Net",
        "Slope Factor", "Surface Qty", "Waste %", "Waste Qty", "Total Qty", "Order Qty",
        "Rule Ver", "Status (incl. Stale/Invalidated)", "Formula", "Calculated At", "Source References JSON",
    ]
    _style_banner(ws8, "CALCULATION TRACEABILITY & HISTORICAL SNAPSHOT AUDIT LOG", project_line, len(tr_headers))
    ws8.append(tr_headers)
    th_row = ws8.max_row
    _style_header_row(ws8, th_row, len(tr_headers))
    ws8.freeze_panes = f"A{th_row + 1}"
    for tr in boq["traceability"]:
        ws8.append([
            tr["calc_id"], tr["item_id"], safe_cell(tr["sheet_number"]), safe_cell(tr["component_key"]),
            safe_cell(tr["material_name"]), safe_cell(tr["unit"]),
            tr["gross_quantity"], tr["deductions_quantity"], tr["net_quantity"],
            tr["slope_factor"], tr["surface_quantity"], tr["waste_pct"], tr["waste_quantity"], tr["total_quantity"],
            tr["order_quantity"], f"v{tr['rule_version']}", safe_cell(tr["calc_status"]),
            safe_cell(tr["formula"]), tr["calculated_at"], safe_cell(json.dumps(tr["source_refs"], default=str)[:500]),
        ])
        rnum = ws8.max_row
        for col in range(1, len(tr_headers) + 1):
            c = ws8.cell(row=rnum, column=col)
            c.border = THIN_BORDER
            c.font = OK_FONT if (tr["calc_status"] == "approved" and col == 17) else TEXT_FONT
    _auto_fit(ws8, max_width=42)

    # 9. Company Rules & Assumptions
    ws9 = wb.create_sheet("Company Rules & Assumptions")
    r_headers = ["Rule Key", "Label", "Category", "Confirmation Status", "Confirmed Value", "Unit", "Confirmed By", "Confirmed At", "Estimator Note"]
    _style_banner(ws9, "COMPANY ESTIMATING RULES & [CONFIRM] ASSUMPTIONS REGISTRY", project_line, len(r_headers))
    ws9.append(r_headers)
    rh_row = ws9.max_row
    _style_header_row(ws9, rh_row, len(r_headers))
    for rr in boq["rules"]:
        pending = rr["status"] != "confirmed"
        ws9.append([
            safe_cell(rr["key"]), safe_cell(rr["label"]), safe_cell(rr["category"]), safe_cell(rr["status"]),
            safe_cell(json.dumps(rr["value"]) if isinstance(rr["value"], (dict, list)) else (rr["value"] if rr["value"] is not None else "PENDING CONFIRMATION")),
            safe_cell(rr["unit"] or "—"), safe_cell(rr["confirmed_by"] or "—"),
            safe_cell(rr["confirmed_at"] or "—"), safe_cell(rr["note"] or "—"),
        ])
        rnum = ws9.max_row
        for col in range(1, len(r_headers) + 1):
            c = ws9.cell(row=rnum, column=col)
            c.border = THIN_BORDER
            c.fill = PENDING_FILL if pending else APPROVED_FILL
            c.font = WARN_FONT if (pending and col == 4) else TEXT_FONT
    _auto_fit(ws9, max_width=48)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def summary_rows(db: Session, project) -> list[dict[str, Any]]:
    """Rows for the shared Project -> Trade Summary & All-Trades Export (excludes Pending/E.T.R. totals)."""
    boq = build_roofing_boq(db, project.id)
    rows: list[dict[str, Any]] = []
    for ln in boq["lines"]:
        qty = round(float(ln["total_quantity"]), 2) if (ln["include_in_approved_totals"] and ln["total_quantity"] is not None) else None
        note_parts = []
        if ln["is_pending"]:
            note_parts.append(f"PENDING ({', '.join(ln['pending_reasons']) or 'unconfirmed inputs'})")
        elif ln["is_existing_to_remain"]:
            note_parts.append("Existing to remain (excluded from ordering)")
        elif ln["calc_status"] == "approved":
            note_parts.append("Approved")
        else:
            note_parts.append("Confirmed")
        rows.append({
            "trade": "roofing",
            "condition": f"{ln['roof_plane_label']} · {ln['material_name']}",
            "kind": ln["kind"],
            "quantity": qty,
            "unit": ln["unit"],
            "items": 1,
            "note": " · ".join(note_parts),
            "details": {
                "category": ln["category"],
                "level": ln["level_name"],
                "scope": ln["scope"],
                "pitch": ln["pitch"],
                "status": ln["calc_status"],
            },
        })
    return rows


def export(db: Session, project, user, fmt: str = "xlsx") -> tuple[bytes, str, str]:
    """(bytes, media type, file name) for shared `/projects/{id}/export.{fmt}?trade=roofing`."""
    boq = build_roofing_boq(db, project.id)
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", project.name).strip("_") or "project"
    base = f"{slug}_roofing_takeoff"
    if fmt == "xlsx":
        return export_roof_xlsx_boq(boq), XLSX, f"{base}.xlsx"
    if fmt == "csv":
        return export_roof_boq_csv(boq), "text/csv; charset=utf-8", f"{base}.csv"
    raise HTTPException(409, "The roofing marked-up PDF is not built yet. The Excel and CSV downloads are ready.")
