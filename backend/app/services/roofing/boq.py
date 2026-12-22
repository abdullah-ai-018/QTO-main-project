"""Phase 4 — Complete Roofing Bill of Quantities (BOQ) & 9-Sheet Professional Excel Export.

Builds structured, category-grouped, fully traceable BOQ datasets directly from persisted
`RoofCalculationResult` snapshots, preserving approved snapshots, surfacing pending/unverified
items and unconfirmed [CONFIRM] company rules honestly, and refusing to fabricate order
quantities whenever verified product coverage or required inputs are missing.
"""

from __future__ import annotations

import csv
import io
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session

from app.models import Project
from app.roofing_models import (
    RoofAssembly,
    RoofCalculationResult,
    RoofCondition,
    RoofDocumentPage,
    RoofLevel,
    RoofMaterialLayer,
    RoofProduct,
    RoofReviewIssue,
    RoofTakeoffItem,
)
from app.services.roofing.rules import CONFIRM_RULE_DEFINITIONS, ensure_company_rule_profile, get_effective_project_rule_profile

BOQ_CATEGORIES: tuple[str, ...] = (
    "Pitched Roof",
    "Flat / Low-Slope Roof",
    "Roof Accessories",
    "Flashing and Edge Metal",
    "Insulation and Cover Board",
    "Demolition and Disposal",
)

_INSULATION_ROLES = {"insulation", "cover_board", "tapered_insulation", "vapor_barrier"}
_FLASHING_ROLES = {"flashing", "coping", "drip_edge", "termination"}
_PITCHED_ROLES = {"shingle", "underlayment", "ice_water_shield", "starter"}


def classify_boq_category(
    *,
    scope: str,
    kind: str,
    edge_role: str | None,
    layer_role: str | None,
    roof_system: str | None,
    material_name: str,
    measurement_method: str | None,
    slope_factor: float,
) -> str:
    """Classify a calculation row into one of the 6 standard Phase 4 Roofing BOQ categories."""
    low = (material_name or "").lower()
    erole = (edge_role or "").lower()
    lrole = (layer_role or "").lower()
    method = (measurement_method or "").lower()

    if (scope or "").lower() == "demo" or lrole == "tear_off" or "tear-off" in low or "demolition" in low:
        return "Demolition and Disposal"

    if lrole in _INSULATION_ROLES or any(
        k in low for k in ("polyiso", "insulation", "cover board", "coverboard", "vapor barrier", "tapered")
    ):
        return "Insulation and Cover Board"

    if (
        erole in ("flashing", "parapet")
        or lrole in _FLASHING_ROLES
        or method == "parapet_upturn_return"
        or any(k in low for k in ("flashing", "coping", "termination bar", "drip edge", "reglet", "counter"))
    ):
        return "Flashing and Edge Metal"

    if kind == "count" or lrole in ("fastener", "adhesive") or any(
        k in low for k in ("drain", "scupper", "skylight", "hatch", "vent", "curb", "pipe boot", "walkway", "crush")
    ):
        return "Roof Accessories"

    if (
        (roof_system or "").lower() == "pitched"
        or lrole in _PITCHED_ROLES
        or erole in ("ridge", "hip", "valley", "rake", "eave")
        or slope_factor > 1.0
        or any(k in low for k in ("shingle", "ridge cap", "ice & water", "ice and water", "underlayment", "starter"))
    ):
        return "Pitched Roof"

    return "Flat / Low-Slope Roof"


def _effective_active_snapshots(rows: list[RoofCalculationResult]) -> list[RoofCalculationResult]:
    """Select the active (non-stale) snapshot per `(takeoff_item_id, material_key)` preserving approved rows."""
    active = [r for r in rows if r.approval_status != "stale"]
    return active


