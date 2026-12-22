"""Roofing-specific measurement, slope/pitch math, shared-edge deduplication, overlap detection,
opening deductions, Squares calculation, and export helpers."""

from __future__ import annotations

import csv
import io
import math
import re
from collections import defaultdict
from typing import Any

from shapely.geometry import LineString
from shapely.ops import unary_union
from sqlalchemy.orm import Session

from app.roofing_models import RoofCondition, RoofDocumentPage, RoofTakeoffItem
from app.services.takeoff.geometry import compute_quantity, polyline_length, to_polygon

_PITCH_COLON_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[:/]\s*12\s*$")
_PITCH_FRAC_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*(?:\"|in)?\s*(?:/|per|:)?\s*(?:1'-0\"?|1'|ft|foot|12)?\s*$", re.I)

DEFAULT_ROOF_CONDITIONS: list[dict] = [
    {"name": "Primary Roof Membrane", "kind": "area", "color": "#eab308", "tag": "RA-1", "pitch": "0:12", "waste_pct": 10.0,
     "roof_system": "flat", "assembly_spec": "Primary low-slope membrane assembly"},
    {"name": "Sloped Roof Field", "kind": "area", "color": "#38bdf8", "tag": "RA-2", "pitch": "4:12", "waste_pct": 10.0,
     "roof_system": "pitched", "assembly_spec": "Pitched roof field area"},
    {"name": "Ridge / Hip Line", "kind": "linear", "color": "#f97316", "tag": "RDG", "pitch": None, "waste_pct": 5.0,
     "edge_role": "ridge", "assembly_spec": "Ridge & hip cap linear run"},
    {"name": "Valley / Cricket", "kind": "linear", "color": "#a855f7", "tag": "VAL", "pitch": None, "waste_pct": 10.0,
     "edge_role": "valley", "assembly_spec": "Valley flashing / tapered cricket"},
    {"name": "Parapet / Edge Flashing", "kind": "linear", "color": "#22c55e", "tag": "FLS", "pitch": None, "waste_pct": 5.0,
     "edge_role": "parapet", "assembly_spec": "Perimeter edge metal & parapet flashing"},
    {"name": "Roof Drain / Penetration", "kind": "count", "color": "#ef4444", "tag": "RD", "pitch": None, "waste_pct": 0.0,
     "assembly_spec": "Roof drains, scuppers, skylights & pipe boots"},
]


def has_explicit_pitch(pitch: str | None) -> bool:
    """Return True only when an explicit slope value (including '0:12') is present and parseable."""
    raw = (pitch or "").strip()
    if not raw:
        return False
    return bool(_PITCH_COLON_RE.match(raw) or _PITCH_FRAC_RE.match(raw))


def parse_pitch_ratio(pitch: str | None) -> float:
    """Parse a roof slope string like '4:12', '6/12', '12/12', or '1/4\" / ft' into rise-over-run ratio."""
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
    """Surface-area / rake slope factor sqrt(1 + (rise / 12)^2). Flat 0:12 returns 1.0."""
    ratio = parse_pitch_ratio(pitch)
    return round(math.sqrt(1.0 + ratio * ratio), 5)


def hip_valley_multiplier(pitch: str | None) -> float:
    """Standard 90-degree equal-slope 3D hip/valley length factor: sqrt(1 + (rise/12)^2 / 2)."""
    ratio = parse_pitch_ratio(pitch)
    return round(math.sqrt(1.0 + (ratio * ratio) / 2.0), 5)


def edge_slope_multiplier(edge_role: str | None, pitch: str | None) -> tuple[float, str]:
    """Return `(factor, method_name)` respecting geometry rules per edge role:
    - eave, horizontal ridge, parapet, flashing -> 1.0 (no pitch factor)
    - rake -> slope_multiplier(pitch) = sqrt(1 + (rise/12)^2)
    - hip, valley -> hip_valley_multiplier(pitch) = sqrt(1 + (rise/12)^2 / 2)
    """
    role = (edge_role or "").strip().lower()
    if role == "rake":
        return slope_multiplier(pitch), "linear_rake_sloped"
    if role in ("hip", "valley"):
        return hip_valley_multiplier(pitch), f"linear_{role}_geometric"
    if role in ("eave", "ridge", "parapet", "flashing"):
        return 1.0, f"linear_{role}_horizontal"
    return 1.0, "linear_horizontal"


