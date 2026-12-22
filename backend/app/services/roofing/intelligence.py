"""Phase 2 Roofing Document Intelligence: revision precedence, page metadata inference,
persistent RoofReviewIssue detection, and structured project/page intelligence aggregation.

Never automatically marks AI/OCR proposals as verified or creates approved takeoff quantities.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.roofing_models import (
    RoofCondition,
    RoofDocument,
    RoofDocumentPage,
    RoofDocumentReference,
    RoofExtractedEntity,
    RoofLevel,
    RoofPageClassification,
    RoofReviewIssue,
    RoofRuleProfile,
    RoofTakeoffItem,
)
from app.services.roofing.extraction import normalize_sheet_key, synthesize_proposed_assemblies_from_entities
from app.services.roofing.rules import count_pending_confirmations, merge_rules_with_definitions, record_audit_event

_REV_TOKEN_RE = re.compile(
    r"\b(?:ADDENDUM|ASI|BULLETIN|REV(?:ISION)?)\s*[#.:-]?\s*(\d{1,4}|[A-Z]{1,2})\b|\bR(\d{1,3})\b",
    re.I,
)
_ROOF_DRAWING_TYPES = {
    "Roof Plan",
    "Roof Framing Plan",
    "Roof Demolition Plan",
    "Roof Drainage Plan",
}


def revision_sort_key(rev_label: str | None, *, doc_created_at: datetime | None = None, replaced: bool = False) -> tuple:
    """Return a deterministic ascending sort key so higher tuples represent newer revisions."""
    raw = (rev_label or "").strip().upper()
    kind_rank = 0
    major = 0
    minor = ""
    if raw:
        m = _REV_TOKEN_RE.search(raw)
        if m:
            if "ADDENDUM" in m.group(0):
                kind_rank = 3
            elif "ASI" in m.group(0) or "BULLETIN" in m.group(0):
                kind_rank = 2
            else:
                kind_rank = 1
            tok = (m.group(1) or m.group(2) or "").strip()
            if tok.isdigit():
                major = int(tok)
            elif tok.isalpha():
                # A=1, B=2, ..., AA=27
                val = 0
                for ch in tok:
                    val = val * 26 + (ord(ch) - ord("A") + 1)
                major = val
            minor = tok
        else:
            kind_rank = 1
            minor = raw
    ts = doc_created_at.timestamp() if doc_created_at else 0.0
    return (0 if replaced else 1, kind_rank, major, minor, ts)


def apply_revision_precedence(db: Session, project_id: str, *, actor_email: str = "system") -> dict[str, Any]:
    """Resolve active vs superseded pages across all non-archived documents in a Roofing project.

    - Explicit `RoofDocument.replaces_id` immediately marks replaced documents' pages as superseded
      by matching normalized sheet keys in the newer document (or marks all replaced pages superseded).
    - When multiple non-archived pages share a real normalized `drawing_number` (not synthetic `P-1`),
      the highest `revision_sort_key` wins and earlier ones get `is_superseded=True` +
      `superseded_by_page_id=winner.id`.
    """
    docs = (
        db.query(RoofDocument)
        .filter(RoofDocument.project_id == project_id, RoofDocument.archived_at.is_(None))
        .all()
    )
    doc_by_id = {d.id: d for d in docs}
    replaced_doc_ids = {d.replaces_id for d in docs if d.replaces_id}

    pages = (
        db.query(RoofDocumentPage)
        .filter(RoofDocumentPage.project_id == project_id, RoofDocumentPage.archived_at.is_(None))
        .order_by(RoofDocumentPage.created_at, RoofDocumentPage.page_number)
        .all()
    )

    by_sheet: dict[str, list[RoofDocumentPage]] = {}
    for p in pages:
        if not p.drawing_number or re.match(r"^P-\d+$", p.drawing_number.strip(), re.I):
            p.is_superseded = p.document_id in replaced_doc_ids
            p.superseded_by_page_id = None
            continue
        skey = normalize_sheet_key(p.drawing_number)
        if skey:
            by_sheet.setdefault(skey, []).append(p)

    superseded_updates = 0
    active_count = 0
    superseded_count = 0

    for skey, group in by_sheet.items():
        if len(group) == 1:
            only = group[0]
            replaced_flag = only.document_id in replaced_doc_ids
            if only.is_superseded != replaced_flag or (not replaced_flag and only.superseded_by_page_id is not None):
                only.is_superseded = replaced_flag
                if not replaced_flag:
                    only.superseded_by_page_id = None
                superseded_updates += 1
            if only.is_superseded:
                superseded_count += 1
            else:
                active_count += 1
            continue

        ranked = sorted(
            group,
            key=lambda pg: (
                revision_sort_key(
                    pg.revision_identifier or (doc_by_id.get(pg.document_id).revision_label if doc_by_id.get(pg.document_id) else None),
                    doc_created_at=doc_by_id.get(pg.document_id).created_at if doc_by_id.get(pg.document_id) else pg.created_at,
                    replaced=(pg.document_id in replaced_doc_ids),
                ),
                pg.page_number,
            ),
        )
        winner = ranked[-1]
        if winner.is_superseded or winner.superseded_by_page_id is not None:
            winner.is_superseded = False
            winner.superseded_by_page_id = None
            superseded_updates += 1
        active_count += 1

        for older in ranked[:-1]:
            if not older.is_superseded or older.superseded_by_page_id != winner.id:
                older.is_superseded = True
                older.superseded_by_page_id = winner.id
                superseded_updates += 1
            superseded_count += 1

    if superseded_updates:
        record_audit_event(
            db,
            project_id=project_id,
            entity_type="document_revision",
            entity_id=project_id,
            action="precedence_updated",
            actor_email=actor_email,
            after_state={"superseded_pages": superseded_count, "active_sheet_groups": active_count},
        )

    return {"superseded_pages": superseded_count, "active_sheets": active_count, "updated": superseded_updates}


def sync_page_inferred_metadata(page: RoofDocumentPage, entities: list[dict] | list[RoofExtractedEntity]) -> None:
    """Apply unverified inferred `roof_system` and `default_pitch` to a page from extracted entities."""
    systems: set[str] = set()
    pitches: list[str] = []
    for ent in entities:
        etype = ent["entity_type"] if isinstance(ent, dict) else ent.entity_type
        norm = ent["normalized_value"] if isinstance(ent, dict) else ent.normalized_value
        details = ent.get("details") if isinstance(ent, dict) else ent.details
        if etype in ("roof_system", "ai_roof_system") and details:
            rs = str(details.get("roof_system") or "").lower()
            if rs in ("pitched", "flat", "mixed"):
                systems.add(rs)
        elif etype in ("rise_run", "roof_slope"):
            m = re.search(r"(\d{1,2}(?:/\d{1,2}|\.\d+)?\s*[:/]\s*12)", str(norm or ""))
            if m:
                pitches.append(m.group(1).replace(" ", ""))

    if systems:
        page.roof_system = "mixed" if len(systems) > 1 else next(iter(systems))
    if not page.default_pitch and len(set(pitches)) == 1:
        page.default_pitch = pitches[0][:24]


def _upsert_auto_issue(
    db: Session,
    *,
    project_id: str,
    document_id: str | None,
    page_id: str | None,
    issue_type: str,
    severity: str,
    title: str,
    description: str,
    required_action: str,
    source_evidence: dict,
    takeoff_item_id: str | None = None,
    affected_items: list[str] | None = None,
) -> RoofReviewIssue:
    existing = (
        db.query(RoofReviewIssue)
        .filter(
            RoofReviewIssue.project_id == project_id,
            RoofReviewIssue.page_id == page_id,
            RoofReviewIssue.issue_type == issue_type,
        )
        .first()
    )
    evidence = {"auto_generated": True, **(source_evidence or {})}
    if existing:
        if existing.status in ("resolved", "dismissed") and not (existing.source_evidence or {}).get("auto_generated"):
            return existing
        existing.document_id = document_id
        existing.takeoff_item_id = takeoff_item_id
        existing.severity = severity
        existing.status = "open"
        existing.title = title[:255]
        existing.description = description[:2000]
        existing.required_action = required_action[:2000]
        if affected_items is not None:
            existing.affected_items = affected_items
        existing.source_evidence = evidence
        existing.resolved_by = None
        existing.resolved_at = None
        return existing

    row = RoofReviewIssue(
        project_id=project_id,
        document_id=document_id,
        page_id=page_id,
        takeoff_item_id=takeoff_item_id,
        issue_type=issue_type,
        severity=severity,
        status="open",
        title=title[:255],
        description=description[:2000],
        required_action=required_action[:2000],
        affected_items=affected_items or [],
        source_evidence=evidence,
    )
    db.add(row)
    return row


def _resolve_auto_issue(db: Session, *, project_id: str, page_id: str | None, issue_type: str, note: str) -> None:
    existing = (
        db.query(RoofReviewIssue)
        .filter(
            RoofReviewIssue.project_id == project_id,
            RoofReviewIssue.page_id == page_id,
            RoofReviewIssue.issue_type == issue_type,
            RoofReviewIssue.status == "open",
        )
        .first()
    )
    if existing and (existing.source_evidence or {}).get("auto_generated"):
        existing.status = "resolved"
        existing.resolution_note = note
        existing.resolved_by = "system"
        existing.resolved_at = datetime.now(timezone.utc)


def generate_document_review_issues(db: Session, project_id: str) -> dict[str, int]:
    """Audit active non-superseded pages in `project_id` and generate/update `RoofReviewIssue` rows."""
    pages = (
        db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.project_id == project_id,
            RoofDocumentPage.archived_at.is_(None),
            RoofDocumentPage.is_superseded.is_(False),
        )
        .all()
    )
    cls_by_page = {
        c.page_id: c
        for c in db.query(RoofPageClassification).filter(RoofPageClassification.project_id == project_id).all()
    }
    ents = (
        db.query(RoofExtractedEntity)
        .filter(RoofExtractedEntity.project_id == project_id)
        .all()
    )
    ents_by_page: dict[str, list[RoofExtractedEntity]] = {}
    for e in ents:
        ents_by_page.setdefault(e.page_id, []).append(e)

    # Check whether ANY active page or RoofLevel in the project supplies a numeric parapet height
    active_page_ids = {p.id for p in pages}
    has_project_parapet = any(
        e.entity_type == "parapet_height" and e.page_id in active_page_ids
        for e in ents
    ) or (
        db.query(RoofLevel)
        .filter(RoofLevel.project_id == project_id, RoofLevel.parapet_height_ft.isnot(None))
        .count()
        > 0
    )

    # Check project-wide parapet height conflicts (> 0.25 ft divergence without distinct level labeling)
    parapet_values = sorted({
        round(float((e.details or {}).get("height_ft")), 2)
        for e in ents
        if e.page_id in active_page_ids and e.entity_type == "parapet_height" and isinstance((e.details or {}).get("height_ft"), (int, float))
    })

    opened = 0
    resolved = 0

    for page in pages:
        cls_row = cls_by_page.get(page.id)
        cat = cls_row.detected_page_type if cls_row else "Other / Unknown"
        rev_status = cls_row.review_status if cls_row else "unverified"
        page_ents = ents_by_page.get(page.id, [])
        types_set = {e.entity_type for e in page_ents}
        norms_set = {e.normalized_value for e in page_ents}

        # 1. Uncertain / unclassified roofing page
        if cls_row and (rev_status == "needs_review" or (cat == "Other / Unknown" and len(page_ents) >= 3)):
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=page.document_id,
                page_id=page.id,
                issue_type="uncertain_ai",
                severity="warning",
                title=f"Confirm sheet classification for {page.drawing_number or f'Page {page.page_number}'}",
                description=f"Detected category '{cat}' (confidence {cls_row.classification_confidence:.2f}, source {cls_row.detection_source}) requires estimator verification.",
                required_action="Verify or manually correct sheet category in Roofing Pages.",
                source_evidence={"page_number": page.page_number, "drawing_number": page.drawing_number, "confidence": cls_row.classification_confidence},
            )
            opened += 1
        else:
            _resolve_auto_issue(db, project_id=project_id, page_id=page.id, issue_type="uncertain_ai", note="Classification verified/settled.")
            resolved += 1

        # 2. Missing calibrated / verified scale on measurement sheets
        if cat in _ROOF_DRAWING_TYPES and (not page.pixels_per_foot or not page.scale_verified):
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=page.document_id,
                page_id=page.id,
                issue_type="missing_scale",
                severity="blocking" if not page.pixels_per_foot else "warning",
                title=f"Verify drawing scale on {page.drawing_number or f'Page {page.page_number}'}",
                description=f"Sheet '{page.extracted_title or cat}' has scale_text={page.scale_text!r} and scale_verified={page.scale_verified}.",
                required_action="Calibrate 2-point scale or confirm detected scale before trusting takeoff quantities.",
                source_evidence={"page_number": page.page_number, "scale_text": page.scale_text, "pixels_per_foot": page.pixels_per_foot},
            )
            opened += 1
        else:
            _resolve_auto_issue(db, project_id=project_id, page_id=page.id, issue_type="missing_scale", note="Scale calibrated and verified.")

        # 3. Missing pitch on pitched plans
        is_pitched_page = page.roof_system == "pitched" or any(e.normalized_value == "PITCHED" for e in page_ents if e.entity_type in ("roof_system", "ai_roof_system"))
        if is_pitched_page and cat in ("Roof Plan", "Roof Framing Plan") and not page.default_pitch and not ({"roof_slope", "rise_run"} & types_set):
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=page.document_id,
                page_id=page.id,
                issue_type="missing_pitch",
                severity="warning",
                title=f"Missing roof pitch on pitched plan {page.drawing_number or f'P{page.page_number}'}",
                description="Pitched roofing indicators detected, but no explicit rise:run pitch ratio (e.g. 6:12) was found.",
                required_action="Inspect section/elevation or enter default pitch for this roof plan.",
                source_evidence={"page_number": page.page_number},
            )
            opened += 1
        else:
            _resolve_auto_issue(db, project_id=project_id, page_id=page.id, issue_type="missing_pitch", note="Pitch present or non-pitched sheet.")

        # 4. Missing parapet height when parapet exists on Roof Plan
        mentions_parapet = "PARAPET" in norms_set or "COPING" in norms_set or any("PARAPET" in e.raw_text.upper() for e in page_ents)
        if cat == "Roof Plan" and mentions_parapet and not has_project_parapet:
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=page.document_id,
                page_id=page.id,
                issue_type="missing_parapet_height",
                severity="warning",
                title=f"Parapet height missing across project sheets (referenced on {page.drawing_number or f'P{page.page_number}'})",
                description="Parapet/coping wall callouts appear on the Roof Plan, but no numeric parapet height was extracted from sections, elevations, or details.",
                required_action="Review Building Section / Detail parapet height and record on RoofLevel or parapet run.",
                source_evidence={"page_number": page.page_number},
            )
            opened += 1
        else:
            _resolve_auto_issue(db, project_id=project_id, page_id=page.id, issue_type="missing_parapet_height", note="Parapet height resolved.")

        # 5. Missing assembly specification on Roof Plan / Roof Assembly Schedule
        has_assembly_info = bool({"ai_roof_assembly", "assembly_id", "membrane_type", "insulation_spec", "layer_sequence"} & types_set)
        if cat in ("Roof Plan", "Roof Assembly Schedule") and not has_assembly_info:
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=page.document_id,
                page_id=page.id,
                issue_type="missing_assembly",
                severity="warning",
                title=f"Roof assembly / membrane spec not found on {page.drawing_number or f'P{page.page_number}'}",
                description=f"'{cat}' does not show an identified membrane, insulation thickness/R-value, or assembly schedule code.",
                required_action="Check linked Detail / Specification sheets or define the project RoofAssembly.",
                source_evidence={"page_number": page.page_number, "category": cat},
            )
            opened += 1
        else:
            _resolve_auto_issue(db, project_id=project_id, page_id=page.id, issue_type="missing_assembly", note="Assembly/membrane entities present.")

        # 6. Ambiguous/conflicting multiple slope values on same page without clear zone labels
        slope_vals = {
            e.normalized_value
            for e in page_ents
            if e.entity_type == "rise_run"
        }
        if len(slope_vals) > 2:
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=page.document_id,
                page_id=page.id,
                issue_type="conflicting_info",
                severity="info",
                title=f"Multiple roof slope values detected on {page.drawing_number or f'P{page.page_number}'}",
                description=f"Found multiple slope annotations ({', '.join(sorted(slope_vals)[:6])}). Verify each plane pitch independently.",
                required_action="Assign explicit pitch per roof plane during takeoff.",
                source_evidence={"slopes": sorted(slope_vals)},
            )
            opened += 1

    # Project-wide conflicting parapet height check (e.g. two sections reporting differing heights)
    if len(parapet_values) > 1 and (max(parapet_values) - min(parapet_values)) > 0.25:
        _upsert_auto_issue(
            db,
            project_id=project_id,
            document_id=None,
            page_id=None,
            issue_type="conflicting_info",
            severity="warning",
            title=f"Multiple parapet heights extracted ({min(parapet_values):.2f} ft to {max(parapet_values):.2f} ft)",
            description="Different parapet heights were found across sections/elevations; assign the applicable height to each RoofLevel.",
            required_action="Verify parapet height per level in Building Sections / Roof Details.",
            source_evidence={"parapet_heights_ft": parapet_values},
        )
        opened += 1

    # 7. Conflicting roof elevations on matching datum names across active sheets (> 0.5 ft spread)
    elevs_by_name: dict[str, set[float]] = {}
    for e in ents:
        if e.page_id not in active_page_ids or e.entity_type != "roof_level":
            continue
        el = (e.details or {}).get("elevation_ft")
        name = str((e.details or {}).get("level_name") or e.normalized_value or "").upper()
        if name and isinstance(el, (int, float)):
            elevs_by_name.setdefault(name, set()).add(round(float(el), 2))
    for lname, vals in elevs_by_name.items():
        if len(vals) > 1 and (max(vals) - min(vals)) > 0.5:
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=None,
                page_id=None,
                issue_type="conflicting_info",
                severity="warning",
                title=f"Conflicting elevation datums for '{lname}' ({min(vals):.2f}' vs {max(vals):.2f}')",
                description=f"Multiple elevations found for datum '{lname}' across project sheets.",
                required_action="Confirm applicable elevation and RoofLevel assignment.",
                source_evidence={"level_name": lname, "elevations_ft": sorted(vals)},
            )
            opened += 1

    # 8. Unlinked roof details / missing referenced detail or section sheets
    pending_refs = (
        db.query(RoofDocumentReference)
        .filter(
            RoofDocumentReference.project_id == project_id,
            RoofDocumentReference.source_page_id.in_(active_page_ids),
            RoofDocumentReference.status == "pending",
            RoofDocumentReference.reference_type.in_(("roof_plan_to_detail", "roof_plan_to_section", "roof_plan_to_assembly_schedule")),
        )
        .all()
    ) if active_page_ids else []
    page_by_id = {p.id: p for p in pages}
    for pref in pending_refs:
        src_p = page_by_id.get(pref.source_page_id)
        _upsert_auto_issue(
            db,
            project_id=project_id,
            document_id=pref.document_id,
            page_id=pref.source_page_id,
            issue_type="unlinked_detail",
            severity="warning",
            title=f"Unlinked detail/section reference '{pref.reference_label}' on {src_p.drawing_number if src_p else f'P{pref.source_page_number}'}",
            description=f"Callout '{pref.reference_label}' targets sheet '{pref.target_drawing_number or 'unknown'}' which was not matched in active sheets.",
            required_action="Upload the referenced detail/section sheet or verify drawing number normalization.",
            source_evidence={"reference_label": pref.reference_label, "target_drawing_number": pref.target_drawing_number},
        )
        opened += 1

    # 9. Ambiguous component classification & unsupported calculation assumptions on drawn items
    active_items = (
        db.query(RoofTakeoffItem)
        .filter(
            RoofTakeoffItem.project_id == project_id,
            RoofTakeoffItem.deleted_at.is_(None),
            RoofTakeoffItem.approval_status != "rejected",
        )
        .all()
    )
    conds = {c.id: c for c in db.query(RoofCondition).filter(RoofCondition.project_id == project_id).all()}
    rule_prof = (
        db.query(RoofRuleProfile)
        .filter(RoofRuleProfile.project_id == project_id, RoofRuleProfile.is_active.is_(True))
        .first()
    )
    rules_merged = merge_rules_with_definitions(rule_prof.rules if rule_prof else None)

    for it in active_items:
        p = page_by_id.get(it.page_id)
        cond = conds.get(it.condition_id)
        eff_role = it.edge_role or (cond.edge_role if cond else None)
        if p and p.roof_system == "pitched" and eff_role == "parapet":
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=p.document_id,
                page_id=p.id,
                issue_type="ambiguous_component",
                severity="warning",
                title=f"Parapet condition on pitched sheet {p.drawing_number}",
                description=f"Item '{cond.name if cond else it.id[:6]}' uses parapet edge role on a sheet detected as pitched.",
                required_action="Confirm whether this run is Eave/Rake or mixed flat/pitched parapet.",
                source_evidence={"takeoff_item_id": it.id, "page_roof_system": p.roof_system, "edge_role": eff_role},
                takeoff_item_id=it.id,
                affected_items=[it.id],
            )
            opened += 1
        if eff_role in ("hip", "valley") and rules_merged.get("hip_valley_nonstandard_factor", {}).get("status") != "confirmed":
            _upsert_auto_issue(
                db,
                project_id=project_id,
                document_id=p.document_id if p else None,
                page_id=it.page_id,
                issue_type="unsupported_assumption",
                severity="info",
                title=f"Standard 90° hip/valley assumption used on {eff_role} run",
                description="Calculated using equal-slope 90° corner formula while company rule 'hip_valley_nonstandard_factor' is unconfirmed.",
                required_action="Confirm 'hip_valley_nonstandard_factor' or verify adjacent plane slopes match.",
                source_evidence={"takeoff_item_id": it.id, "rule_key": "hip_valley_nonstandard_factor"},
                takeoff_item_id=it.id,
                affected_items=[it.id],
            )
            opened += 1

    return {"opened_or_updated": opened, "resolved": resolved}


def build_cross_sheet_context_digest(db: Session, project_id: str, page_id: str | None = None) -> tuple[str, float | None]:
    """Build a concise cross-sheet project context digest (sections, elevations, details, levels, parapet heights)
    so AI and marking interpretation understand linked sheets rather than inspecting pages in isolation."""
    pages = (
        db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.project_id == project_id,
            RoofDocumentPage.archived_at.is_(None),
            RoofDocumentPage.is_superseded.is_(False),
        )
        .order_by(RoofDocumentPage.page_number)
        .all()
    )
    if not pages:
        return "", None
    active_ids = {p.id for p in pages}
    cls_by_page = {
        c.page_id: c.detected_page_type
        for c in db.query(RoofPageClassification).filter(RoofPageClassification.project_id == project_id).all()
    }
    ents = (
        db.query(RoofExtractedEntity)
        .filter(RoofExtractedEntity.project_id == project_id, RoofExtractedEntity.page_id.in_(active_ids))
        .order_by(RoofExtractedEntity.confidence.desc())
        .all()
    )
    lines: list[str] = []
    parapet_heights: list[float] = []
    seen_snippets: set[str] = set()

    for p in pages:
        if p.id == page_id:
            continue
        cat = cls_by_page.get(p.id, "Other")
        p_ents = [e for e in ents if e.page_id == p.id]
        highlights: list[str] = []
        for e in p_ents:
            if e.entity_type in (
                "parapet_height", "flashing_height", "roof_level", "membrane_type",
                "insulation_spec", "ai_roof_assembly", "roof_slope", "rise_run", "demo_scope",
            ):
                snippet = f"{e.entity_type}={e.label}"
                if snippet not in seen_snippets and len(highlights) < 6:
                    seen_snippets.add(snippet)
                    highlights.append(snippet)
                if e.entity_type == "parapet_height" and isinstance((e.details or {}).get("height_ft"), (int, float)):
                    parapet_heights.append(float(e.details["height_ft"]))
        if highlights:
            lines.append(f"[{p.drawing_number or f'P{p.page_number}'} ({cat})]: " + "; ".join(highlights))

    # Also include confirmed/project RoofLevels & RoofAssemblies
    levels = db.query(RoofLevel).filter(RoofLevel.project_id == project_id).all()
    for lvl in levels:
        if lvl.parapet_height_ft is not None:
            parapet_heights.append(float(lvl.parapet_height_ft))
        lines.append(f"[Level {lvl.name}]: system={lvl.roof_system}, el={lvl.elevation_ft}, parapet_ft={lvl.parapet_height_ft}, pitch={lvl.default_pitch}")

    resolved_parapet = round(parapet_heights[0], 3) if len(set(round(x, 2) for x in parapet_heights)) == 1 else (round(parapet_heights[0], 3) if parapet_heights else None)
    return "\n".join(lines)[:3500], resolved_parapet


def build_page_intelligence_payload(db: Session, page: RoofDocumentPage) -> dict[str, Any]:
    """Assemble structured Phase 2 document intelligence for a single Roofing page."""
    cls_row = db.query(RoofPageClassification).filter(RoofPageClassification.page_id == page.id).first()
    ents = (
        db.query(RoofExtractedEntity)
        .filter(RoofExtractedEntity.page_id == page.id)
        .order_by(RoofExtractedEntity.category, RoofExtractedEntity.confidence.desc())
        .all()
    )
    outbound = (
        db.query(RoofDocumentReference)
        .filter(RoofDocumentReference.source_page_id == page.id)
        .order_by(RoofDocumentReference.reference_label)
        .all()
    )
    inbound = (
        db.query(RoofDocumentReference)
        .filter(RoofDocumentReference.target_page_id == page.id)
        .order_by(RoofDocumentReference.source_page_number)
        .all()
    )
    issues = (
        db.query(RoofReviewIssue)
        .filter(RoofReviewIssue.page_id == page.id, RoofReviewIssue.status == "open")
        .all()
    )

    def _serialize_ent(e: RoofExtractedEntity) -> dict[str, Any]:
        return {
            "id": e.id,
            "document_id": e.document_id,
            "page_id": e.page_id,
            "page_number": e.page_number,
            "category": e.category,
            "entity_type": e.entity_type,
            "label": e.label,
            "normalized_value": e.normalized_value,
            "raw_text": e.raw_text,
            "bbox": e.bbox,
            "confidence": e.confidence,
            "source_type": e.source_type,
            "verified": e.verified,
            "details": e.details or {},
        }

    ent_dicts = [_serialize_ent(e) for e in ents]
    proposed_assemblies = synthesize_proposed_assemblies_from_entities(
        ent_dicts,
        document_id=page.document_id,
        page_id=page.id,
        page_number=page.page_number,
        drawing_number=page.drawing_number,
    )

    return {
        "page_id": page.id,
        "document_id": page.document_id,
        "page_number": page.page_number,
        "drawing_number": page.drawing_number,
        "extracted_title": page.extracted_title,
        "revision_identifier": page.revision_identifier,
        "is_superseded": page.is_superseded,
        "superseded_by_page_id": page.superseded_by_page_id,
        "roof_system": page.roof_system,
        "default_pitch": page.default_pitch,
        "scale_text": page.scale_text,
        "scale_verified": page.scale_verified,
        "detected_page_type": cls_row.detected_page_type if cls_row else "Other / Unknown",
        "classification_confidence": cls_row.classification_confidence if cls_row else 0.0,
        "review_status": cls_row.review_status if cls_row else "unverified",
        "levels": [e for e in ent_dicts if e["entity_type"] in ("roof_level", "ai_roof_level", "roof_elevation")],
        "slopes_and_pitches": [e for e in ent_dicts if e["entity_type"] in ("roof_slope", "rise_run", "slope_callout")],
        "heights": [e for e in ent_dicts if e["entity_type"] in ("parapet_height", "flashing_height", "overhang_dimension")],
        "assemblies_and_materials": [
            e
            for e in ent_dicts
            if e["entity_type"] in ("ai_roof_assembly", "assembly_id", "membrane_type", "insulation_spec", "material_thickness", "cover_board", "vapor_barrier", "layer_sequence", "attachment_req")
        ],
        "proposed_assemblies": proposed_assemblies,
        "drainage": [e for e in ent_dicts if e["category"] == "drainage"],
        "equipment_and_penetrations": [e for e in ent_dicts if e["category"] == "equipment"],
        "demolition_scope": [e for e in ent_dicts if e["category"] == "demolition"],
        "products_and_coverage": [e for e in ent_dicts if e["category"] == "specification"],
        "cross_sheet_references": [
            {
                "id": r.id,
                "reference_type": r.reference_type,
                "reference_label": r.reference_label,
                "target_drawing_number": r.target_drawing_number,
                "target_page_id": r.target_page_id,
                "status": r.status,
                "bbox": r.bbox,
                "confidence": r.confidence,
                "evidence_text": r.evidence_text,
            }
            for r in outbound
        ],
        "inbound_references_count": len(inbound),
        "open_issues_count": len(issues),
    }


def build_project_intelligence_summary(db: Session, project_id: str, *, include_superseded: bool = False) -> dict[str, Any]:
    """Aggregate structured Phase 2 document intelligence across all active pages of a Roofing project."""
    docs = (
        db.query(RoofDocument)
        .filter(RoofDocument.project_id == project_id, RoofDocument.archived_at.is_(None))
        .order_by(RoofDocument.created_at.desc())
        .all()
    )
    page_q = db.query(RoofDocumentPage).filter(
        RoofDocumentPage.project_id == project_id,
        RoofDocumentPage.archived_at.is_(None),
    )
    if not include_superseded:
        page_q = page_q.filter(RoofDocumentPage.is_superseded.is_(False))
    pages = page_q.order_by(RoofDocumentPage.created_at, RoofDocumentPage.page_number).all()

    superseded_count = (
        db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.project_id == project_id,
            RoofDocumentPage.archived_at.is_(None),
            RoofDocumentPage.is_superseded.is_(True),
        )
        .count()
    )

    page_payloads = [build_page_intelligence_payload(db, p) for p in pages]
    open_issues = (
        db.query(RoofReviewIssue)
        .filter(RoofReviewIssue.project_id == project_id, RoofReviewIssue.status == "open")
        .order_by(RoofReviewIssue.created_at.desc())
        .all()
    )
    systems = {p["roof_system"] for p in page_payloads if p.get("roof_system")}
    if len(systems) > 1 or "mixed" in systems:
        proj_system = "mixed"
    elif systems:
        proj_system = next(iter(systems))
    else:
        proj_system = "unknown"

    def _collect(field: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for pp in page_payloads:
            for item in pp.get(field, []):
                out.append({**item, "drawing_number": pp["drawing_number"], "extracted_title": pp["extracted_title"]})
        return out

    return {
        "project_id": project_id,
        "roof_system": proj_system,
        "document_count": len(docs),
        "active_page_count": len(pages),
        "superseded_page_count": superseded_count,
        "documents": [
            {
                "document_id": d.id,
                "filename": d.filename,
                "revision_label": d.revision_label,
                "status": d.status,
                "ai_status": d.ai_status,
                "ai_error": d.ai_error,
            }
            for d in docs
        ],
        "levels": _collect("levels"),
        "slopes_and_pitches": _collect("slopes_and_pitches"),
        "heights": _collect("heights"),
        "assemblies_and_materials": _collect("assemblies_and_materials"),
        "proposed_assemblies": _collect("proposed_assemblies"),
        "drainage": _collect("drainage"),
        "equipment_and_penetrations": _collect("equipment_and_penetrations"),
        "demolition_scope": _collect("demolition_scope"),
        "products_and_coverage": _collect("products_and_coverage"),
        "pages": page_payloads,
        "open_issues_count": len(open_issues),
        "open_issues": [
            {
                "id": i.id,
                "page_id": i.page_id,
                "issue_type": i.issue_type,
                "severity": i.severity,
                "status": i.status,
                "title": i.title,
                "description": i.description,
                "required_action": i.required_action,
            }
            for i in open_issues
        ],
    }