def build_roofing_boq(db: Session, project_id: str) -> dict[str, Any]:
    """Assemble the complete Phase 4 BOQ dataset for a Roofing project."""
    proj = db.get(Project, project_id)
    if not proj:
        raise ValueError(f"Project {project_id} not found")

    rule_profile = get_effective_project_rule_profile(db, org_id=proj.org_id, project_id=project_id, actor_email="system")
    if not rule_profile:
        rule_profile = ensure_company_rule_profile(db, proj.org_id, actor_email="system")

    pages = {
        p.id: p
        for p in db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.project_id == project_id,
            RoofDocumentPage.archived_at.is_(None),
            RoofDocumentPage.is_superseded.is_(False),
        )
        .all()
    }
    levels = {l.id: l for l in db.query(RoofLevel).filter(RoofLevel.project_id == project_id).all()}
    assemblies = {a.id: a for a in db.query(RoofAssembly).filter(RoofAssembly.project_id == project_id).all()}
    conds = {c.id: c for c in db.query(RoofCondition).filter(RoofCondition.project_id == project_id).all()}
    products = {p.id: p for p in db.query(RoofProduct).filter(RoofProduct.org_id == proj.org_id).all()}
    layers = {
        ly.id: ly
        for ly in db.query(RoofMaterialLayer)
        .join(RoofAssembly, RoofMaterialLayer.assembly_id == RoofAssembly.id)
        .filter(RoofAssembly.project_id == project_id)
        .all()
    }

    items_all = (
        db.query(RoofTakeoffItem)
        .filter(RoofTakeoffItem.project_id == project_id, RoofTakeoffItem.deleted_at.is_(None))
        .order_by(RoofTakeoffItem.created_at)
        .all()
    )
    items_by_id = {it.id: it for it in items_all}

    all_calcs = (
        db.query(RoofCalculationResult)
        .filter(RoofCalculationResult.project_id == project_id)
        .order_by(RoofCalculationResult.calculated_at.desc())
        .all()
    )
    active_calcs = _effective_active_snapshots(all_calcs)

    # Identify which items have exploded material-layer snapshots so Material Breakdown avoids double-counting
    items_with_layers: set[str] = set()
    for c in active_calcs:
        if (c.source_refs or {}).get("layer_id"):
            items_with_layers.add(c.takeoff_item_id)

    lines: list[dict[str, Any]] = []
    for c in active_calcs:
        it = items_by_id.get(c.takeoff_item_id)
        if not it or it.approval_status == "rejected":
            continue
        page = pages.get(c.page_id)
        if not page:
            continue
        cond = conds.get(it.condition_id)
        lvl = levels.get(c.level_id or it.level_id or (cond.level_id if cond else None) or "")
        asm = assemblies.get(c.assembly_id or it.assembly_id or (cond.assembly_id if cond else None) or "")
        prod = products.get(c.product_id or "")
        refs = dict(c.source_refs or {})
        layer_id = refs.get("layer_id")
        layer = layers.get(layer_id) if layer_id else None
        layer_role = refs.get("layer_role") or (layer.role if layer else None)
        scope = refs.get("scope") or it.scope or (cond.scope if cond else "new") or "new"
        edge_role = refs.get("edge_role") or it.edge_role or (cond.edge_role if cond else None)
        roof_system = (asm.roof_system if asm else None) or (lvl.roof_system if lvl else None) or (
            cond.roof_system if cond else None
        ) or page.roof_system

        pending_reasons = list(refs.get("pending_reasons") or [])
        if asm and not asm.verified and "unverified_assembly" not in pending_reasons:
            pending_reasons.append("unverified_assembly")
        if prod and not c.coverage_per_unit and "missing_coverage" not in pending_reasons:
            pending_reasons.append("missing_coverage")

        # Never fabricate order_quantity if coverage missing, unverified assembly, or pending blockers exist
        has_verified_coverage = bool(c.coverage_per_unit and c.coverage_per_unit > 0 and prod is not None)
        is_pending = bool(c.approval_status == "pending_review" or pending_reasons or c.total_quantity is None)
        safe_order_qty: float | None = None
        if has_verified_coverage and not is_pending and c.total_quantity is not None:
            safe_order_qty = float(math.ceil(float(c.total_quantity) / float(c.coverage_per_unit)))

        cat = classify_boq_category(
            scope=scope,
            kind=it.kind,
            edge_role=edge_role,
            layer_role=layer_role,
            roof_system=roof_system,
            material_name=c.material_name,
            measurement_method=refs.get("measurement_method"),
            slope_factor=float(c.slope_factor or 1.0),
        )

        # Avoid double-counting base geometry row inside Material Breakdown when item has assembly layer rows
        is_layer_row = bool(layer_id)
        include_in_material = bool(is_layer_row or (it.id not in items_with_layers))

        plane_label = (cond.name if cond else it.kind)
        if cond and cond.tag:
            plane_label = f"{cond.tag} · {cond.name}"

        lines.append({
            "calc_id": c.id,
            "takeoff_item_id": it.id,
            "page_id": page.id,
            "sheet_number": page.drawing_number or f"P-{page.page_number}",
            "sheet_title": page.extracted_title or "",
            "category": cat,
            "level_id": lvl.id if lvl else None,
            "level_name": f"{lvl.code} · {lvl.name}".strip(" ·") if lvl else "Unassigned Level",
            "roof_plane_label": plane_label,
            "kind": it.kind,
            "assembly_id": asm.id if asm else None,
            "assembly_code": asm.code if asm else "",
            "assembly_name": asm.name if asm else "",
            "assembly_verified": bool(asm.verified) if asm else True,
            "material_name": c.material_name,
            "scope": scope,
            "edge_role": edge_role,
            "pitch": refs.get("pitch") or it.pitch or (cond.pitch if cond else None) or page.default_pitch or "0:12",
            "gross_quantity": round(float(c.gross_quantity), 3) if c.gross_quantity is not None else None,
            "deduction_quantity": round(float(c.deductions_quantity or 0.0), 3),
            "net_quantity": round(float(c.net_quantity), 3) if c.net_quantity is not None else None,
            "slope_factor": round(float(c.slope_factor or 1.0), 5),
            "surface_quantity": round(float(c.surface_quantity), 3) if c.surface_quantity is not None else None,
            "waste_pct": round(float(c.waste_pct or 0.0), 2),
            "waste_quantity": round(float(c.waste_quantity), 3) if (c.waste_quantity is not None and not is_pending) else None,
            "total_quantity": round(float(c.total_quantity), 3) if (c.total_quantity is not None and not is_pending) else None,
            "order_quantity": safe_order_qty,
            "unit": c.unit,
            "product_id": prod.id if prod else None,
            "product_name": prod.name if prod else "",
            "manufacturer": prod.manufacturer if prod else "",
            "coverage_per_unit": float(c.coverage_per_unit) if c.coverage_per_unit else None,
            "packaging_unit": c.packaging_unit or (prod.packaging_unit if prod else "unit"),
            "rule_version": int(c.rule_version or 1),
            "approval_status": c.approval_status,
            "is_pending": is_pending,
            "pending_reasons": pending_reasons,
            "is_layer_row": is_layer_row,
            "include_in_material": include_in_material,
            "measurement_method": str(refs.get("measurement_method") or ""),
            "formula": c.formula or "",
            "calculated_at": c.calculated_at.isoformat() if c.calculated_at else "",
        })

    # Groupings required by Phase 4 Section 2
    def _group_by(key_fn) -> list[dict[str, Any]]:
        buckets: dict[str, dict[str, Any]] = {}
        for ln in lines:
            k = key_fn(ln)
            b = buckets.setdefault(k, {
                "group": k,
                "line_count": 0,
                "pending_count": 0,
                "approved_count": 0,
                "totals_by_unit": defaultdict(float),
            })
            b["line_count"] += 1
            if ln["is_pending"]:
                b["pending_count"] += 1
            if ln["approval_status"] == "approved":
                b["approved_count"] += 1
            if ln["total_quantity"] is not None and ln["include_in_material"]:
                b["totals_by_unit"][ln["unit"]] += float(ln["total_quantity"])
        out = []
        for b in buckets.values():
            b["totals_by_unit"] = {u: round(v, 2) for u, v in b["totals_by_unit"].items()}
            out.append(b)
        return out

    # Material Breakdown aggregated rows
    mat_buckets: dict[tuple, dict[str, Any]] = {}
    for ln in lines:
        if not ln["include_in_material"]:
            continue
        mkey = (
            ln["material_name"],
            ln["unit"],
            ln["product_name"],
            ln["manufacturer"],
            ln["coverage_per_unit"] or 0.0,
            ln["packaging_unit"],
            ln["category"],
            ln["scope"],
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
            "approval_statuses": set(),
        })
        mb["line_count"] += 1
        mb["rule_versions"].add(ln["rule_version"])
        mb["approval_statuses"].add(ln["approval_status"])
        if ln["is_pending"] or ln["total_quantity"] is None:
            mb["has_pending"] = True
            mb["pending_reasons"].update(ln["pending_reasons"] or ["pending_review"])
        else:
            mb["net_quantity"] += float(ln["surface_quantity"] or ln["net_quantity"] or 0.0)
            mb["waste_quantity"] += float(ln["waste_quantity"] or 0.0)
            mb["total_quantity"] += float(ln["total_quantity"] or 0.0)

    material_breakdown: list[dict[str, Any]] = []
    for mb in mat_buckets.values():
        cov = mb["coverage_per_unit"]
        can_order = bool(cov and cov > 0 and mb["product_name"] and not mb["has_pending"])
        order_qty = float(math.ceil(mb["total_quantity"] / cov)) if can_order else None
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
            "approval_statuses": sorted(mb["approval_statuses"]),
        })

    open_issues = (
        db.query(RoofReviewIssue)
        .filter(RoofReviewIssue.project_id == project_id, RoofReviewIssue.status == "open")
        .order_by(RoofReviewIssue.created_at.desc())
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
            "takeoff_item_id": c.takeoff_item_id,
            "sheet_number": pages[c.page_id].drawing_number if c.page_id in pages else c.page_id[:8],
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
            "order_quantity": c.order_quantity if c.coverage_per_unit and not (c.source_refs or {}).get("pending_reasons") else None,
            "coverage_per_unit": c.coverage_per_unit,
            "rule_version": c.rule_version,
            "approval_status": c.approval_status,
            "formula": c.formula,
            "source_refs": c.source_refs or {},
            "calculated_at": c.calculated_at.isoformat() if c.calculated_at else "",
        }
        for c in all_calcs
    ]

    approved_items_count = sum(1 for it in items_all if it.approval_status == "approved")
    pending_items_count = sum(1 for it in items_all if it.approval_status == "pending_review")
    draft_items_count = sum(1 for it in items_all if it.approval_status == "draft")
    rejected_items_count = sum(1 for it in items_all if it.approval_status == "rejected")
    stale_snapshot_count = sum(1 for c in all_calcs if c.approval_status == "stale")
    unconfirmed_rules_count = sum(1 for r in rule_rows if r["status"] != "confirmed")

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
            "pending_items": pending_items_count,
            "draft_items": draft_items_count,
            "rejected_items": rejected_items_count,
            "total_boq_lines": len(lines),
            "pending_boq_lines": sum(1 for ln in lines if ln["is_pending"]),
            "approved_boq_lines": sum(1 for ln in lines if ln["approval_status"] == "approved"),
            "stale_historical_snapshots": stale_snapshot_count,
            "open_issues_count": len(open_issues),
            "unconfirmed_rules_count": unconfirmed_rules_count,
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
                "sheet_number": pages[iss.page_id].drawing_number if iss.page_id in pages else "",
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
    """Export structured Roofing BOQ lines to CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Category", "Sheet", "Level", "Roof Plane", "Assembly", "Material", "Scope", "Pitch",
        "Gross Qty", "Deduction", "Net Qty", "Slope Factor", "Surface Qty",
        "Waste %", "Waste Qty", "Total Qty", "Roofing Squares", "Order Qty", "Unit",
        "Product", "Manufacturer", "Coverage", "Packaging",
        "Rule Version", "Approval Status", "Pending Reasons", "Formula",
    ])
    for ln in boq.get("lines", []):
        sq = round(float(ln["total_quantity"]) / 100.0, 2) if (ln["kind"] == "area" and not ln["is_pending"] and ln["total_quantity"] is not None) else ""
        writer.writerow([
            ln["category"], ln["sheet_number"], ln["level_name"], ln["roof_plane_label"],
            f"{ln['assembly_code']} {ln['assembly_name']}".strip(), ln["material_name"], ln["scope"], ln["pitch"],
            ln["gross_quantity"], ln["deduction_quantity"], ln["net_quantity"], ln["slope_factor"], ln["surface_quantity"],
            ln["waste_pct"],
            ln["waste_quantity"] if not ln["is_pending"] else "PENDING",
            ln["total_quantity"] if not ln["is_pending"] else "PENDING",
            sq,
            ln["order_quantity"] if ln["order_quantity"] is not None else ("PENDING" if ln["is_pending"] or ln["product_name"] else ""),
            ln["unit"],
            ln["product_name"], ln["manufacturer"], ln["coverage_per_unit"] or "", ln["packaging_unit"],
            f"v{ln['rule_version']}", ln["approval_status"],
            "; ".join(ln["pending_reasons"]), ln["formula"],
        ])
    return buf.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# 9-Sheet Professional Excel Export
# ---------------------------------------------------------------------------

_DARK_FILL = PatternFill("solid", fgColor="141619")
_ACCENT_FILL = PatternFill("solid", fgColor="EAB308")
_SUBHEADER_FILL = PatternFill("solid", fgColor="1F242D")
_ZEBRA_FILL = PatternFill("solid", fgColor="F8FAFC")
_PENDING_FILL = PatternFill("solid", fgColor="FEF3C7")
_APPROVED_FILL = PatternFill("solid", fgColor="DCFCE7")
_TOTAL_FILL = PatternFill("solid", fgColor="E2E8F0")

_TITLE_FONT = Font(name="Calibri", size=14, bold=True, color="EAB308")
_HEADER_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="111827")
_TEXT_FONT = Font(name="Calibri", size=10, color="111827")
_WARN_FONT = Font(name="Calibri", size=10, bold=True, color="92400E")
_OK_FONT = Font(name="Calibri", size=10, bold=True, color="166534")

_THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)

_BOQ_HEADERS = [
    "Category", "Sheet", "Level", "Roof Plane", "Assembly", "Material", "Scope", "Pitch",
    "Gross Qty", "Deduction", "Net Qty", "Slope Factor", "Surface Qty",
    "Waste %", "Waste Qty", "Total Qty", "Order Qty", "Unit",
    "Product / Manufacturer", "Coverage", "Rule Ver", "Approval Status", "Pending Reasons / Notes",
]


def _style_banner(ws, title: str, subtitle: str, col_count: int) -> None:
    ws.append([title])
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(col_count, 4))
    c1 = ws.cell(row=1, column=1)
    c1.font = _TITLE_FONT
    c1.fill = _DARK_FILL
    c1.alignment = Alignment(vertical="center", horizontal="left", indent=1)
    ws.row_dimensions[1].height = 28

    ws.append([subtitle])
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max(col_count, 4))
    c2 = ws.cell(row=2, column=1)
    c2.font = Font(name="Calibri", size=9, color="E2E8F0")
    c2.fill = _SUBHEADER_FILL
    c2.alignment = Alignment(vertical="center", horizontal="left", indent=1)
    ws.row_dimensions[2].height = 20
    ws.append([])


def _style_header_row(ws, row_idx: int, col_count: int) -> None:
    ws.row_dimensions[row_idx].height = 24
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.font = _HEADER_FONT
        cell.fill = _DARK_FILL
        cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
        cell.border = _THIN_BORDER


def _auto_fit_columns(ws, *, min_width: int = 10, max_width: int = 44) -> None:
    for col_idx in range(1, ws.max_column + 1):
        best = min_width
        letter = get_column_letter(col_idx)
        for row_idx in range(3, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None or str(val).startswith("="):
                continue
            best = max(best, min(max_width, len(str(val)) + 3))
        ws.column_dimensions[letter].width = best


def _write_boq_table(ws, title: str, project_line: str, rows: list[dict[str, Any]]) -> None:
    _style_banner(ws, title, project_line, len(_BOQ_HEADERS))
    ws.append(_BOQ_HEADERS)
    hdr_row = ws.max_row
    _style_header_row(ws, hdr_row, len(_BOQ_HEADERS))
    ws.freeze_panes = f"A{hdr_row + 1}"

    start_row = hdr_row + 1
    for idx, ln in enumerate(rows):
        row_num = start_row + idx
        prod_disp = f"{ln['manufacturer']} {ln['product_name']}".strip() if ln["product_name"] else (ln["manufacturer"] or "Unlinked")
        cov_disp = f"{ln['coverage_per_unit']} {ln['unit']}/{ln['packaging_unit']}" if ln["coverage_per_unit"] else ("Pending" if ln["product_name"] else "—")
        asm_disp = f"{ln['assembly_code']} · {ln['assembly_name']}".strip(" ·") or "—"
        if ln["assembly_id"] and not ln["assembly_verified"]:
            asm_disp += " (UNVERIFIED)"

        # Live Excel formulas when quantities are valid & verified; explicit "PENDING" when missing inputs or pending rules
        can_compute = not ln["is_pending"] and ln["gross_quantity"] is not None
        net_val = f"=MAX(I{row_num}-J{row_num},0)" if can_compute else (ln["net_quantity"] if ln["net_quantity"] is not None else "PENDING")
        surf_val = f"=ROUND(K{row_num}*L{row_num},2)" if (can_compute and ln["measurement_method"] not in ("parapet_upturn_return",)) else (
            ln["surface_quantity"] if ln["surface_quantity"] is not None else "PENDING"
        )
        waste_val = f"=ROUND(M{row_num}*N{row_num}/100,2)" if can_compute else "PENDING"
        tot_val = f"=ROUND(M{row_num}+O{row_num},2)" if can_compute else "PENDING"
        order_val = (
            f"=CEILING(P{row_num}/{ln['coverage_per_unit']},1)"
            if (can_compute and ln["order_quantity"] is not None and ln["coverage_per_unit"])
            else ("PENDING" if ln["is_pending"] or ln["product_name"] else "—")
        )

        ws.append([
            ln["category"],
            ln["sheet_number"],
            ln["level_name"],
            ln["roof_plane_label"],
            asm_disp,
            ln["material_name"],
            ln["scope"],
            ln["pitch"],
            ln["gross_quantity"] if ln["gross_quantity"] is not None else "PENDING",
            ln["deduction_quantity"],
            net_val,
            ln["slope_factor"],
            surf_val,
            ln["waste_pct"],
            waste_val,
            tot_val,
            order_val,
            ln["unit"],
            prod_disp,
            cov_disp,
            f"v{ln['rule_version']}",
            ln["approval_status"],
            "; ".join(ln["pending_reasons"]) if ln["pending_reasons"] else ln["formula"],
        ])

        fill = _PENDING_FILL if ln["is_pending"] else (_APPROVED_FILL if ln["approval_status"] == "approved" else (_ZEBRA_FILL if idx % 2 else None))
        for col in range(1, len(_BOQ_HEADERS) + 1):
            c = ws.cell(row=row_num, column=col)
            c.border = _THIN_BORDER
            c.font = _WARN_FONT if (ln["is_pending"] and col in (16, 17, 22, 23)) else (_OK_FONT if (ln["approval_status"] == "approved" and col == 22) else _TEXT_FONT)
            if fill:
                c.fill = fill
            if col in (9, 10, 11, 13, 14, 15, 16) and (not isinstance(c.value, str) or c.value.startswith("=")):
                c.number_format = "#,##0.00"
            elif col == 17 and (isinstance(c.value, (int, float)) or (isinstance(c.value, str) and c.value.startswith("=CEILING"))):
                c.number_format = "#,##0"

    if rows:
        end_row = start_row + len(rows) - 1
        sub_row = end_row + 1
        ws.append([
            "SUBTOTAL", "", "", "", "", f"{len(rows)} line(s)", "", "",
            f"=SUM(I{start_row}:I{end_row})", f"=SUM(J{start_row}:J{end_row})",
            f"=SUM(K{start_row}:K{end_row})", "", f"=SUM(M{start_row}:M{end_row})",
            "", f"=SUM(O{start_row}:O{end_row})", f"=SUM(P{start_row}:P{end_row})",
            "", "", "", "", "", "", "",
        ])
        for col in range(1, len(_BOQ_HEADERS) + 1):
            c = ws.cell(row=sub_row, column=col)
            c.font = _BOLD_FONT
            c.fill = _TOTAL_FILL
            c.border = _THIN_BORDER
            if col in (9, 10, 11, 13, 15, 16):
                c.number_format = "#,##0.00"
    else:
        ws.append(["No items in this category yet."])

    _auto_fit_columns(ws)


def export_roof_xlsx_boq(boq: dict[str, Any]) -> bytes:
    """Build the 9-sheet professional Roofing BOQ Excel workbook."""
    wb = Workbook()
    proj = boq["project"]
    summary = boq["summary"]
    lines = boq["lines"]
    project_line = (
        f"Project: {proj['name']}  |  Client: {proj['client'] or '—'}  |  Address: {proj['address'] or '—'}  "
        f"|  Bid Due: {proj['bid_due_date'] or '—'}  |  Active Rule Profile: v{proj['rule_version']}  |  Exported: {proj['exported_at'][:19]}Z"
    )

    # 1. Executive Summary
    ws1 = wb.active
    ws1.title = "Executive Summary"
    _style_banner(ws1, f"CONTRACTORSLIST — ROOFING BOQ EXECUTIVE SUMMARY ({proj['name']})", project_line, 6)
    ws1.append(["Metric / Section", "Count", "Notes"])
    _style_header_row(ws1, ws1.max_row, 3)
    metrics = [
        ("Total Active Takeoff Items", summary["total_items"], "Measured polygons, edges, drains & penetrations"),
        ("Approved (Locked) Items", summary["approved_items"], "Locked against silent mutation during recalculation"),
        ("Pending Review Items", summary["pending_items"], "Blocked on missing pitch, scale, height, coverage, or [CONFIRM] rule"),
        ("Draft Items", summary["draft_items"], "Ready for estimator verification & approval"),
        ("Total BOQ Calculation Lines", summary["total_boq_lines"], "Active non-stale rows across geometry & assembly layers"),
        ("Pending BOQ Lines", summary["pending_boq_lines"], "Listed on 'Pending & Unverified' tab"),
        ("Historical Stale Snapshots Preserved", summary["stale_historical_snapshots"], "Audit history retained across recalculations"),
        ("Open Review Issues", summary["open_issues_count"], "Drawing / calculation / AI provider issues awaiting resolution"),
        ("Unconfirmed [CONFIRM] Company Rules", summary["unconfirmed_rules_count"], "Listed on 'Company Rules & Assumptions' tab"),
    ]
    for label, val, note in metrics:
        ws1.append([label, val, note])
        r = ws1.max_row
        for c_idx in range(1, 4):
            cell = ws1.cell(row=r, column=c_idx)
            cell.border = _THIN_BORDER
            cell.font = _BOLD_FONT if c_idx == 2 else _TEXT_FONT

    ws1.append([])
    ws1.append(["BOQ Category", "Line Count", "Pending Lines", "Approved Lines", "Totals by Unit", ""])
    cat_hdr = ws1.max_row
    _style_header_row(ws1, cat_hdr, 5)
    for cat in BOQ_CATEGORIES:
        match = next((g for g in boq["groups"]["by_category"] if g["group"] == cat), None)
        u_str = ", ".join(f"{v:,.2f} {u}" for u, v in (match["totals_by_unit"].items() if match else [])) or "—"
        ws1.append([
            cat,
            match["line_count"] if match else 0,
            match["pending_count"] if match else 0,
            match["approved_count"] if match else 0,
            u_str,
        ])
        r = ws1.max_row
        for c_idx in range(1, 6):
            cell = ws1.cell(row=r, column=c_idx)
            cell.border = _THIN_BORDER
            cell.font = _TEXT_FONT
    _auto_fit_columns(ws1, max_width=56)

    # 2. Pitched Roof BOQ
    ws2 = wb.create_sheet("Pitched Roof BOQ")
    _write_boq_table(ws2, "PITCHED ROOF BILL OF QUANTITIES", project_line, [l for l in lines if l["category"] == "Pitched Roof"])

    # 3. Flat Roof BOQ (includes Flat Field, Insulation/Cover Board, Flashing/Edge Metal)
    ws3 = wb.create_sheet("Flat Roof BOQ")
    flat_cats = {"Flat / Low-Slope Roof", "Insulation and Cover Board", "Flashing and Edge Metal"}
    _write_boq_table(ws3, "FLAT / LOW-SLOPE ROOF BILL OF QUANTITIES", project_line, [l for l in lines if l["category"] in flat_cats])

    # 4. Material Breakdown
    ws4 = wb.create_sheet("Material Breakdown")
    mat_headers = [
        "Category", "Scope", "Material", "Unit", "Product", "Manufacturer",
        "Net Qty", "Waste Qty", "Total Qty", "Coverage", "Packaging", "Order Qty", "Rule Ver(s)", "Statuses", "Pending Reasons",
    ]
    _style_banner(ws4, "ROOFING MATERIAL & PACKAGING BREAKDOWN", project_line, len(mat_headers))
    ws4.append(mat_headers)
    mh_row = ws4.max_row
    _style_header_row(ws4, mh_row, len(mat_headers))
    ws4.freeze_panes = f"A{mh_row + 1}"
    for idx, mb in enumerate(boq["material_breakdown"]):
        rnum = mh_row + 1 + idx
        can_ord = not mb["is_pending"] and mb["order_quantity"] is not None and mb["coverage_per_unit"]
        ord_cell = f"=CEILING(I{rnum}/J{rnum},1)" if can_ord else ("PENDING" if mb["is_pending"] else "No Product Coverage")
        ws4.append([
            mb["category"],
            mb["scope"],
            mb["material_name"],
            mb["unit"],
            mb["product_name"],
            mb["manufacturer"] or "—",
            mb["net_quantity"] if mb["net_quantity"] is not None else "PENDING",
            mb["waste_quantity"] if mb["waste_quantity"] is not None else "PENDING",
            mb["total_quantity"] if mb["total_quantity"] is not None else "PENDING",
            mb["coverage_per_unit"] if mb["coverage_per_unit"] else "Missing",
            mb["packaging_unit"],
            ord_cell,
            ", ".join(f"v{v}" for v in mb["rule_versions"]),
            ", ".join(mb["approval_statuses"]),
            "; ".join(mb["pending_reasons"]),
        ])
        fill = _PENDING_FILL if mb["is_pending"] else (_ZEBRA_FILL if idx % 2 else None)
        for col in range(1, len(mat_headers) + 1):
            c = ws4.cell(row=rnum, column=col)
            c.border = _THIN_BORDER
            c.font = _WARN_FONT if (mb["is_pending"] and col in (9, 12, 15)) else _TEXT_FONT
            if fill:
                c.fill = fill
            if col in (7, 8, 9) and isinstance(c.value, (int, float)):
                c.number_format = "#,##0.00"
    _auto_fit_columns(ws4)

    # 5. Roof Accessories
    ws5 = wb.create_sheet("Roof Accessories")
    _write_boq_table(ws5, "ROOF ACCESSORIES, DRAINS & PENETRATIONS", project_line, [l for l in lines if l["category"] == "Roof Accessories"])

    # 6. Demolition
    ws6 = wb.create_sheet("Demolition")
    _write_boq_table(ws6, "DEMOLITION & TEAR-OFF SCOPE", project_line, [l for l in lines if l["category"] == "Demolition and Disposal"])

    # 7. Pending / Unverified Items
    ws7 = wb.create_sheet("Pending & Unverified")
    pend_headers = ["Source", "Sheet", "Item / Issue", "Severity / Status", "Missing / Pending Reason", "Required Estimator Action"]
    _style_banner(ws7, "PENDING, UNVERIFIED ITEMS & OPEN REVIEW ISSUES", project_line, len(pend_headers))
    ws7.append(pend_headers)
    ph_row = ws7.max_row
    _style_header_row(ws7, ph_row, len(pend_headers))
    for p_ln in boq["pending_items"]:
        ws7.append([
            "BOQ Line", p_ln["sheet_number"], f"{p_ln['roof_plane_label']} -> {p_ln['material_name']}",
            p_ln["approval_status"], "; ".join(p_ln["pending_reasons"]) or "pending_review",
            "Resolve missing input or confirm governing company rule and recalculate.",
        ])
    for iss in boq["open_issues"]:
        ws7.append([
            f"Issue ({iss['issue_type']})", iss["sheet_number"] or "Project", iss["title"],
            iss["severity"], iss["description"], iss["required_action"],
        ])
    for rnum in range(ph_row + 1, ws7.max_row + 1):
        for col in range(1, len(pend_headers) + 1):
            c = ws7.cell(row=rnum, column=col)
            c.border = _THIN_BORDER
            c.fill = _PENDING_FILL
            c.font = _WARN_FONT if col == 4 else _TEXT_FONT
    _auto_fit_columns(ws7, max_width=52)

    # 8. Calculation Traceability
    ws8 = wb.create_sheet("Calculation Traceability")
    tr_headers = [
        "Calc Snapshot ID", "Item ID", "Sheet", "Material", "Unit", "Gross", "Deduction", "Net",
        "Slope Factor", "Surface Qty", "Waste %", "Waste Qty", "Total Qty", "Order Qty",
        "Rule Ver", "Status (incl. Stale)", "Formula", "Calculated At", "Source References JSON",
    ]
    _style_banner(ws8, "CALCULATION TRACEABILITY & HISTORICAL SNAPSHOT AUDIT LOG", project_line, len(tr_headers))
    ws8.append(tr_headers)
    th_row = ws8.max_row
    _style_header_row(ws8, th_row, len(tr_headers))
    ws8.freeze_panes = f"A{th_row + 1}"
    for tr in boq["traceability"]:
        ws8.append([
            tr["calc_id"], tr["takeoff_item_id"], tr["sheet_number"], tr["material_name"], tr["unit"],
            tr["gross_quantity"], tr["deductions_quantity"], tr["net_quantity"],
            tr["slope_factor"], tr["surface_quantity"], tr["waste_pct"], tr["waste_quantity"], tr["total_quantity"],
            tr["order_quantity"], f"v{tr['rule_version']}", tr["approval_status"],
            tr["formula"], tr["calculated_at"], json.dumps(tr["source_refs"], default=str)[:500],
        ])
        rnum = ws8.max_row
        for col in range(1, len(tr_headers) + 1):
            c = ws8.cell(row=rnum, column=col)
            c.border = _THIN_BORDER
            c.font = _OK_FONT if (tr["approval_status"] == "approved" and col == 16) else _TEXT_FONT
    _auto_fit_columns(ws8, max_width=42)

    # 9. Company Rules and Assumptions
    ws9 = wb.create_sheet("Company Rules & Assumptions")
    r_headers = ["Rule Key", "Label", "Category", "Confirmation Status", "Confirmed Value", "Unit", "Confirmed By", "Confirmed At", "Estimator Note"]
    _style_banner(ws9, "COMPANY ESTIMATING RULES & [CONFIRM] ASSUMPTIONS REGISTRY", project_line, len(r_headers))
    ws9.append(r_headers)
    rh_row = ws9.max_row
    _style_header_row(ws9, rh_row, len(r_headers))
    for rr in boq["rules"]:
        pending = rr["status"] != "confirmed"
        ws9.append([
            rr["key"], rr["label"], rr["category"], rr["status"],
            json.dumps(rr["value"]) if isinstance(rr["value"], (dict, list)) else (rr["value"] if rr["value"] is not None else "PENDING CONFIRMATION"),
            rr["unit"] or "—", rr["confirmed_by"] or "—", rr["confirmed_at"] or "—", rr["note"] or "—",
        ])
        rnum = ws9.max_row
        for col in range(1, len(r_headers) + 1):
            c = ws9.cell(row=rnum, column=col)
            c.border = _THIN_BORDER
            c.fill = _PENDING_FILL if pending else _APPROVED_FILL
            c.font = _WARN_FONT if (pending and col == 4) else _TEXT_FONT
    _auto_fit_columns(ws9, max_width=48)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