def compute_opening_deductions(
    points: list[list[float]],
    holes: list[list[list[float]]] | None,
    pixels_per_foot: float | None,
    *,
    min_deduction_sqft: float | None = None,
) -> tuple[float | None, float, float, float | None]:
    """Return `(gross_sqft, deducted_sqft, ignored_holes_sqft, net_sqft)`.

    Overlapping holes inside `holes` are unioned cleanly so overlap is never deducted twice.
    When `min_deduction_sqft` is specified (via a confirmed rule), individual cutouts smaller
    than the threshold are preserved in `ignored_holes_sqft` and NOT deducted.
    """
    if not pixels_per_foot:
        return None, 0.0, 0.0, None
    outer = to_polygon(points)
    gross_sqft = max(float(outer.area), 0.0) / (pixels_per_foot ** 2)
    if not holes:
        return round(gross_sqft, 3), 0.0, 0.0, round(gross_sqft, 3)

    kept_geoms = []
    ignored_geoms = []
    for h in holes:
        if len(h) < 3:
            continue
        hp = to_polygon(h).intersection(outer)
        h_sqft = max(float(hp.area), 0.0) / (pixels_per_foot ** 2)
        if min_deduction_sqft is not None and h_sqft < float(min_deduction_sqft):
            ignored_geoms.append(hp)
        else:
            kept_geoms.append(hp)

    deducted_sqft = (
        max(float(unary_union(kept_geoms).area), 0.0) / (pixels_per_foot ** 2)
        if kept_geoms
        else 0.0
    )
    ignored_sqft = (
        max(float(unary_union(ignored_geoms).area), 0.0) / (pixels_per_foot ** 2)
        if ignored_geoms
        else 0.0
    )
    net_sqft = max(gross_sqft - deducted_sqft, 0.0)
    return round(gross_sqft, 3), round(deducted_sqft, 3), round(ignored_sqft, 3), round(net_sqft, 3)


