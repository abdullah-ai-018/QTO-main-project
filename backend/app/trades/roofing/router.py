"""HTTP routes for the Roofing trade under `/trades/roofing/...`.

Uses shared `PlanFile`, `Sheet`, `Classification(trade="roofing")`, and `TakeoffItem(trade="roofing")`,
while keeping Roofing domain models, rules, products, assemblies, calculations, confirmation workflows,
and 9-sheet BOQ / Excel export strictly modular inside `app/trades/roofing/`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.auth import get_current_user
from app.core.db import get_db
from app.core.deps import get_project, get_sheet
from app.core import trade_scope
from app.models import Classification, Project, Sheet, TakeoffItem, User
from app.trades.roofing import ai as roof_ai
from app.trades.roofing import calculations as roof_calc
from app.trades.roofing import export as roof_export
from app.trades.roofing import processing as roof_proc
from app.trades.roofing import questions as roof_q
from app.trades.roofing import rules as roof_rules
from app.trades.roofing.models import (
    RoofingAssembly,
    RoofingAuditEvent,
    RoofingCalculation,
    RoofingExtractedEntity,
    RoofingItemConfig,
    RoofingLevel,
    RoofingMaterialLayer,
    RoofingProduct,
    RoofingReviewIssue,
    RoofingSheetMeta,
    RoofingSheetReference,
)

router = APIRouter(prefix="/trades/roofing", tags=["roofing"])
TRADE = "roofing"


def _require_roofing_project(db: Session, project_id: str, user: User):
    proj = get_project(db, project_id, user)
    if TRADE not in (proj.trades or []):
        raise HTTPException(409, f"{proj.name} is not bid on roofing.")
    return proj


def _serialize_meta(m: RoofingSheetMeta) -> dict[str, Any]:
    return {
        "sheet_id": m.sheet_id,
        "project_id": m.project_id,
        "detected_page_type": m.detected_page_type,
        "drawing_number": m.drawing_number,
        "extracted_title": m.extracted_title,
        "revision_identifier": m.revision_identifier,
        "classification_confidence": m.classification_confidence,
        "detection_source": m.detection_source,
        "review_status": m.review_status,
        "roof_system": m.roof_system,
        "default_pitch": m.default_pitch,
        "is_superseded": m.is_superseded,
        "superseded_by_sheet_id": m.superseded_by_sheet_id,
        "reviewed_by": m.reviewed_by,
        "reviewed_at": m.reviewed_at.isoformat() if m.reviewed_at else None,
        "review_note": m.review_note,
    }


def _serialize_level(lv: RoofingLevel) -> dict[str, Any]:
    return {
        "id": lv.id,
        "project_id": lv.project_id,
        "name": lv.name,
        "code": lv.code,
        "roof_system": lv.roof_system,
        "elevation_ft": lv.elevation_ft,
        "parapet_height_ft": lv.parapet_height_ft,
        "overhang_width_ft": lv.overhang_width_ft,
        "downspout_height_ft": lv.downspout_height_ft,
        "default_pitch": lv.default_pitch,
        "source_sheet_id": lv.source_sheet_id,
        "sort_order": lv.sort_order,
        "notes": lv.notes,
    }


def _serialize_product(p: RoofingProduct) -> dict[str, Any]:
    return {
        "id": p.id,
        "org_id": p.org_id,
        "project_id": p.project_id,
        "name": p.name,
        "category": p.category,
        "manufacturer": p.manufacturer,
        "sku": p.sku,
        "unit": p.unit,
        "coverage_qty": p.coverage_qty,
        "coverage_unit": p.coverage_unit,
        "roll_width_in": p.roll_width_in,
        "roll_length_ft": p.roll_length_ft,
        "board_width_ft": p.board_width_ft,
        "board_length_ft": p.board_length_ft,
        "bundle_coverage_sqft": p.bundle_coverage_sqft,
        "lap_pct": p.lap_pct,
        "packaging_unit": p.packaging_unit,
        "units_per_package": p.units_per_package,
        "min_order_qty": p.min_order_qty,
        "confirmed_waste_pct": p.confirmed_waste_pct,
        "coverage_verified": p.coverage_verified,
        "verified_by": p.verified_by,
        "verified_at": p.verified_at.isoformat() if p.verified_at else None,
        "notes": p.notes,
    }


def _serialize_assembly(a: RoofingAssembly, layers: list[RoofingMaterialLayer]) -> dict[str, Any]:
    return {
        "id": a.id,
        "project_id": a.project_id,
        "code": a.code,
        "name": a.name,
        "roof_system": a.roof_system,
        "scope": a.scope,
        "attachment_method": a.attachment_method,
        "spec_section": a.spec_section,
        "confirmed_waste_pct": a.confirmed_waste_pct,
        "source_sheet_id": a.source_sheet_id,
        "source_revision": a.source_revision,
        "verified": a.verified,
        "verified_by": a.verified_by,
        "verified_at": a.verified_at.isoformat() if a.verified_at else None,
        "notes": a.notes,
        "layers": [
            {
                "id": ly.id,
                "assembly_id": ly.assembly_id,
                "product_id": ly.product_id,
                "layer_order": ly.layer_order,
                "role": ly.role,
                "material_name": ly.material_name,
                "thickness": ly.thickness,
                "r_value": ly.r_value,
                "confirmed_waste_pct": ly.confirmed_waste_pct,
                "rule_key": ly.rule_key,
                "notes": ly.notes,
            }
            for ly in sorted(layers, key=lambda x: (x.layer_order, x.created_at))
        ],
    }


def _serialize_item_config(c: RoofingItemConfig) -> dict[str, Any]:
    return {
        "item_id": c.item_id,
        "project_id": c.project_id,
        "sheet_id": c.sheet_id,
        "condition_type": c.condition_type,
        "level_id": c.level_id,
        "assembly_id": c.assembly_id,
        "scope": c.scope,
        "edge_role": c.edge_role,
        "pitch": c.pitch,
        "secondary_pitch": c.secondary_pitch,
        "valley_angle_deg": c.valley_angle_deg,
        "parapet_height_ft": c.parapet_height_ft,
        "overhang_width_ft": c.overhang_width_ft,
        "downspout_height_ft": c.downspout_height_ft,
        "ice_water_width_in": c.ice_water_width_in,
        "waste_pct_override": c.waste_pct_override,
        "waste_confirmed": c.waste_confirmed,
        "slope_factor": c.slope_factor,
        "surface_quantity": c.surface_quantity,
        "rule_version": c.rule_version,
        "approval_status": c.approval_status,
        "approved_by": c.approved_by,
        "approved_at": c.approved_at.isoformat() if c.approved_at else None,
        "rejection_reason": c.rejection_reason,
        "ai_suggestion": c.ai_suggestion,
    }


def _serialize_calc(c: RoofingCalculation) -> dict[str, Any]:
    return {
        "id": c.id,
        "project_id": c.project_id,
        "sheet_id": c.sheet_id,
        "item_id": c.item_id,
        "level_id": c.level_id,
        "assembly_id": c.assembly_id,
        "product_id": c.product_id,
        "rule_profile_id": c.rule_profile_id,
        "rule_version": c.rule_version,
        "component_key": c.component_key,
        "material_name": c.material_name,
        "category": c.category,
        "scope": c.scope,
        "unit": c.unit,
        "gross_quantity": c.gross_quantity,
        "deductions_quantity": c.deductions_quantity,
        "net_quantity": c.net_quantity,
        "slope_factor": c.slope_factor,
        "surface_quantity": c.surface_quantity,
        "waste_pct": c.waste_pct,
        "waste_quantity": c.waste_quantity,
        "total_quantity": c.total_quantity,
        "coverage_per_unit": c.coverage_per_unit,
        "packaging_unit": c.packaging_unit,
        "order_quantity": c.order_quantity,
        "calc_status": c.calc_status,
        "pending_reasons": c.pending_reasons or [],
        "missing_inputs": c.missing_inputs or [],
        "formula": c.formula,
        "source_refs": c.source_refs or {},
        "calculated_at": c.calculated_at.isoformat() if c.calculated_at else None,
    }


def _serialize_issue(i: RoofingReviewIssue) -> dict[str, Any]:
    return {
        "id": i.id,
        "project_id": i.project_id,
        "sheet_id": i.sheet_id,
        "item_id": i.item_id,
        "assembly_id": i.assembly_id,
        "rule_profile_id": i.rule_profile_id,
        "issue_type": i.issue_type,
        "severity": i.severity,
        "status": i.status,
        "title": i.title,
        "description": i.description,
        "required_action": i.required_action,
        "affected_items": i.affected_items or [],
        "source_evidence": i.source_evidence or {},
        "resolution_note": i.resolution_note,
        "resolved_by": i.resolved_by,
        "resolved_at": i.resolved_at.isoformat() if i.resolved_at else None,
    }


def _serialize_entity(e: RoofingExtractedEntity) -> dict[str, Any]:
    return {
        "id": e.id,
        "sheet_id": e.sheet_id,
        "page_number": e.page_number,
        "category": e.category,
        "entity_type": e.entity_type,
        "label": e.label,
        "normalized_value": e.normalized_value,
        "raw_text": e.raw_text,
        "bbox": e.bbox,
        "source_type": e.source_type,
        "confidence": e.confidence,
        "verified": e.verified,
        "details": e.details or {},
    }


def _serialize_ref(r: RoofingSheetReference) -> dict[str, Any]:
    return {
        "id": r.id,
        "source_sheet_id": r.source_sheet_id,
        "source_page_number": r.source_page_number,
        "reference_type": r.reference_type,
        "reference_label": r.reference_label,
        "target_drawing_number": r.target_drawing_number,
        "target_sheet_id": r.target_sheet_id,
        "status": r.status,
        "evidence_text": r.evidence_text,
        "confidence": r.confidence,
    }


# ------------------------------------------------------------------ Status & Condition Types

@router.get("/status")
def roofing_status():
    from app.trades.roofing import MODULE

    return {
        "trade": MODULE.key,
        "status": MODULE.status,
        "manual_takeoff": True,
        "ai_intelligence": True,
        "boq_export": True,
        "ai_diagnostics": roof_rules.configured_ai_diagnostics(),
    }


@router.get("/condition-types")
def roofing_condition_types():
    return {
        "types": list(roof_rules.CONDITION_TYPES),
        "pitch_options": list(roof_rules.ROOF_PITCH_OPTIONS),
        "scopes": list(roof_rules.ROOF_SCOPES),
        "confirm_rule_definitions": roof_rules.CONFIRM_RULE_DEFINITIONS,
    }


# ------------------------------------------------------------------ Workspace Bootstrap & By-Sheet

@router.get("/projects/{project_id}/workspace")
def roofing_workspace(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    proj = _require_roofing_project(db, project_id, user)
    sheets = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).order_by(Sheet.sort_order).all()
    existing_meta_ids = {
        m.sheet_id for m in db.query(RoofingSheetMeta).filter(RoofingSheetMeta.project_id == project_id).all()
    }
    if any(s.id not in existing_meta_ids for s in sheets):
        roof_proc.process_project_sheets(db, project_id, actor_email=user.email)

    rule_profile = roof_rules.get_effective_project_rule_profile(
        db, org_id=proj.org_id, project_id=project_id, actor_email=user.email
    )
    items = (
        trade_scope.items_of(
            db.query(TakeoffItem)
            .join(Sheet, Sheet.id == TakeoffItem.sheet_id)
            .filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None), TakeoffItem.deleted_at.is_(None)),
            TRADE,
        )
        .all()
    )
    existing_cfg_ids = {
        c.item_id for c in db.query(RoofingItemConfig).filter(RoofingItemConfig.project_id == project_id).all()
    }
    sheets_by_id = {s.id: s for s in sheets}
    conds_by_id = {
        c.id: c for c in db.query(Classification).filter(Classification.project_id == project_id, Classification.trade == TRADE).all()
    }
    added_cfg = False
    for it in items:
        if it.id not in existing_cfg_ids and it.sheet_id in sheets_by_id:
            roof_calc.ensure_item_config(db, it, sheets_by_id[it.sheet_id], conds_by_id.get(it.classification_id))
            added_cfg = True
    if added_cfg:
        roof_calc.recalculate_project(db, project_id, org_id=proj.org_id, actor_email=user.email)

    db.commit()

    metas = db.query(RoofingSheetMeta).filter(RoofingSheetMeta.project_id == project_id).all()
    levels = db.query(RoofingLevel).filter(RoofingLevel.project_id == project_id).order_by(RoofingLevel.sort_order).all()
    products = (
        db.query(RoofingProduct)
        .filter(RoofingProduct.org_id == proj.org_id)
        .filter((RoofingProduct.project_id.is_(None)) | (RoofingProduct.project_id == project_id))
        .order_by(RoofingProduct.name)
        .all()
    )
    assemblies = db.query(RoofingAssembly).filter(RoofingAssembly.project_id == project_id).order_by(RoofingAssembly.code).all()
    asm_ids = [a.id for a in assemblies]
    layers = (
        db.query(RoofingMaterialLayer).filter(RoofingMaterialLayer.assembly_id.in_(asm_ids)).all()
        if asm_ids else []
    )
    layers_by_asm: dict[str, list[RoofingMaterialLayer]] = {}
    for ly in layers:
        layers_by_asm.setdefault(ly.assembly_id, []).append(ly)

    cfgs = db.query(RoofingItemConfig).filter(RoofingItemConfig.project_id == project_id).all()
    calcs = (
        db.query(RoofingCalculation)
        .filter(RoofingCalculation.project_id == project_id, RoofingCalculation.calc_status.notin_(("stale", "invalidated")))
        .all()
    )
    issues = (
        db.query(RoofingReviewIssue)
        .filter(RoofingReviewIssue.project_id == project_id, RoofingReviewIssue.status == "open")
        .order_by(RoofingReviewIssue.created_at.desc())
        .all()
    )
    entities = db.query(RoofingExtractedEntity).filter(RoofingExtractedEntity.project_id == project_id).all()
    refs = db.query(RoofingSheetReference).filter(RoofingSheetReference.project_id == project_id).all()

    return {
        "project_id": project_id,
        "rule_profile": {
            "id": rule_profile.id,
            "scope": rule_profile.scope,
            "version": rule_profile.version,
            "name": rule_profile.name,
            "rules": roof_rules.merge_rules_with_definitions(rule_profile.rules),
            "pending_confirmations": roof_rules.count_pending_confirmations(rule_profile.rules),
        },
        "sheets_meta": [_serialize_meta(m) for m in metas],
        "levels": [_serialize_level(lv) for lv in levels],
        "products": [_serialize_product(p) for p in products],
        "assemblies": [_serialize_assembly(a, layers_by_asm.get(a.id, [])) for a in assemblies],
        "item_configs": [_serialize_item_config(c) for c in cfgs],
        "calculations": [_serialize_calc(c) for c in calcs],
        "open_issues": [_serialize_issue(i) for i in issues],
        "entities": [_serialize_entity(e) for e in entities[:400]],
        "references": [_serialize_ref(r) for r in refs[:200]],
    }


@router.get("/projects/{project_id}/by-sheet")
def roofing_by_sheet(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_roofing_project(db, project_id, user)
    sheets = db.query(Sheet).filter(Sheet.project_id == project_id, Sheet.archived_at.is_(None)).order_by(Sheet.sort_order).all()
    metas = {m.sheet_id: m for m in db.query(RoofingSheetMeta).filter(RoofingSheetMeta.project_id == project_id).all()}
    calcs = (
        db.query(RoofingCalculation)
        .filter(RoofingCalculation.project_id == project_id, RoofingCalculation.calc_status.notin_(("stale", "invalidated")))
        .all()
    )
    calcs_by_sheet: dict[str, list[RoofingCalculation]] = {}
    for c in calcs:
        calcs_by_sheet.setdefault(c.sheet_id, []).append(c)

    out = []
    for s in sheets:
        m = metas.get(s.id)
        rows = calcs_by_sheet.get(s.id, [])
        totals: dict[str, float] = {}
        pending = 0
        approved = 0
        for c in rows:
            if c.calc_status == "pending" or c.total_quantity is None:
                pending += 1
            elif c.calc_status in ("confirmed", "approved") and c.scope != "existing_to_remain":
                totals[c.unit] = round(totals.get(c.unit, 0.0) + float(c.total_quantity), 2)
                if c.calc_status == "approved":
                    approved += 1
        out.append({
            "sheet_id": s.id,
            "number": (m.drawing_number if m else "") or s.number or f"P-{s.page_index + 1}",
            "title": (m.extracted_title if m else "") or s.title or "",
            "detected_page_type": m.detected_page_type if m else "Other / Unknown",
            "roof_system": m.roof_system if m else None,
            "default_pitch": m.default_pitch if m else None,
            "is_superseded": m.is_superseded if m else False,
            "totals_by_unit": totals,
            "line_count": len(rows),
            "pending_count": pending,
            "approved_count": approved,
        })
    return {"sheets": out}


# ------------------------------------------------------------------ Sheet Meta, Intelligence & Marking AI

class SheetMetaPatch(BaseModel):
    detected_page_type: str | None = None
    roof_system: str | None = None
    default_pitch: str | None = None
    revision_identifier: str | None = None
    review_status: str | None = None
    review_note: str | None = None


@router.patch("/sheets/{sheet_id}/meta")
def update_sheet_meta(
    sheet_id: str,
    body: SheetMetaPatch,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    s = get_sheet(db, sheet_id, user)
    _require_roofing_project(db, s.project_id, user)
    m = db.get(RoofingSheetMeta, sheet_id)
    if not m:
        m = RoofingSheetMeta(sheet_id=sheet_id, project_id=s.project_id, drawing_number=s.number or "", extracted_title=s.title or "")
        db.add(m)
    before = _serialize_meta(m)
    if body.detected_page_type is not None:
        m.detected_page_type = body.detected_page_type
        m.review_status = body.review_status or "corrected"
        m.detection_source = "manual_override"
    if body.roof_system is not None:
        m.roof_system = body.roof_system or None
    if body.default_pitch is not None:
        m.default_pitch = body.default_pitch or None
    if body.revision_identifier is not None:
        m.revision_identifier = body.revision_identifier
    if body.review_status is not None:
        m.review_status = body.review_status
    if body.review_note is not None:
        m.review_note = body.review_note
    m.reviewed_by = user.email
    m.reviewed_at = datetime.now(timezone.utc)

    s.sheet_type = m.detected_page_type

    roof_ai.apply_revision_precedence(db, s.project_id)
    roof_rules.record_audit_event(
        db, project_id=s.project_id, org_id=user.org_id, entity_type="sheet_meta", entity_id=sheet_id,
        action="manual_meta_update", actor_email=user.email, before_state=before, after_state=_serialize_meta(m),
    )
    roof_calc.recalculate_project(db, s.project_id, org_id=user.org_id, actor_email=user.email, sheet_id=sheet_id)
    roof_q.sync_open_questions(db, s.project_id)
    db.commit()
    return _serialize_meta(m)


class AnalyzeSheetBody(BaseModel):
    use_ai: bool = True


@router.post("/sheets/{sheet_id}/analyze")
def analyze_sheet(
    sheet_id: str,
    body: AnalyzeSheetBody = AnalyzeSheetBody(),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    s = get_sheet(db, sheet_id, user)
    _require_roofing_project(db, s.project_id, user)
    if not db.get(RoofingSheetMeta, sheet_id):
        roof_proc.process_project_sheets(db, s.project_id, actor_email=user.email)
    res = roof_ai.analyze_sheet_intelligence(db, sheet=s, use_ai=body.use_ai, actor_email=user.email)
    roof_calc.recalculate_project(db, s.project_id, org_id=user.org_id, actor_email=user.email, sheet_id=sheet_id)
    db.commit()
    return res


class InterpretMarkingBody(BaseModel):
    points: list[list[float]] = Field(min_length=1)
    kind: str = "linear"
    tool: str = "linear"


@router.post("/sheets/{sheet_id}/interpret-marking")
def interpret_marking(
    sheet_id: str,
    body: InterpretMarkingBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    s = get_sheet(db, sheet_id, user)
    _require_roofing_project(db, s.project_id, user)
    m = db.get(RoofingSheetMeta, sheet_id)
    cross_ctx, cross_parapet = roof_ai.build_cross_sheet_context_digest(db, s.project_id, sheet_id)
    from app.models import PlanFile
    from app.services.documents.search import sheet_lines

    lines: list[dict] = []
    pf = db.get(PlanFile, s.file_id) if s.file_id else None
    if pf and pf.path:
        doc_cache: dict[str, Any] = {}
        try:
            lines = sheet_lines(s, pf.path, doc_cache)
        except Exception:
            lines = []
        finally:
            for d in doc_cache.values():
                try:
                    d.close()
                except Exception:
                    pass

    return roof_ai.interpret_roof_marking(
        page_image_path=s.image_path,
        lines=lines,
        points=body.points,
        kind=body.kind,
        tool=body.tool,
        page_number=s.page_index + 1,
        drawing_number=(m.drawing_number if m else "") or s.number or "",
        extracted_title=(m.extracted_title if m else "") or s.title or "",
        page_category=m.detected_page_type if m else "Other / Unknown",
        page_roof_system=m.roof_system if m else None,
        page_default_pitch=m.default_pitch if m else None,
        cross_sheet_context=cross_ctx,
        cross_sheet_parapet_ft=cross_parapet,
    )


@router.get("/sheets/{sheet_id}/intelligence")
def sheet_intelligence(
    sheet_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    s = get_sheet(db, sheet_id, user)
    _require_roofing_project(db, s.project_id, user)
    m = db.get(RoofingSheetMeta, sheet_id)
    ents = db.query(RoofingExtractedEntity).filter(RoofingExtractedEntity.sheet_id == sheet_id).all()
    refs = (
        db.query(RoofingSheetReference)
        .filter((RoofingSheetReference.source_sheet_id == sheet_id) | (RoofingSheetReference.target_sheet_id == sheet_id))
        .all()
    )
    issues = db.query(RoofingReviewIssue).filter(RoofingReviewIssue.sheet_id == sheet_id, RoofingReviewIssue.status == "open").all()
    ent_dicts = [_serialize_entity(e) for e in ents]
    proposed_assemblies = roof_ai.synthesize_proposed_assemblies_from_entities(
        ent_dicts, sheet_id=sheet_id, page_number=s.page_index + 1, drawing_number=(m.drawing_number if m else "") or s.number or ""
    )
    return {
        "sheet_id": sheet_id,
        "meta": _serialize_meta(m) if m else None,
        "entities": ent_dicts,
        "references": [_serialize_ref(r) for r in refs],
        "proposed_assemblies": proposed_assemblies,
        "open_issues": [_serialize_issue(i) for i in issues],
    }


# ------------------------------------------------------------------ Item Config, Approve, Unlock, Reject

class ItemConfigPatch(BaseModel):
    condition_type: str | None = None
    level_id: str | None = None
    assembly_id: str | None = None
    scope: str | None = None
    edge_role: str | None = None
    pitch: str | None = None
    secondary_pitch: str | None = None
    valley_angle_deg: float | None = None
    parapet_height_ft: float | None = None
    overhang_width_ft: float | None = None
    downspout_height_ft: float | None = None
    ice_water_width_in: float | None = None
    waste_pct_override: float | None = None
    waste_confirmed: bool | None = None
    ai_suggestion: dict[str, Any] | None = None


def _get_roofing_item(db: Session, item_id: str, user: User) -> tuple[TakeoffItem, Sheet]:
    it = db.get(TakeoffItem, item_id)
    if not it:
        raise HTTPException(404, "Item not found")
    s = get_sheet(db, it.sheet_id, user)
    _require_roofing_project(db, s.project_id, user)
    cond = db.get(Classification, it.classification_id)
    if not cond or cond.trade != TRADE:
        raise HTTPException(409, "Item does not belong to Roofing trade")
    return it, s


@router.patch("/items/{item_id}/config")
def patch_item_config(
    item_id: str,
    body: ItemConfigPatch,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    it, s = _get_roofing_item(db, item_id, user)
    cond = db.get(Classification, it.classification_id)
    cfg = roof_calc.ensure_item_config(db, it, s, cond)
    if cfg.approval_status == "approved":
        raise HTTPException(409, "Approved item is locked. Unlock it before making edits.")

    before = _serialize_item_config(cfg)
    data = body.model_dump(exclude_unset=True)
    if data.get("level_id"):
        lv = db.get(RoofingLevel, data["level_id"])
        if not lv or lv.project_id != s.project_id:
            raise HTTPException(404, "Roof level not found in this project")
    if data.get("assembly_id"):
        asm = db.get(RoofingAssembly, data["assembly_id"])
        if not asm or asm.project_id != s.project_id:
            raise HTTPException(404, "Roof assembly not found in this project")
    for k, v in data.items():
        setattr(cfg, k, v)
    if "condition_type" in data and data["condition_type"] in roof_rules.CONDITION_TYPE_MAP:
        ct_def = roof_rules.CONDITION_TYPE_MAP[data["condition_type"]]
        if "edge_role" not in data:
            cfg.edge_role = ct_def.get("edge_role")
        if "scope" not in data and ct_def.get("default_scope"):
            cfg.scope = ct_def["default_scope"]
    if cfg.approval_status == "rejected":
        cfg.approval_status = "pending"

    roof_rules.record_audit_event(
        db, project_id=s.project_id, org_id=user.org_id, entity_type="item_config", entity_id=item_id,
        action="update_item_config", actor_email=user.email, before_state=before, after_state=_serialize_item_config(cfg),
    )
    summary = roof_calc.recalculate_project(db, s.project_id, org_id=user.org_id, actor_email=user.email, sheet_id=s.id)
    roof_q.sync_open_questions(db, s.project_id)
    db.commit()
    calcs = (
        db.query(RoofingCalculation)
        .filter(RoofingCalculation.item_id == item_id, RoofingCalculation.calc_status.notin_(("stale", "invalidated")))
        .all()
    )
    return {"config": _serialize_item_config(cfg), "calculations": [_serialize_calc(c) for c in calcs], "recalculation": summary}


@router.post("/items/{item_id}/approve")
def approve_item(item_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    it, s = _get_roofing_item(db, item_id, user)
    cond = db.get(Classification, it.classification_id)
    cfg = roof_calc.ensure_item_config(db, it, s, cond)
    if cfg.approval_status == "approved":
        return {"config": _serialize_item_config(cfg)}

    roof_calc.recalculate_project(db, s.project_id, org_id=user.org_id, actor_email=user.email, sheet_id=s.id)
    active = (
        db.query(RoofingCalculation)
        .filter(RoofingCalculation.item_id == item_id, RoofingCalculation.calc_status.notin_(("stale", "invalidated")))
        .all()
    )
    pending = [c for c in active if c.calc_status == "pending"]
    if pending:
        reasons = sorted({r for c in pending for r in (c.pending_reasons or [])})
        raise HTTPException(409, f"Cannot approve item with pending blockers: {', '.join(reasons) or 'pending inputs'}")

    cfg.approval_status = "approved"
    cfg.approved_by = user.email
    cfg.approved_at = datetime.now(timezone.utc)
    for c in active:
        c.calc_status = "approved"
    roof_rules.record_audit_event(
        db, project_id=s.project_id, org_id=user.org_id, entity_type="item_config", entity_id=item_id,
        action="approve_item", actor_email=user.email, after_state={"approval_status": "approved"},
    )
    db.commit()
    return {"config": _serialize_item_config(cfg), "calculations": [_serialize_calc(c) for c in active]}


@router.post("/items/{item_id}/unlock")
def unlock_item(item_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    it, s = _get_roofing_item(db, item_id, user)
    cond = db.get(Classification, it.classification_id)
    cfg = roof_calc.ensure_item_config(db, it, s, cond)
    cfg.approval_status = "confirmed"
    cfg.approved_by = None
    cfg.approved_at = None
    roof_calc.recalculate_project(db, s.project_id, org_id=user.org_id, actor_email=user.email, sheet_id=s.id)
    roof_rules.record_audit_event(
        db, project_id=s.project_id, org_id=user.org_id, entity_type="item_config", entity_id=item_id,
        action="unlock_item", actor_email=user.email,
    )
    db.commit()
    return {"config": _serialize_item_config(cfg)}


class RejectItemBody(BaseModel):
    reason: str = ""


@router.post("/items/{item_id}/reject")
def reject_item(
    item_id: str,
    body: RejectItemBody = RejectItemBody(),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    it, s = _get_roofing_item(db, item_id, user)
    cond = db.get(Classification, it.classification_id)
    cfg = roof_calc.ensure_item_config(db, it, s, cond)
    cfg.approval_status = "rejected"
    cfg.rejection_reason = (body.reason or "")[:500]
    cfg.approved_by = None
    cfg.approved_at = None
    roof_calc.recalculate_project(db, s.project_id, org_id=user.org_id, actor_email=user.email, sheet_id=s.id)
    roof_rules.record_audit_event(
        db, project_id=s.project_id, org_id=user.org_id, entity_type="item_config", entity_id=item_id,
        action="reject_item", actor_email=user.email, reason=body.reason,
    )
    db.commit()
    return {"config": _serialize_item_config(cfg)}


# ------------------------------------------------------------------ Levels CRUD

class LevelCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    code: str = ""
    roof_system: str = "flat"
    elevation_ft: float | None = None
    parapet_height_ft: float | None = None
    overhang_width_ft: float | None = None
    downspout_height_ft: float | None = None
    default_pitch: str | None = None
    source_sheet_id: str | None = None
    sort_order: int = 0
    notes: str = ""


class LevelPatchBody(BaseModel):
    name: str | None = None
    code: str | None = None
    roof_system: str | None = None
    elevation_ft: float | None = None
    parapet_height_ft: float | None = None
    overhang_width_ft: float | None = None
    downspout_height_ft: float | None = None
    default_pitch: str | None = None
    notes: str | None = None


@router.get("/projects/{project_id}/levels")
def list_levels(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_roofing_project(db, project_id, user)
    rows = db.query(RoofingLevel).filter(RoofingLevel.project_id == project_id).order_by(RoofingLevel.sort_order).all()
    return {"levels": [_serialize_level(lv) for lv in rows]}


@router.post("/projects/{project_id}/levels", status_code=201)
def create_level(
    project_id: str,
    body: LevelCreateBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_roofing_project(db, project_id, user)
    if body.source_sheet_id:
        src = db.get(Sheet, body.source_sheet_id)
        if not src or src.project_id != project_id:
            raise HTTPException(404, "Source sheet not found in this project")
    lv = RoofingLevel(project_id=project_id, **body.model_dump())
    db.add(lv)
    db.flush()
    roof_rules.record_audit_event(
        db, project_id=project_id, org_id=user.org_id, entity_type="level", entity_id=lv.id,
        action="create_level", actor_email=user.email, after_state=_serialize_level(lv),
    )
    db.commit()
    return _serialize_level(lv)


@router.patch("/levels/{level_id}")
def update_level(
    level_id: str,
    body: LevelPatchBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    lv = db.get(RoofingLevel, level_id)
    if not lv:
        raise HTTPException(404, "Roof level not found")
    _require_roofing_project(db, lv.project_id, user)
    before = _serialize_level(lv)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(lv, k, v)
    roof_rules.record_audit_event(
        db, project_id=lv.project_id, org_id=user.org_id, entity_type="level", entity_id=lv.id,
        action="update_level", actor_email=user.email, before_state=before, after_state=_serialize_level(lv),
    )
    roof_calc.recalculate_project(db, lv.project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return _serialize_level(lv)


@router.delete("/levels/{level_id}")
def delete_level(level_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    lv = db.get(RoofingLevel, level_id)
    if not lv:
        raise HTTPException(404, "Roof level not found")
    _require_roofing_project(db, lv.project_id, user)
    pid = lv.project_id
    before = _serialize_level(lv)
    db.query(RoofingItemConfig).filter(RoofingItemConfig.level_id == level_id).update({RoofingItemConfig.level_id: None}, synchronize_session=False)
    db.query(RoofingCalculation).filter(RoofingCalculation.level_id == level_id).update({RoofingCalculation.level_id: None}, synchronize_session=False)
    db.delete(lv)
    roof_rules.record_audit_event(
        db, project_id=pid, org_id=user.org_id, entity_type="level", entity_id=level_id,
        action="delete_level", actor_email=user.email, before_state=before,
    )
    roof_calc.recalculate_project(db, pid, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return {"deleted": level_id}


# ------------------------------------------------------------------ Rules (Confirmation Management)

class RuleUpdateEntry(BaseModel):
    value: Any = None
    unit: str | None = None
    note: str | None = None
    confirm: bool = False
    status: str | None = None


class RuleUpdateBody(BaseModel):
    scope: str = "project"  # project | company
    updates: dict[str, RuleUpdateEntry]
    reason: str = ""
    name: str | None = None


@router.get("/projects/{project_id}/rules")
def get_project_rules(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    proj = _require_roofing_project(db, project_id, user)
    profile = roof_rules.get_effective_project_rule_profile(db, org_id=proj.org_id, project_id=project_id, actor_email=user.email)
    history = (
        db.query(RoofingRuleProfile)
        .filter(RoofingRuleProfile.org_id == proj.org_id)
        .filter((RoofingRuleProfile.project_id == project_id) | (RoofingRuleProfile.project_id.is_(None)))
        .order_by(RoofingRuleProfile.created_at.desc())
        .limit(20)
        .all()
    )
    db.commit()
    return {
        "active": {
            "id": profile.id,
            "scope": profile.scope,
            "version": profile.version,
            "name": profile.name,
            "rules": roof_rules.merge_rules_with_definitions(profile.rules),
            "pending_confirmations": roof_rules.count_pending_confirmations(profile.rules),
        },
        "definitions": roof_rules.CONFIRM_RULE_DEFINITIONS,
        "versions": [
            {"id": h.id, "scope": h.scope, "version": h.version, "is_active": h.is_active, "created_by": h.created_by,
             "created_at": h.created_at.isoformat() if h.created_at else None}
            for h in history
        ],
    }


@router.post("/projects/{project_id}/rules")
def update_project_rules(
    project_id: str,
    body: RuleUpdateBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    proj = _require_roofing_project(db, project_id, user)
    try:
        profile = roof_rules.create_new_rule_version(
            db,
            org_id=proj.org_id,
            scope=body.scope,
            project_id=project_id if body.scope == "project" else None,
            updates={k: v.model_dump(exclude_unset=True) for k, v in body.updates.items()},
            actor_email=user.email,
            name=body.name,
            reason=body.reason,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    summary = roof_calc.recalculate_project(db, project_id, org_id=proj.org_id, actor_email=user.email)
    roof_q.sync_open_questions(db, project_id)
    db.commit()
    return {
        "active": {
            "id": profile.id,
            "scope": profile.scope,
            "version": profile.version,
            "name": profile.name,
            "rules": roof_rules.merge_rules_with_definitions(profile.rules),
            "pending_confirmations": roof_rules.count_pending_confirmations(profile.rules),
        },
        "recalculation": summary,
    }


# ------------------------------------------------------------------ Products & Verified Coverage

class ProductCreateBody(BaseModel):
    project_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    category: str = "membrane"
    manufacturer: str = ""
    sku: str = ""
    unit: str = "SF"
    coverage_qty: float | None = None
    coverage_unit: str | None = None
    roll_width_in: float | None = None
    roll_length_ft: float | None = None
    board_width_ft: float | None = None
    board_length_ft: float | None = None
    bundle_coverage_sqft: float | None = None
    lap_pct: float = 0.0
    packaging_unit: str = "unit"
    units_per_package: float | None = None
    min_order_qty: float | None = None
    confirmed_waste_pct: float | None = None
    coverage_verified: bool = False
    notes: str = ""


class ProductPatchBody(BaseModel):
    name: str | None = None
    category: str | None = None
    manufacturer: str | None = None
    sku: str | None = None
    unit: str | None = None
    coverage_qty: float | None = None
    coverage_unit: str | None = None
    roll_width_in: float | None = None
    roll_length_ft: float | None = None
    board_width_ft: float | None = None
    board_length_ft: float | None = None
    bundle_coverage_sqft: float | None = None
    lap_pct: float | None = None
    packaging_unit: str | None = None
    units_per_package: float | None = None
    min_order_qty: float | None = None
    confirmed_waste_pct: float | None = None
    coverage_verified: bool | None = None
    notes: str | None = None


@router.get("/products")
def list_products(
    project_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(RoofingProduct).filter(RoofingProduct.org_id == user.org_id)
    if project_id:
        _require_roofing_project(db, project_id, user)
        q = q.filter((RoofingProduct.project_id.is_(None)) | (RoofingProduct.project_id == project_id))
    rows = q.order_by(RoofingProduct.name).all()
    return {"products": [_serialize_product(p) for p in rows]}


@router.post("/products", status_code=201)
def create_product(
    body: ProductCreateBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if body.project_id:
        _require_roofing_project(db, body.project_id, user)
    p = RoofingProduct(
        org_id=user.org_id,
        **body.model_dump(),
        verified_by=user.email if body.coverage_verified else None,
        verified_at=datetime.now(timezone.utc) if body.coverage_verified else None,
    )
    db.add(p)
    db.flush()
    roof_rules.record_audit_event(
        db, project_id=body.project_id, org_id=user.org_id, entity_type="product", entity_id=p.id,
        action="create_product", actor_email=user.email, after_state=_serialize_product(p),
    )
    if body.project_id:
        roof_calc.recalculate_project(db, body.project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return _serialize_product(p)


@router.patch("/products/{product_id}")
def update_product(
    product_id: str,
    body: ProductPatchBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    p = db.get(RoofingProduct, product_id)
    if not p or p.org_id != user.org_id:
        raise HTTPException(404, "Product not found")
    if p.project_id:
        _require_roofing_project(db, p.project_id, user)
    before = _serialize_product(p)
    data = body.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(p, k, v)
    if data.get("coverage_verified"):
        p.verified_by = user.email
        p.verified_at = datetime.now(timezone.utc)
    elif data.get("coverage_verified") is False:
        p.verified_by = None
        p.verified_at = None
    roof_rules.record_audit_event(
        db, project_id=p.project_id, org_id=user.org_id, entity_type="product", entity_id=p.id,
        action="update_product", actor_email=user.email, before_state=before, after_state=_serialize_product(p),
    )
    if p.project_id:
        roof_calc.recalculate_project(db, p.project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return _serialize_product(p)


@router.delete("/products/{product_id}")
def delete_product(product_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = db.get(RoofingProduct, product_id)
    if not p or p.org_id != user.org_id:
        raise HTTPException(404, "Product not found")
    if p.project_id:
        _require_roofing_project(db, p.project_id, user)
    pid = p.project_id
    before = _serialize_product(p)
    db.query(RoofingMaterialLayer).filter(RoofingMaterialLayer.product_id == product_id).update({RoofingMaterialLayer.product_id: None}, synchronize_session=False)
    db.query(RoofingCalculation).filter(RoofingCalculation.product_id == product_id).update({RoofingCalculation.product_id: None}, synchronize_session=False)
    db.delete(p)
    roof_rules.record_audit_event(
        db, project_id=pid, org_id=user.org_id, entity_type="product", entity_id=product_id,
        action="delete_product", actor_email=user.email, before_state=before,
    )
    if pid:
        roof_calc.recalculate_project(db, pid, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return {"deleted": product_id}


# ------------------------------------------------------------------ Assemblies & Material Layers

class MaterialLayerIn(BaseModel):
    product_id: str | None = None
    layer_order: int = 0
    role: str = "membrane"
    material_name: str = Field(min_length=1, max_length=200)
    thickness: str = ""
    r_value: float | None = None
    confirmed_waste_pct: float | None = None
    rule_key: str | None = None
    notes: str = ""


class AssemblyCreateBody(BaseModel):
    code: str = Field(min_length=1, max_length=48)
    name: str = Field(min_length=1, max_length=200)
    roof_system: str = "flat"
    scope: str = "new"
    attachment_method: str = ""
    spec_section: str = ""
    confirmed_waste_pct: float | None = None
    source_sheet_id: str | None = None
    verified: bool = False
    notes: str = ""
    layers: list[MaterialLayerIn] = []


class AssemblyPatchBody(BaseModel):
    code: str | None = None
    name: str | None = None
    roof_system: str | None = None
    scope: str | None = None
    attachment_method: str | None = None
    spec_section: str | None = None
    confirmed_waste_pct: float | None = None
    verified: bool | None = None
    notes: str | None = None
    layers: list[MaterialLayerIn] | None = None


@router.get("/projects/{project_id}/assemblies")
def list_assemblies(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require_roofing_project(db, project_id, user)
    asms = db.query(RoofingAssembly).filter(RoofingAssembly.project_id == project_id).order_by(RoofingAssembly.code).all()
    ids = [a.id for a in asms]
    layers = db.query(RoofingMaterialLayer).filter(RoofingMaterialLayer.assembly_id.in_(ids)).all() if ids else []
    by_asm: dict[str, list[RoofingMaterialLayer]] = {}
    for ly in layers:
        by_asm.setdefault(ly.assembly_id, []).append(ly)
    return {"assemblies": [_serialize_assembly(a, by_asm.get(a.id, [])) for a in asms]}


@router.post("/projects/{project_id}/assemblies", status_code=201)
def create_assembly(
    project_id: str,
    body: AssemblyCreateBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_roofing_project(db, project_id, user)
    if body.source_sheet_id:
        src = db.get(Sheet, body.source_sheet_id)
        if not src or src.project_id != project_id:
            raise HTTPException(404, "Source sheet not found in this project")
    for ly in body.layers:
        if ly.product_id:
            prod = db.get(RoofingProduct, ly.product_id)
            if not prod or prod.org_id != user.org_id or (prod.project_id and prod.project_id != project_id):
                raise HTTPException(404, "Referenced roofing product not found")
    payload = body.model_dump(exclude={"layers"})
    a = RoofingAssembly(
        project_id=project_id,
        **payload,
        verified_by=user.email if body.verified else None,
        verified_at=datetime.now(timezone.utc) if body.verified else None,
    )
    db.add(a)
    db.flush()
    created_layers = []
    for idx, ly in enumerate(body.layers):
        row = RoofingMaterialLayer(assembly_id=a.id, **{**ly.model_dump(), "layer_order": ly.layer_order or idx})
        db.add(row)
        created_layers.append(row)
    db.flush()
    roof_rules.record_audit_event(
        db, project_id=project_id, org_id=user.org_id, entity_type="assembly", entity_id=a.id,
        action="create_assembly", actor_email=user.email, after_state=_serialize_assembly(a, created_layers),
    )
    roof_calc.recalculate_project(db, project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return _serialize_assembly(a, created_layers)


@router.patch("/assemblies/{assembly_id}")
def update_assembly(
    assembly_id: str,
    body: AssemblyPatchBody,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    a = db.get(RoofingAssembly, assembly_id)
    if not a:
        raise HTTPException(404, "Assembly not found")
    _require_roofing_project(db, a.project_id, user)
    old_layers = db.query(RoofingMaterialLayer).filter(RoofingMaterialLayer.assembly_id == a.id).all()
    before = _serialize_assembly(a, old_layers)

    data = body.model_dump(exclude_unset=True, exclude={"layers"})
    for k, v in data.items():
        setattr(a, k, v)
    if data.get("verified"):
        a.verified_by = user.email
        a.verified_at = datetime.now(timezone.utc)
    elif data.get("verified") is False:
        a.verified_by = None
        a.verified_at = None

    if body.layers is not None:
        for ly in body.layers:
            if ly.product_id:
                prod = db.get(RoofingProduct, ly.product_id)
                if not prod or prod.org_id != user.org_id or (prod.project_id and prod.project_id != a.project_id):
                    raise HTTPException(404, "Referenced roofing product not found")
        db.query(RoofingMaterialLayer).filter(RoofingMaterialLayer.assembly_id == a.id).delete(synchronize_session=False)
        for idx, ly in enumerate(body.layers):
            db.add(RoofingMaterialLayer(assembly_id=a.id, **{**ly.model_dump(), "layer_order": ly.layer_order or idx}))

    db.flush()
    new_layers = db.query(RoofingMaterialLayer).filter(RoofingMaterialLayer.assembly_id == a.id).all()
    roof_rules.record_audit_event(
        db, project_id=a.project_id, org_id=user.org_id, entity_type="assembly", entity_id=a.id,
        action="update_assembly", actor_email=user.email, before_state=before, after_state=_serialize_assembly(a, new_layers),
    )
    roof_calc.recalculate_project(db, a.project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return _serialize_assembly(a, new_layers)


@router.delete("/assemblies/{assembly_id}")
def delete_assembly(assembly_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    a = db.get(RoofingAssembly, assembly_id)
    if not a:
        raise HTTPException(404, "Assembly not found")
    _require_roofing_project(db, a.project_id, user)
    pid = a.project_id
    layers = db.query(RoofingMaterialLayer).filter(RoofingMaterialLayer.assembly_id == assembly_id).all()
    before = _serialize_assembly(a, layers)
    db.query(RoofingItemConfig).filter(RoofingItemConfig.assembly_id == assembly_id).update({RoofingItemConfig.assembly_id: None}, synchronize_session=False)
    db.query(RoofingCalculation).filter(RoofingCalculation.assembly_id == assembly_id).update({RoofingCalculation.assembly_id: None}, synchronize_session=False)
    db.delete(a)
    roof_rules.record_audit_event(
        db, project_id=pid, org_id=user.org_id, entity_type="assembly", entity_id=assembly_id,
        action="delete_assembly", actor_email=user.email, before_state=before,
    )
    roof_calc.recalculate_project(db, pid, org_id=user.org_id, actor_email=user.email)
    db.commit()
    return {"deleted": assembly_id}


# ------------------------------------------------------------------ Recalculate, Calculations, Issues, Audit

@router.post("/projects/{project_id}/recalculate")
def recalculate_endpoint(
    project_id: str,
    sheet_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    proj = _require_roofing_project(db, project_id, user)
    res = roof_calc.recalculate_project(db, project_id, org_id=proj.org_id, actor_email=user.email, sheet_id=sheet_id)
    roof_q.sync_open_questions(db, project_id)
    db.commit()
    return res


@router.get("/projects/{project_id}/calculations")
def list_calculations(
    project_id: str,
    include_stale: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_roofing_project(db, project_id, user)
    q = db.query(RoofingCalculation).filter(RoofingCalculation.project_id == project_id)
    if not include_stale:
        q = q.filter(RoofingCalculation.calc_status.notin_(("stale", "invalidated")))
    rows = q.order_by(RoofingCalculation.calculated_at.desc()).all()
    return {"calculations": [_serialize_calc(c) for c in rows]}


@router.get("/projects/{project_id}/issues")
def list_issues(
    project_id: str,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_roofing_project(db, project_id, user)
    q = db.query(RoofingReviewIssue).filter(RoofingReviewIssue.project_id == project_id)
    if status:
        q = q.filter(RoofingReviewIssue.status == status)
    rows = q.order_by(RoofingReviewIssue.created_at.desc()).all()
    return {"issues": [_serialize_issue(i) for i in rows]}


class ResolveIssueBody(BaseModel):
    status: str = "resolved"  # resolved | dismissed
    resolution_note: str = ""


@router.post("/issues/{issue_id}/resolve")
def resolve_issue(
    issue_id: str,
    body: ResolveIssueBody = ResolveIssueBody(),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    iss = db.get(RoofingReviewIssue, issue_id)
    if not iss:
        raise HTTPException(404, "Review issue not found")
    _require_roofing_project(db, iss.project_id, user)
    iss.status = body.status if body.status in ("resolved", "dismissed") else "resolved"
    iss.resolution_note = (body.resolution_note or "")[:1000]
    iss.resolved_by = user.email
    iss.resolved_at = datetime.now(timezone.utc)
    roof_rules.record_audit_event(
        db, project_id=iss.project_id, org_id=user.org_id, entity_type="review_issue", entity_id=iss.id,
        action=f"issue_{iss.status}", actor_email=user.email, reason=body.resolution_note,
    )
    roof_q.sync_open_questions(db, iss.project_id)
    db.commit()
    return _serialize_issue(iss)


@router.get("/projects/{project_id}/audit")
def list_audit_events(
    project_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_roofing_project(db, project_id, user)
    rows = (
        db.query(RoofingAuditEvent)
        .filter(RoofingAuditEvent.project_id == project_id)
        .order_by(RoofingAuditEvent.created_at.desc())
        .limit(limit)
        .all()
    )
    return {
        "events": [
            {
                "id": e.id,
                "entity_type": e.entity_type,
                "entity_id": e.entity_id,
                "action": e.action,
                "actor_email": e.actor_email,
                "reason": e.reason,
                "before_state": e.before_state,
                "after_state": e.after_state,
                "created_at": e.created_at.isoformat() if e.created_at else None,
            }
            for e in rows
        ]
    }


# ------------------------------------------------------------------ BOQ & Direct Exports

@router.get("/projects/{project_id}/boq")
def get_project_boq(
    project_id: str,
    category: str | None = None,
    level_id: str | None = None,
    assembly_id: str | None = None,
    scope: str | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    _require_roofing_project(db, project_id, user)
    boq = roof_export.build_roofing_boq(db, project_id)
    lines = boq["lines"]
    if category:
        lines = [ln for ln in lines if ln["category"] == category]
    if level_id:
        lines = [ln for ln in lines if ln["level_id"] == level_id]
    if assembly_id:
        lines = [ln for ln in lines if ln["assembly_id"] == assembly_id]
    if scope:
        lines = [ln for ln in lines if ln["scope"] == scope]
    if status:
        lines = [ln for ln in lines if ln["calc_status"] == status]
    boq["lines"] = lines
    return boq


@router.get("/projects/{project_id}/export.xlsx")
def download_roofing_xlsx(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    proj = _require_roofing_project(db, project_id, user)
    data, media, filename = roof_export.export(db, proj, user, "xlsx")
    return Response(content=data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/projects/{project_id}/export.csv")
def download_roofing_csv(project_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    proj = _require_roofing_project(db, project_id, user)
    data, media, filename = roof_export.export(db, proj, user, "csv")
    return Response(content=data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