def compute_roof_quantities(
    kind: str,
    points: list[list[float]],
    pixels_per_foot: float | None,
    *,
    holes: list[list[list[float]]] | None = None,
    pitch: str | None = None,
    edge_role: str | None = None,
    min_deduction_sqft: float | None = None,
) -> tuple[float | None, float, float | None]:
    """Return `(plan_quantity, slope_factor, surface_quantity)` for a Roofing item."""
    if kind == "area":
        _, _, _, net_sqft = compute_opening_deductions(
            points, holes, pixels_per_foot, min_deduction_sqft=min_deduction_sqft
        )
        factor = slope_multiplier(pitch)
        if net_sqft is None:
            return None, factor, None
        return round(net_sqft, 3), factor, round(net_sqft * factor, 3)

    plan_qty = compute_quantity(kind, points, pixels_per_foot, holes)
    if kind == "linear":
        factor, _ = edge_slope_multiplier(edge_role, pitch)
        if plan_qty is None:
            return None, factor, None
        return round(plan_qty, 3), factor, round(plan_qty * factor, 3)

    if plan_qty is None:
        return None, 1.0, None
    return round(plan_qty, 3), 1.0, round(plan_qty, 3)


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged: list[tuple[float, float]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e + 1e-6:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _interval_overlap_length(a: tuple[float, float], intervals: list[tuple[float, float]]) -> float:
    total = 0.0
    s0, e0 = a
    for s1, e1 in intervals:
        lo = max(s0, s1)
        hi = min(e0, e1)
        if hi > lo:
            total += hi - lo
    return total


def deduplicate_shared_edges(
    items: list[RoofTakeoffItem],
    pixels_per_foot: float | None,
    *,
    cond_edge_roles: dict[str, str | None] | None = None,
    snap_px: float = 4.0,
) -> dict[str, dict[str, float]]:
    """Detect and deduct shared/coincident linear segments across items of the same edge role.

    When two ridge, hip, valley, eave, or flashing items run along the same line within `snap_px`
    tolerance, the overlapping length is counted only once (on the earlier item), and subsequent
    overlapping items receive exact `deductions_lf` and `net_lf` so shared edges never double-count.
    """
    out: dict[str, dict[str, float]] = {}
    if not pixels_per_foot:
        return out

    # Process deterministically in creation order
    linear_items = [i for i in items if i.kind == "linear" and not i.deleted_at and i.approval_status != "rejected"]
    # Track already-claimed line segments per `(scope, edge_role)`
    claimed: dict[tuple[str, str], list[tuple[float, float, float, float, LineString]]] = defaultdict(list)

    for it in linear_items:
        role = (it.edge_role or (cond_edge_roles or {}).get(it.condition_id) or "linear").lower()
        scope = (it.scope or "new").lower()
        pts = it.points or []
        gross_px = polyline_length(pts) if len(pts) >= 2 else 0.0
        overlap_px = 0.0

        bucket_key = (scope, role)
        item_segs: list[tuple[float, float, float, float, LineString]] = []
        for idx in range(len(pts) - 1):
            x1, y1 = float(pts[idx][0]), float(pts[idx][1])
            x2, y2 = float(pts[idx + 1][0]), float(pts[idx + 1][1])
            seg_len = math.hypot(x2 - x1, y2 - y1)
            if seg_len < 1e-6:
                continue
            ux, uy = (x2 - x1) / seg_len, (y2 - y1) / seg_len
            seg_geom = LineString([(x1, y1), (x2, y2)])

            overlapping_t: list[tuple[float, float]] = []
            for ox1, oy1, ox2, oy2, ogeom in claimed[bucket_key]:
                olen = math.hypot(ox2 - ox1, oy2 - oy1)
                if olen < 1e-6:
                    continue
                oux, ouy = (ox2 - ox1) / olen, (oy2 - oy1) / olen
                if abs(ux * oux + uy * ouy) < 0.985:  # ~10 deg collinearity tolerance
                    continue
                if seg_geom.distance(ogeom) > snap_px:
                    continue
                # Project prior segment endpoints onto this segment's parameter t in [0, seg_len]
                t_a = (ox1 - x1) * ux + (oy1 - y1) * uy
                t_b = (ox2 - x1) * ux + (oy2 - y1) * uy
                lo, hi = max(0.0, min(t_a, t_b)), min(seg_len, max(t_a, t_b))
                if hi - lo > 0.5:
                    overlapping_t.append((lo, hi))

            if overlapping_t:
                merged = _merge_intervals(overlapping_t)
                overlap_px += _interval_overlap_length((0.0, seg_len), merged)
            item_segs.append((x1, y1, x2, y2, seg_geom))

        claimed[bucket_key].extend(item_segs)
        gross_lf = round(gross_px / pixels_per_foot, 3)
        deducted_lf = round(min(overlap_px, gross_px) / pixels_per_foot, 3)
        net_lf = round(max(gross_lf - deducted_lf, 0.0), 3)
        out[it.id] = {"gross_lf": gross_lf, "deductions_lf": deducted_lf, "net_lf": net_lf}
    return out


def detect_overlapping_planes(
    items: list[RoofTakeoffItem],
    pixels_per_foot: float | None,
) -> list[dict[str, Any]]:
    """Detect overlapping area polygons on the same scope & level so double-counted roof planes get flagged."""
    overlaps: list[dict[str, Any]] = []
    if not pixels_per_foot:
        return overlaps
    area_items = [
        i for i in items
        if i.kind == "area" and not i.deleted_at and i.approval_status != "rejected" and len(i.points or []) >= 3
    ]
    geoms: list[tuple[RoofTakeoffItem, Any]] = []
    for it in area_items:
        poly = to_polygon(it.points)
        if it.holes:
            cut = unary_union([to_polygon(h) for h in it.holes if len(h) >= 3])
            poly = poly.difference(cut)
        geoms.append((it, poly))

    for i in range(len(geoms)):
        it_a, g_a = geoms[i]
        for j in range(i + 1, len(geoms)):
            it_b, g_b = geoms[j]
            if (it_a.scope or "new") != (it_b.scope or "new"):
                continue
            if it_a.level_id and it_b.level_id and it_a.level_id != it_b.level_id:
                continue
            inter_px = float(g_a.intersection(g_b).area)
            min_area = min(float(g_a.area), float(g_b.area))
            if inter_px > 1.0 and min_area > 0 and inter_px > 0.01 * min_area:
                overlaps.append({
                    "item_a_id": it_a.id,
                    "item_b_id": it_b.id,
                    "overlap_sqft": round(inter_px / (pixels_per_foot ** 2), 3),
                })
    return overlaps


def ensure_default_roof_conditions(db: Session, project_id: str) -> list[RoofCondition]:
    """Seed standard Roofing conditions the first time a Roofing project opens in Takeoff Studio."""
    existing = (
        db.query(RoofCondition)
        .filter(RoofCondition.project_id == project_id)
        .order_by(RoofCondition.sort_order, RoofCondition.created_at)
        .all()
    )
    if existing:
        return existing
    created: list[RoofCondition] = []
    for idx, spec in enumerate(DEFAULT_ROOF_CONDITIONS):
        cond = RoofCondition(project_id=project_id, sort_order=idx, **spec)
        db.add(cond)
        created.append(cond)
    db.commit()
    for c in created:
        db.refresh(c)
    return created


def recalculate_roof_page_items(db: Session, page: RoofDocumentPage) -> int:
    """Recompute quantities for every non-deleted, non-approved Roofing item on a page."""
    items = (
        db.query(RoofTakeoffItem)
        .filter(RoofTakeoffItem.page_id == page.id, RoofTakeoffItem.deleted_at.is_(None))
        .order_by(RoofTakeoffItem.created_at)
        .all()
    )
    conds = {c.id: c for c in db.query(RoofCondition).filter(RoofCondition.project_id == page.project_id).all()}
    cond_roles = {cid: c.edge_role for cid, c in conds.items()}
    dedup = deduplicate_shared_edges(items, page.pixels_per_foot, cond_edge_roles=cond_roles)
    updated = 0
    for it in items:
        if it.approval_status in ("approved", "rejected"):
            continue
        cond = conds.get(it.condition_id)
        eff_pitch = it.pitch if it.pitch is not None else ((cond.pitch if cond else None) or page.default_pitch)
        eff_role = it.edge_role if it.edge_role is not None else (cond.edge_role if cond else None)
        if it.kind == "linear" and it.id in dedup and page.pixels_per_foot:
            factor, _ = edge_slope_multiplier(eff_role, eff_pitch)
            net_lf = dedup[it.id]["net_lf"]
            it.quantity = net_lf
            it.slope_factor = factor
            it.surface_quantity = round(net_lf * factor, 3)
        else:
            plan_q, factor, surf_q = compute_roof_quantities(
                it.kind,
                it.points,
                page.pixels_per_foot,
                holes=it.holes,
                pitch=eff_pitch,
                edge_role=eff_role,
            )
            it.quantity = plan_q
            it.slope_factor = factor
            it.surface_quantity = surf_q
        updated += 1
    return updated


def roof_summary_by_sheet(db: Session, project_id: str) -> list[dict]:
    """Roll up active Roofing quantities per sheet with slope-adjusted surface sq ft, Roofing Squares, and waste."""
    pages = (
        db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.project_id == project_id,
            RoofDocumentPage.archived_at.is_(None),
            RoofDocumentPage.is_superseded.is_(False),
        )
        .order_by(RoofDocumentPage.created_at, RoofDocumentPage.page_number)
        .all()
    )
    conds = {
        c.id: c
        for c in db.query(RoofCondition)
        .filter(RoofCondition.project_id == project_id)
        .order_by(RoofCondition.sort_order, RoofCondition.created_at)
        .all()
    }
    items = (
        db.query(RoofTakeoffItem)
        .filter(
            RoofTakeoffItem.project_id == project_id,
            RoofTakeoffItem.deleted_at.is_(None),
            RoofTakeoffItem.approval_status != "rejected",
        )
        .all()
    )
    by_page_cond: dict[str, dict[str, list[RoofTakeoffItem]]] = defaultdict(lambda: defaultdict(list))
    for it in items:
        by_page_cond[it.page_id][it.condition_id].append(it)

    out: list[dict] = []
    for p in pages:
        rows: list[dict] = []
        grouped = by_page_cond.get(p.id, {})
        for cid, group_items in grouped.items():
            cond = conds.get(cid)
            if cond is None:
                continue
            unit = "sq ft" if cond.kind == "area" else "lf" if cond.kind == "linear" else "ea"
            missing_scale = cond.kind != "count" and not p.pixels_per_foot
            plan_total = sum((i.quantity or 0.0) for i in group_items)
            surf_total = sum((i.surface_quantity if i.surface_quantity is not None else (i.quantity or 0.0)) for i in group_items)
            waste = float(cond.waste_pct or 0.0)
            total_waste = surf_total * (1.0 + waste / 100.0)
            squares = round(total_waste / 100.0, 2) if cond.kind == "area" else 0.0
            rows.append({
                "condition_id": cond.id,
                "name": cond.name,
                "tag": cond.tag or "",
                "color": cond.color,
                "kind": cond.kind,
                "unit": unit,
                "item_count": len(group_items),
                "plan_quantity": round(plan_total, 2),
                "surface_quantity": round(surf_total, 2),
                "squares": squares,
                "pitch": next((i.pitch for i in group_items if i.pitch), cond.pitch or p.default_pitch),
                "waste_pct": waste,
                "total_with_waste": round(total_waste, 2),
                "missing_scale": missing_scale,
            })
        out.append({
            "sheet_id": p.id,
            "number": p.drawing_number or f"P-{p.page_number}",
            "title": p.extracted_title or "",
            "rows": rows,
        })
    return out


def export_roof_csv(summary: list[dict]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Sheet", "Title", "Condition", "Tag", "Kind", "Unit", "Items", "Plan Qty", "Pitch", "Surface Qty", "Waste %", "Total w/ Waste", "Roofing Squares"])
    for sheet in summary:
        for r in sheet["rows"]:
            writer.writerow([
                sheet["number"],
                sheet["title"],
                r["name"],
                r["tag"],
                r["kind"],
                r["unit"],
                r["item_count"],
                r["plan_quantity"],
                r["pitch"] or "0:12",
                r["surface_quantity"],
                r["waste_pct"],
                r["total_with_waste"],
                r["squares"] if r["kind"] == "area" else "",
            ])
    return buf.getvalue().encode("utf-8")


def export_roof_xlsx(project_name: str, summary: list[dict]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Roofing Takeoff"
    ws.append([f"Roofing Takeoff — {project_name}"])
    ws.append(["Sheet", "Title", "Condition", "Tag", "Kind", "Unit", "Items", "Plan Qty", "Pitch", "Surface Qty", "Waste %", "Total w/ Waste", "Roofing Squares"])
    for sheet in summary:
        for r in sheet["rows"]:
            ws.append([
                sheet["number"],
                sheet["title"],
                r["name"],
                r["tag"],
                r["kind"],
                r["unit"],
                r["item_count"],
                r["plan_quantity"],
                r["pitch"] or "0:12",
                r["surface_quantity"],
                r["waste_pct"],
                r["total_with_waste"],
                r["squares"] if r["kind"] == "area" else "",
            ])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
