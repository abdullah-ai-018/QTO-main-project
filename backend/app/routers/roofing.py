"""Roofing Trade API Router (Phase 1: PDF Ingestion, Classification, OCR, Context & Workspace)."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.context_db import ContextSessionLocal, init_context_database
from app.core.db import get_db
from app.core.deps import get_project, get_roof_document, get_roof_page
from app.models import User, uid
from app.roofing_models import (
    RoofAssembly,
    RoofAuditEvent,
    RoofCalculationResult,
    RoofCondition,
    RoofDocument,
    RoofDocumentPage,
    RoofDocumentReference,
    RoofExtractedEntity,
    RoofLevel,
    RoofMarkup,
    RoofMaterialLayer,
    RoofPageClassification,
    RoofProcessingJob,
    RoofProduct,
    RoofReviewIssue,
    RoofRuleProfile,
    RoofTakeoffItem,
)
from app.roofing_schemas import (
    RoofAiStatusOut,
    RoofAssemblyIn,
    RoofAssemblyOut,
    RoofAssemblyPatch,
    RoofAuditEventOut,
    RoofBoqOut,
    RoofCalculationResultOut,
    RoofClassificationPatch,
    RoofConditionIn,
    RoofConditionOut,
    RoofConditionPatch,
    RoofDetectionOut,
    RoofDocumentOut,
    RoofDocumentPageOut,
    RoofDocumentPagePatch,
    RoofDocumentReferenceOut,
    RoofExtractedEntityOut,
    RoofItemRejectIn,
    RoofLevelIn,
    RoofLevelOut,
    RoofLevelPatch,
    RoofMarkingInterpretIn,
    RoofMarkingInterpretOut,
    RoofMarkupIn,
    RoofMarkupOut,
    RoofMaterialLayerOut,
    RoofPageClassificationOut,
    RoofPageDetailOut,
    RoofPageIntelligenceOut,
    RoofProcessingGateOut,
    RoofProcessingJobOut,
    RoofProcessingStepOut,
    RoofProductIn,
    RoofProductOut,
    RoofProductPatch,
    RoofProjectIntelligenceOut,
    RoofRecalculateOut,
    RoofReviewIssueIn,
    RoofReviewIssueOut,
    RoofReviewIssueResolveIn,
    RoofRuleConfirmIn,
    RoofRuleProfileOut,
    RoofRuleProfileUpdateIn,
    RoofSheetSummaryOut,
    RoofTakeoffItemIn,
    RoofTakeoffItemOut,
    RoofTakeoffItemPatch,
)
from app.services.context import store as context_store
from app.services.documents.pdf_processing import check_pdf
from app.services.roofing.ai_detector import _lines_for_visual_detect, interpret_roof_marking, jev_configured
from app.services.roofing.extraction import normalize_sheet_key
from app.services.roofing.ingestion import (
    _read_page_lines,
    archive_roof_document,
    cleanup_roof_context,
    earlier_roof_copy,
    load_lines_cache,
    project_roof_processing_state,
    resolve_roof_references,
    restore_roof_document,
    roof_processing_state,
)
from app.services.roofing.engine import calculate_item_snapshots, recalculate_project_takeoff
from app.services.roofing.boq import build_roofing_boq, export_roof_boq_csv, export_roof_xlsx_boq
from app.services.roofing.quantities import (
    compute_roof_quantities,
    deduplicate_shared_edges,
    ensure_default_roof_conditions,
    export_roof_csv,
    recalculate_roof_page_items,
    roof_summary_by_sheet,
)
from app.services.roofing.rules import (
    CONFIRM_RULE_KEYS,
    classify_ai_error,
    configured_ai_diagnostics,
    count_pending_confirmations,
    create_new_rule_version,
    ensure_company_rule_profile,
    get_effective_project_rule_profile,
    record_audit_event,
    upsert_ai_provider_issue,
)
from app.services.takeoff.geometry import validate_holes, validate_points
from app.worker import (
    roofing_extract_context_task,
    roofing_index_documents_task,
    roofing_process_document_task,
)

router = APIRouter(prefix="/roofing", tags=["roofing"])
log = logging.getLogger(__name__)
CHUNK = 1024 * 1024
NAME_CHARS = 200
IMAGE_HEADERS = {"Cache-Control": "private, max-age=86400"}

_CATEGORY_FILTER_GROUPS = {
    "roof_plans": ("Roof Plan", "Roof Framing Plan", "Roof Drainage Plan"),
    "sections": ("Building Section", "Building Elevation"),
    "details": ("Roof Detail",),
    "schedules": ("Roof Assembly Schedule",),
    "specifications": ("Roofing Specification",),
    "demolition_plans": ("Roof Demolition Plan",),
}


def _roof_pdf_name(raw: str | None) -> str:
    name = re.split(r"[\\/]", raw or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip().strip(".").strip()
    if not name:
        return "roofing-plans.pdf"
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, "pdf"
    if ext.lower() != "pdf":
        return name[:NAME_CHARS]
    suffix = f".{ext}"
    if len(stem) + len(suffix) > NAME_CHARS:
        stem = stem[: NAME_CHARS - len(suffix)]
    return f"{stem}{suffix}"


def _serialize_document(db: Session, doc: RoofDocument, *, restored: str | None = None) -> RoofDocumentOut:
    state = roof_processing_state(db, doc)
    ocr_pending = (
        db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.document_id == doc.id,
            RoofDocumentPage.archived_at.is_(None),
            RoofDocumentPage.ocr_status == "pending",
        )
        .count()
    )
    out = RoofDocumentOut.model_validate(doc)
    out.restored = restored
    out.ocr_pending = ocr_pending
    out.processing_done = state["processing_done"]
    out.processing_steps = [RoofProcessingStepOut(**s) for s in state["steps"]]
    return out


def _serialize_page(
    db: Session,
    page: RoofDocumentPage,
    cls_row: RoofPageClassification | None = None,
    entity_counts: dict[str, int] | None = None,
    ref_count: int | None = None,
) -> RoofDocumentPageOut:
    if cls_row is None:
        cls_row = db.query(RoofPageClassification).filter(RoofPageClassification.page_id == page.id).first()
    if entity_counts is None:
        entity_counts = {}
        for (cat,) in (
            db.query(RoofExtractedEntity.category)
            .filter(RoofExtractedEntity.page_id == page.id)
            .all()
        ):
            entity_counts[cat] = entity_counts.get(cat, 0) + 1
    if ref_count is None:
        ref_count = (
            db.query(RoofDocumentReference)
            .filter(RoofDocumentReference.source_page_id == page.id)
            .count()
        )
    out = RoofDocumentPageOut.model_validate(page)
    out.classification = RoofPageClassificationOut.model_validate(cls_row) if cls_row else None
    out.entity_counts = entity_counts
    out.reference_count = ref_count
    return out


# ---------------------------------------------------------------------------
# Document Upload, Revision Replacement, Retry & Archive
# ---------------------------------------------------------------------------

@router.post("/projects/{project_id}/documents", response_model=RoofDocumentOut, status_code=201)
def upload_roof_document(
    project_id: str,
    file: UploadFile,
    replaces: str | None = None,
    revision_label: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    """Upload a Roofing PDF (plans, framing, demo, sections, details, schedules, specs, revisions)."""
    get_project(db, project_id, user, expected_trade="roofing")
    if replaces is not None:
        old = db.get(RoofDocument, replaces)
        if old is None or old.project_id != project_id or old.archived_at is not None:
            raise HTTPException(404, "The Roofing PDF to replace was not found in this project.")

    name = _roof_pdf_name(file.filename)
    if not name.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files are supported.")

    doc_id = uid()
    folder = os.path.join(settings.storage_dir, "projects", project_id, "roofing", "uploads")
    os.makedirs(folder, exist_ok=True)
    path = Path(folder, f"{doc_id}.pdf")
    limit = settings.max_upload_mb * CHUNK
    size = 0
    digest = hashlib.sha256()

    try:
        with path.open("wb") as out:
            while chunk := file.file.read(CHUNK):
                if not size and b"%PDF" not in chunk[:1024]:
                    raise HTTPException(400, "This file is not a valid PDF.")
                size += len(chunk)
                digest.update(chunk)
                if size > limit:
                    raise HTTPException(413, f"File is larger than {settings.max_upload_mb} MB.")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "File is empty.")
        pages, problem = check_pdf(str(path))
        if problem:
            raise HTTPException(400, problem)
        checksum = digest.hexdigest()

        seen = earlier_roof_copy(db, project_id, checksum)
        if seen is not None:
            path.unlink(missing_ok=True)
            was_archived = seen.archived_at is not None
            restore_roof_document(db, seen)
            if replaces and replaces != seen.id:
                old = db.get(RoofDocument, replaces)
                if old and old.project_id == project_id and old.archived_at is None:
                    archive_roof_document(db, old)
            seen.is_duplicate = not was_archived
            if revision_label:
                seen.revision_label = revision_label.strip()[:64]
            db.commit()
            db.refresh(seen)
            return _serialize_document(db, seen, restored="restored" if was_archived else "already_here")

        doc = RoofDocument(
            id=doc_id,
            project_id=project_id,
            filename=name,
            path=str(path),
            size_bytes=size,
            sha256=checksum,
            page_count=pages,
            replaces_id=replaces,
            revision_label=revision_label.strip()[:64] if revision_label else None,
            status="uploaded",
            created_by=user.id,
        )
        db.add(doc)
        db.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise

    try:
        task = roofing_process_document_task.delay(doc_id)
        db.add(
            RoofProcessingJob(
                project_id=project_id,
                document_id=doc_id,
                job_type="render",
                task_name="roofing.process_document",
                celery_task_id=getattr(task, "id", None),
                status="queued",
            )
        )
        db.commit()
    except (BrokerError, OSError) as exc:
        log.warning("Could not enqueue roofing document %s (%s)", doc_id, type(exc).__name__)
        msg = "The PDF rendering worker could not be reached. Click Retry to process this document."
        doc_row = db.get(RoofDocument, doc_id)
        if doc_row:
            doc_row.status = "failed"
            doc_row.error = msg
            db.commit()
            db.refresh(doc_row)
            return _serialize_document(db, doc_row)
        raise HTTPException(503, msg) from exc

    db.refresh(doc)
    return _serialize_document(db, doc)


@router.get("/projects/{project_id}/documents", response_model=list[RoofDocumentOut])
def list_roof_documents(
    project_id: str,
    include_archived: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    query = db.query(RoofDocument).filter(RoofDocument.project_id == project_id)
    if not include_archived:
        query = query.filter(RoofDocument.archived_at.is_(None))
    docs = query.order_by(RoofDocument.created_at.desc()).all()
    return [_serialize_document(db, doc) for doc in docs]


@router.get("/projects/{project_id}/processing", response_model=RoofProcessingGateOut)
def roof_project_processing(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    return project_roof_processing_state(db, project_id)


@router.post("/documents/{document_id}/retry", response_model=RoofDocumentOut, status_code=202)
def retry_roof_document(
    document_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    doc = get_roof_document(db, document_id, user)
    if doc.archived_at is not None:
        raise HTTPException(409, "Archived documents cannot be retried until restored.")
    if not doc.path or not os.path.exists(doc.path):
        raise HTTPException(404, "Original PDF file is no longer on disk.")

    page_count = db.query(RoofDocumentPage).filter(RoofDocumentPage.document_id == doc.id).count()
    doc.error = None
    try:
        if page_count == 0 or doc.status in ("uploaded", "failed", "rendering"):
            doc.status = "uploaded"
            db.commit()
            roofing_process_document_task.delay(doc.id)
        else:
            doc.status = "processing"
            db.commit()
            roofing_extract_context_task.delay(doc.id)
    except (BrokerError, OSError) as exc:
        raise HTTPException(503, "Roofing processing queue is unavailable.") from exc

    db.refresh(doc)
    return _serialize_document(db, doc)


@router.delete("/documents/{document_id}", status_code=204)
def delete_roof_document(
    document_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    doc = get_roof_document(db, document_id, user)
    archive_roof_document(db, doc)
    db.commit()
    cleanup_roof_context(doc.project_id, doc.id)
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Pages, Filters, Thumbnails, Classification Overrides & OCR Retry
# ---------------------------------------------------------------------------

@router.get("/projects/{project_id}/pages", response_model=list[RoofDocumentPageOut])
def list_roof_pages(
    project_id: str,
    document_id: str | None = None,
    category: str | None = None,
    filter_group: str | None = None,
    review_status: str | None = None,
    roof_system: str | None = None,
    include_superseded: bool = True,
    unclassified_only: bool = False,
    q: Annotated[str | None, Query(max_length=120)] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    page_query = db.query(RoofDocumentPage).filter(
        RoofDocumentPage.project_id == project_id,
        RoofDocumentPage.archived_at.is_(None),
    )
    if document_id:
        page_query = page_query.filter(RoofDocumentPage.document_id == document_id)
    if not include_superseded:
        page_query = page_query.filter(RoofDocumentPage.is_superseded.is_(False))
    if roof_system:
        page_query = page_query.filter(RoofDocumentPage.roof_system == roof_system)

    pages = page_query.order_by(RoofDocumentPage.created_at, RoofDocumentPage.page_number).all()
    if not pages:
        return []

    page_ids = [p.id for p in pages]
    cls_by_page = {
        c.page_id: c
        for c in db.query(RoofPageClassification).filter(RoofPageClassification.page_id.in_(page_ids)).all()
    }
    entity_counts_by_page: dict[str, dict[str, int]] = {}
    for pid, cat in (
        db.query(RoofExtractedEntity.page_id, RoofExtractedEntity.category)
        .filter(RoofExtractedEntity.page_id.in_(page_ids))
        .all()
    ):
        bucket = entity_counts_by_page.setdefault(pid, {})
        bucket[cat] = bucket.get(cat, 0) + 1

    ref_counts_by_page: dict[str, int] = {}
    for pid, in (
        db.query(RoofDocumentReference.source_page_id)
        .filter(RoofDocumentReference.source_page_id.in_(page_ids))
        .all()
    ):
        ref_counts_by_page[pid] = ref_counts_by_page.get(pid, 0) + 1

    allowed_categories = _CATEGORY_FILTER_GROUPS.get(filter_group or "")
    search_needle = (q or "").strip().lower()
    results: list[RoofDocumentPageOut] = []
    for p in pages:
        cls_row = cls_by_page.get(p.id)
        detected = cls_row.detected_page_type if cls_row else "Other / Unknown"
        rev_status = cls_row.review_status if cls_row else "unverified"
        if category and detected != category:
            continue
        if allowed_categories and detected not in allowed_categories:
            continue
        if review_status and rev_status != review_status:
            continue
        if unclassified_only and detected != "Other / Unknown" and rev_status in ("verified", "corrected"):
            continue
        if unclassified_only and detected != "Other / Unknown" and (cls_row and cls_row.classification_confidence >= 0.75):
            continue
        if search_needle:
            haystack = f"{p.drawing_number} {p.extracted_title} {detected} {p.revision_identifier}".lower()
            if search_needle not in haystack:
                continue
        results.append(
            _serialize_page(
                db,
                p,
                cls_row=cls_row,
                entity_counts=entity_counts_by_page.get(p.id, {}),
                ref_count=ref_counts_by_page.get(p.id, 0),
            )
        )
    return results


@router.get("/pages/{page_id}", response_model=RoofPageDetailOut)
def get_roof_page_detail(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    page = get_roof_page(db, page_id, user)
    entities = (
        db.query(RoofExtractedEntity)
        .filter(RoofExtractedEntity.page_id == page.id)
        .order_by(RoofExtractedEntity.category, RoofExtractedEntity.confidence.desc())
        .all()
    )
    outbound = (
        db.query(RoofDocumentReference)
        .filter(RoofDocumentReference.source_page_id == page.id)
        .order_by(RoofDocumentReference.reference_type, RoofDocumentReference.reference_label)
        .all()
    )
    inbound = (
        db.query(RoofDocumentReference)
        .filter(RoofDocumentReference.target_page_id == page.id)
        .order_by(RoofDocumentReference.source_page_number)
        .all()
    )
    lines = load_lines_cache(page.image_path)
    preview = "\n".join(str(line.get("text") or "").strip() for line in lines[:120] if line.get("text"))
    return RoofPageDetailOut(
        page=_serialize_page(db, page),
        entities=[RoofExtractedEntityOut.model_validate(e) for e in entities],
        outbound_references=[RoofDocumentReferenceOut.model_validate(r) for r in outbound],
        inbound_references=[RoofDocumentReferenceOut.model_validate(r) for r in inbound],
        text_preview=preview[:8000],
    )


@router.get("/pages/{page_id}/image")
def get_roof_page_image(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    page = get_roof_page(db, page_id, user)
    if not page.image_path or not os.path.exists(page.image_path):
        raise HTTPException(404, "Page image is not rendered yet.")
    return FileResponse(page.image_path, media_type="image/png", headers=IMAGE_HEADERS)


@router.get("/pages/{page_id}/thumbnail")
def get_roof_page_thumbnail(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    page = get_roof_page(db, page_id, user)
    path = page.thumb_path or page.image_path
    if not path or not os.path.exists(path):
        raise HTTPException(404, "Page thumbnail is not rendered yet.")
    return FileResponse(path, media_type="image/png", headers=IMAGE_HEADERS)


@router.patch("/pages/{page_id}/classification", response_model=RoofPageClassificationOut)
def update_roof_page_classification(
    page_id: str,
    body: RoofClassificationPatch,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    """Manually verify or correct a Roofing page classification and record an audit trail entry."""
    page = get_roof_page(db, page_id, user)
    cls_row = db.query(RoofPageClassification).filter(RoofPageClassification.page_id == page.id).first()
    now = datetime.now(timezone.utc)

    if cls_row is None:
        cls_row = RoofPageClassification(
            project_id=page.project_id,
            document_id=page.document_id,
            page_id=page.id,
            page_number=page.page_number,
            detected_page_type="Other / Unknown",
            extracted_title=page.extracted_title,
            drawing_number=page.drawing_number,
            revision_identifier=page.revision_identifier,
            classification_confidence=0.0,
            detection_source="manual_override",
            review_status="unverified",
            correction_history=[],
        )
        db.add(cls_row)
        db.flush()

    prev_type = cls_row.detected_page_type
    prev_drawing = cls_row.drawing_number
    prev_title = cls_row.extracted_title
    history = list(cls_row.correction_history or [])
    history.append({
        "at": now.isoformat(),
        "by": user.email,
        "from_page_type": prev_type,
        "to_page_type": body.detected_page_type,
        "from_drawing_number": prev_drawing,
        "to_drawing_number": body.drawing_number if body.drawing_number is not None else prev_drawing,
        "from_title": prev_title,
        "to_title": body.extracted_title if body.extracted_title is not None else prev_title,
        "review_status": body.review_status,
        "note": body.note,
    })

    cls_row.detected_page_type = body.detected_page_type
    cls_row.review_status = body.review_status
    cls_row.detection_source = "manual_override" if prev_type != body.detected_page_type or body.review_status == "corrected" else cls_row.detection_source
    cls_row.classification_confidence = 1.0
    cls_row.corrected_by = user.email
    cls_row.corrected_at = now
    cls_row.correction_history = history

    if body.drawing_number is not None:
        cleaned_num = body.drawing_number.strip()[:64]
        cls_row.drawing_number = cleaned_num
        page.drawing_number = cleaned_num
        resolve_roof_references(db, page.project_id)
    if body.extracted_title is not None:
        cleaned_title = body.extracted_title.strip()[:255]
        cls_row.extracted_title = cleaned_title
        page.extracted_title = cleaned_title
    if body.revision_identifier is not None:
        cleaned_rev = body.revision_identifier.strip()[:64]
        cls_row.revision_identifier = cleaned_rev
        page.revision_identifier = cleaned_rev

    db.commit()
    db.refresh(cls_row)

    # Best-effort Context DB re-index in background so search & metadata reflect human corrections
    if settings.context_database_url:
        try:
            roofing_index_documents_task.delay(page.document_id)
        except (BrokerError, OSError):
            pass

    return RoofPageClassificationOut.model_validate(cls_row)


@router.post("/pages/{page_id}/ocr/retry", status_code=202)
def retry_roof_page_ocr(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    page = get_roof_page(db, page_id, user)
    page.ocr_status = "pending"
    page.ocr_error = None
    db.commit()
    try:
        roofing_extract_context_task.delay(page.document_id, page_id=page.id, run_ocr=True, chain=False)
    except (BrokerError, OSError) as exc:
        raise HTTPException(503, "Roofing OCR queue is unavailable.") from exc
    return {"status": "queued", "page_id": page.id}


# ---------------------------------------------------------------------------
# Extracted Entities, Cross-Sheet References, Context Search & Jobs
# ---------------------------------------------------------------------------

@router.get("/projects/{project_id}/entities", response_model=list[RoofExtractedEntityOut])
def list_roof_entities(
    project_id: str,
    category: str | None = None,
    entity_type: str | None = None,
    document_id: str | None = None,
    page_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    active_doc_ids = [
        d.id
        for d in db.query(RoofDocument.id).filter(
            RoofDocument.project_id == project_id,
            RoofDocument.archived_at.is_(None),
        ).all()
    ]
    if not active_doc_ids:
        return []
    query = db.query(RoofExtractedEntity).filter(
        RoofExtractedEntity.project_id == project_id,
        RoofExtractedEntity.document_id.in_(active_doc_ids),
    )
    if document_id:
        query = query.filter(RoofExtractedEntity.document_id == document_id)
    if page_id:
        query = query.filter(RoofExtractedEntity.page_id == page_id)
    if category:
        query = query.filter(RoofExtractedEntity.category == category)
    if entity_type:
        query = query.filter(RoofExtractedEntity.entity_type == entity_type)
    rows = query.order_by(RoofExtractedEntity.page_number, RoofExtractedEntity.confidence.desc()).limit(500).all()
    return [RoofExtractedEntityOut.model_validate(r) for r in rows]


@router.get("/projects/{project_id}/references", response_model=list[RoofDocumentReferenceOut])
def list_roof_references(
    project_id: str,
    reference_type: str | None = None,
    status: str | None = None,
    document_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    active_doc_ids = [
        d.id
        for d in db.query(RoofDocument.id).filter(
            RoofDocument.project_id == project_id,
            RoofDocument.archived_at.is_(None),
        ).all()
    ]
    if not active_doc_ids:
        return []
    query = db.query(RoofDocumentReference).filter(
        RoofDocumentReference.project_id == project_id,
        RoofDocumentReference.document_id.in_(active_doc_ids),
    )
    if document_id:
        query = query.filter(RoofDocumentReference.document_id == document_id)
    if reference_type:
        query = query.filter(RoofDocumentReference.reference_type == reference_type)
    if status:
        query = query.filter(RoofDocumentReference.status == status)
    rows = query.order_by(RoofDocumentReference.source_page_number, RoofDocumentReference.reference_label).limit(500).all()
    return [RoofDocumentReferenceOut.model_validate(r) for r in rows]


@router.get("/projects/{project_id}/context/search")
def search_roof_context(
    project_id: str,
    q: Annotated[str, Query(max_length=200)],
    category: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    query = q.strip()
    if not query:
        raise HTTPException(400, "Enter a search term.")
    doc_ids = [
        d.id
        for d in db.query(RoofDocument.id).filter(
            RoofDocument.project_id == project_id,
            RoofDocument.archived_at.is_(None),
        ).all()
    ]
    if not doc_ids:
        return {"hits": [], "next_offset": None}
    try:
        if not init_context_database():
            raise HTTPException(503, "Document context storage is unavailable.")
        with ContextSessionLocal() as context:
            cat_filter = f"roof_{category}" if category and not category.startswith("roof_") else (category or "trade:roofing")
            hits = context_store.search_document(
                context,
                doc_ids,
                query,
                category=cat_filter,
                limit=limit + 1,
                offset=offset,
            )
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Document context storage is unavailable.") from exc
    return {"hits": hits[:limit], "next_offset": offset + limit if len(hits) > limit else None}


@router.get("/projects/{project_id}/jobs", response_model=list[RoofProcessingJobOut])
def list_roof_jobs(
    project_id: str,
    document_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    query = db.query(RoofProcessingJob).filter(RoofProcessingJob.project_id == project_id)
    if document_id:
        query = query.filter(RoofProcessingJob.document_id == document_id)
    rows = query.order_by(RoofProcessingJob.created_at.desc()).limit(200).all()
    return [RoofProcessingJobOut.model_validate(r) for r in rows]


# ---------------------------------------------------------------------------
# Shared Takeoff Studio Handlers for Roofing (Scale, Pitch, Conditions, Items, Markups, Jev AI, Exports)
# ---------------------------------------------------------------------------

def _get_roof_condition(db: Session, cid: str, user: User) -> RoofCondition:
    cond = db.get(RoofCondition, cid)
    if not cond:
        raise HTTPException(404, "Roof condition not found.")
    get_project(db, cond.project_id, user, expected_trade="roofing")
    return cond


def _get_roof_item(db: Session, item_id: str, user: User) -> RoofTakeoffItem:
    item = db.get(RoofTakeoffItem, item_id)
    if not item:
        raise HTTPException(404, "Roof takeoff item not found.")
    get_project(db, item.project_id, user, expected_trade="roofing")
    return item


def _get_roof_markup(db: Session, markup_id: str, user: User) -> RoofMarkup:
    markup = db.get(RoofMarkup, markup_id)
    if not markup:
        raise HTTPException(404, "Markup not found.")
    get_roof_page(db, markup.page_id, user)
    return markup


@router.patch("/pages/{page_id}", response_model=RoofDocumentPageOut)
def update_roof_page(
    page_id: str,
    body: RoofDocumentPagePatch,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    page = get_roof_page(db, page_id, user)
    data = body.model_dump(exclude_unset=True)
    if data.get("scale_verified") is True and not data.get("pixels_per_foot", page.pixels_per_foot):
        raise HTTPException(400, "Set a page scale before verifying it.")
    for k, v in data.items():
        setattr(page, k, v)
    if "pixels_per_foot" in data and "scale_verified" not in data:
        page.scale_verified = True
    if "pixels_per_foot" in data or "default_pitch" in data or "roof_system" in data:
        db.flush()
        recalculate_project_takeoff(db, page.project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    db.refresh(page)
    return _serialize_page(db, page)


@router.get("/projects/{project_id}/conditions", response_model=list[RoofConditionOut])
def list_roof_conditions(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    conds = ensure_default_roof_conditions(db, project_id)
    return [RoofConditionOut.model_validate(c) for c in conds]


@router.post("/projects/{project_id}/conditions", response_model=RoofConditionOut, status_code=201)
def create_roof_condition(
    project_id: str,
    body: RoofConditionIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    get_project(db, project_id, user, expected_trade="roofing")
    if body.level_id:
        lvl = db.get(RoofLevel, body.level_id)
        if not lvl or lvl.project_id != project_id:
            raise HTTPException(400, "Roof level belongs to another project or does not exist.")
    if body.assembly_id:
        asm = db.get(RoofAssembly, body.assembly_id)
        if not asm or asm.project_id != project_id:
            raise HTTPException(400, "Roof assembly belongs to another project or does not exist.")
    order = db.query(RoofCondition).filter(RoofCondition.project_id == project_id).count()
    cond = RoofCondition(project_id=project_id, sort_order=order, **body.model_dump())
    db.add(cond)
    db.commit()
    db.refresh(cond)
    return RoofConditionOut.model_validate(cond)


@router.patch("/conditions/{condition_id}", response_model=RoofConditionOut)
def update_roof_condition(
    condition_id: str,
    body: RoofConditionPatch,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    cond = _get_roof_condition(db, condition_id, user)
    data = body.model_dump(exclude_unset=True)
    if data.get("level_id"):
        lvl = db.get(RoofLevel, data["level_id"])
        if not lvl or lvl.project_id != cond.project_id:
            raise HTTPException(400, "Roof level belongs to another project or does not exist.")
    if data.get("assembly_id"):
        asm = db.get(RoofAssembly, data["assembly_id"])
        if not asm or asm.project_id != cond.project_id:
            raise HTTPException(400, "Roof assembly belongs to another project or does not exist.")
    for k, v in data.items():
        setattr(cond, k, v)
    if any(k in data for k in ("pitch", "level_id", "assembly_id", "roof_system", "scope", "edge_role", "parapet_height_ft", "waste_pct")):
        db.flush()
        recalculate_project_takeoff(db, cond.project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    db.refresh(cond)
    return RoofConditionOut.model_validate(cond)


@router.delete("/conditions/{condition_id}", status_code=204)
def delete_roof_condition(
    condition_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    cond = _get_roof_condition(db, condition_id, user)
    db.delete(cond)
    db.commit()
    return Response(status_code=204)


@router.get("/pages/{page_id}/items", response_model=list[RoofTakeoffItemOut])
def list_roof_items(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_roof_page(db, page_id, user)
    rows = (
        db.query(RoofTakeoffItem)
        .filter(RoofTakeoffItem.page_id == page_id, RoofTakeoffItem.deleted_at.is_(None))
        .order_by(RoofTakeoffItem.created_at)
        .all()
    )
    return [RoofTakeoffItemOut.model_validate(r) for r in rows]


def _record_item_calculation_snapshot(
    db: Session,
    *,
    page: RoofDocumentPage,
    item: RoofTakeoffItem,
    cond: RoofCondition | None,
    rule_profile: RoofRuleProfile,
) -> list[RoofCalculationResult]:
    """Persist deterministic traceable Phase 3 calculation snapshots for one item (preserving stale history)."""
    lvl = db.get(RoofLevel, item.level_id) if item.level_id else (db.get(RoofLevel, cond.level_id) if cond and cond.level_id else None)
    asm_id = item.assembly_id or (cond.assembly_id if cond else None)
    asm = db.get(RoofAssembly, asm_id) if asm_id else None
    layers = (
        db.query(RoofMaterialLayer)
        .filter(RoofMaterialLayer.assembly_id == asm.id)
        .order_by(RoofMaterialLayer.layer_order, RoofMaterialLayer.created_at)
        .all()
        if asm
        else []
    )
    prod_ids = [l.product_id for l in layers if l.product_id]
    products_by_id = (
        {p.id: p for p in db.query(RoofProduct).filter(RoofProduct.id.in_(prod_ids)).all()}
        if prod_ids
        else {}
    )
    dedup_map: dict[str, dict[str, float]] = {}
    if item.kind == "linear" and page.pixels_per_foot:
        page_items = (
            db.query(RoofTakeoffItem)
            .filter(
                RoofTakeoffItem.page_id == page.id,
                RoofTakeoffItem.deleted_at.is_(None),
                RoofTakeoffItem.approval_status != "rejected",
            )
            .order_by(RoofTakeoffItem.created_at)
            .all()
        )
        cond_roles = {c.id: c.edge_role for c in db.query(RoofCondition).filter(RoofCondition.project_id == page.project_id).all()}
        dedup_map = deduplicate_shared_edges(page_items, page.pixels_per_foot, cond_edge_roles=cond_roles)

    snaps, _ = calculate_item_snapshots(
        db,
        page=page,
        item=item,
        cond=cond,
        level=lvl,
        assembly=asm,
        layers=layers,
        products_by_id=products_by_id,
        rule_profile=rule_profile,
        dedup_info=dedup_map.get(item.id),
    )
    return snaps


@router.post("/pages/{page_id}/items", response_model=RoofTakeoffItemOut, status_code=201)
def create_roof_item(
    page_id: str,
    body: RoofTakeoffItemIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    page = get_roof_page(db, page_id, user)
    cond = _get_roof_condition(db, body.condition_id, user)
    if cond.project_id != page.project_id:
        raise HTTPException(400, "Condition belongs to another project.")
    eff_level = body.level_id if body.level_id is not None else cond.level_id
    eff_assembly = body.assembly_id if body.assembly_id is not None else cond.assembly_id
    if eff_level:
        lvl = db.get(RoofLevel, eff_level)
        if not lvl or lvl.project_id != page.project_id:
            raise HTTPException(400, "Roof level belongs to another project or does not exist.")
    if eff_assembly:
        asm = db.get(RoofAssembly, eff_assembly)
        if not asm or asm.project_id != page.project_id:
            raise HTTPException(400, "Roof assembly belongs to another project or does not exist.")

    err = validate_points(cond.kind, body.points)
    if err:
        raise HTTPException(400, err)
    if body.holes:
        if cond.kind != "area":
            raise HTTPException(400, "Only area items can have cutouts.")
        hole_err = validate_holes(body.points, body.holes)
        if hole_err:
            raise HTTPException(400, hole_err)

    rule_profile = get_effective_project_rule_profile(
        db, org_id=user.org_id, project_id=page.project_id, actor_email=user.email
    )
    eff_pitch = body.pitch if body.pitch is not None else (cond.pitch or page.default_pitch)
    plan_q, factor, surf_q = compute_roof_quantities(
        cond.kind,
        body.points,
        page.pixels_per_foot,
        holes=body.holes,
        pitch=eff_pitch,
    )
    now = datetime.now(timezone.utc).isoformat()
    item = RoofTakeoffItem(
        project_id=page.project_id,
        page_id=page.id,
        condition_id=cond.id,
        level_id=eff_level,
        assembly_id=eff_assembly,
        kind=cond.kind,
        scope=body.scope or cond.scope or "new",
        edge_role=body.edge_role if body.edge_role is not None else cond.edge_role,
        points=body.points,
        holes=body.holes,
        quantity=plan_q,
        pitch=eff_pitch,
        parapet_height_ft=body.parapet_height_ft if body.parapet_height_ft is not None else cond.parapet_height_ft,
        slope_factor=factor,
        surface_quantity=surf_q,
        rule_version=rule_profile.version,
        approval_status="draft",
        created_by=user.id,
        evidence={
            "source": "manual",
            "trade": "roofing",
            "rule_version": rule_profile.version,
            "history": [{"at": now, "by": user.email, "action": "drawn in Takeoff Studio"}],
        },
    )
    db.add(item)
    db.flush()
    _record_item_calculation_snapshot(db, page=page, item=item, cond=cond, rule_profile=rule_profile)
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=page.project_id,
        entity_type="takeoff_item",
        entity_id=item.id,
        action="created",
        actor_email=user.email,
        after_state={"surface_quantity": item.surface_quantity, "pitch": item.pitch, "rule_version": item.rule_version},
    )
    db.commit()
    db.refresh(item)
    return RoofTakeoffItemOut.model_validate(item)


@router.patch("/items/{item_id}", response_model=RoofTakeoffItemOut)
def update_roof_item(
    item_id: str,
    body: RoofTakeoffItemPatch,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    item = _get_roof_item(db, item_id, user)
    if item.deleted_at:
        raise HTTPException(400, "Deleted item cannot be edited until restored.")
    if item.approval_status == "approved":
        raise HTTPException(409, "Approved takeoff item is locked. Unlock it explicitly before modifying.")
    page = db.get(RoofDocumentPage, item.page_id)
    if not page:
        raise HTTPException(404, "Roof document page not found.")
    cond = db.get(RoofCondition, item.condition_id)
    if body.condition_id is not None and body.condition_id != item.condition_id:
        next_cond = _get_roof_condition(db, body.condition_id, user)
        if next_cond.project_id != item.project_id or next_cond.kind != item.kind:
            raise HTTPException(400, "Pick a Roofing condition of the same geometry kind.")
        item.condition_id = next_cond.id
        cond = next_cond
    if body.level_id is not None:
        if body.level_id:
            lvl = db.get(RoofLevel, body.level_id)
            if not lvl or lvl.project_id != item.project_id:
                raise HTTPException(400, "Roof level belongs to another project or does not exist.")
        item.level_id = body.level_id or None
    if body.assembly_id is not None:
        if body.assembly_id:
            asm = db.get(RoofAssembly, body.assembly_id)
            if not asm or asm.project_id != item.project_id:
                raise HTTPException(400, "Roof assembly belongs to another project or does not exist.")
        item.assembly_id = body.assembly_id or None
    if body.scope is not None:
        item.scope = body.scope
    if body.edge_role is not None:
        item.edge_role = body.edge_role
    if body.parapet_height_ft is not None:
        item.parapet_height_ft = body.parapet_height_ft

    points = body.points if body.points is not None else item.points
    holes = body.holes if body.holes is not None else (item.holes or [])
    if body.points is not None:
        err = validate_points(item.kind, points)
        if err:
            raise HTTPException(400, err)
    if body.holes is not None:
        if holes and item.kind != "area":
            raise HTTPException(400, "Only area items can have cutouts.")
        hole_err = validate_holes(points, holes) if holes else None
        if hole_err:
            raise HTTPException(400, hole_err)

    rule_profile = get_effective_project_rule_profile(
        db, org_id=user.org_id, project_id=item.project_id, actor_email=user.email
    )
    before = {"surface_quantity": item.surface_quantity, "pitch": item.pitch, "rule_version": item.rule_version}
    item.points = points
    item.holes = holes
    if body.pitch is not None:
        item.pitch = body.pitch.strip() or None
    _record_item_calculation_snapshot(db, page=page, item=item, cond=cond, rule_profile=rule_profile)
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=item.project_id,
        entity_type="takeoff_item",
        entity_id=item.id,
        action="updated",
        actor_email=user.email,
        before_state=before,
        after_state={"surface_quantity": item.surface_quantity, "pitch": item.pitch, "rule_version": item.rule_version},
    )
    db.commit()
    db.refresh(item)
    return RoofTakeoffItemOut.model_validate(item)


@router.delete("/items/{item_id}", status_code=204)
def delete_roof_item(
    item_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    item = _get_roof_item(db, item_id, user)
    item.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return Response(status_code=204)


@router.post("/items/{item_id}/restore", response_model=RoofTakeoffItemOut)
def restore_roof_item(
    item_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    item = _get_roof_item(db, item_id, user)
    item.deleted_at = None
    db.commit()
    db.refresh(item)
    return RoofTakeoffItemOut.model_validate(item)


@router.post("/items/{item_id}/duplicate", response_model=RoofTakeoffItemOut, status_code=201)
def duplicate_roof_item(
    item_id: str,
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    src = _get_roof_item(db, item_id, user)
    dx = float(body.get("dx") or 24.0)
    dy = float(body.get("dy") or 24.0)
    pts = [[p[0] + dx, p[1] + dy] for p in src.points]
    holes = [[[p[0] + dx, p[1] + dy] for p in h] for h in (src.holes or [])]
    copy = RoofTakeoffItem(
        project_id=src.project_id,
        page_id=src.page_id,
        condition_id=src.condition_id,
        kind=src.kind,
        points=pts,
        holes=holes,
        quantity=src.quantity,
        pitch=src.pitch,
        slope_factor=src.slope_factor,
        surface_quantity=src.surface_quantity,
        created_by=user.id,
        evidence={"source": "duplicate", "copied_from": src.id},
    )
    db.add(copy)
    db.commit()
    db.refresh(copy)
    return RoofTakeoffItemOut.model_validate(copy)


@router.get("/pages/{page_id}/markups", response_model=list[RoofMarkupOut])
def list_roof_markups(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_roof_page(db, page_id, user)
    rows = (
        db.query(RoofMarkup)
        .filter(RoofMarkup.page_id == page_id, RoofMarkup.deleted_at.is_(None))
        .order_by(RoofMarkup.created_at)
        .all()
    )
    return [RoofMarkupOut.model_validate(r) for r in rows]


@router.post("/pages/{page_id}/markups", response_model=RoofMarkupOut, status_code=201)
def create_roof_markup(
    page_id: str,
    body: RoofMarkupIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    page = get_roof_page(db, page_id, user)
    markup = RoofMarkup(
        page_id=page.id,
        kind=body.kind,
        points=body.points,
        color=body.color,
        text=((body.text or "").strip() or None) if body.kind == "note" else None,
        created_by=user.id,
    )
    db.add(markup)
    db.commit()
    db.refresh(markup)
    return RoofMarkupOut.model_validate(markup)


@router.delete("/markups/{markup_id}", status_code=204)
def delete_roof_markup(
    markup_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    m = _get_roof_markup(db, markup_id, user)
    m.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return Response(status_code=204)


@router.post("/markups/{markup_id}/restore", response_model=RoofMarkupOut)
def restore_roof_markup(
    markup_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    m = _get_roof_markup(db, markup_id, user)
    m.deleted_at = None
    db.commit()
    db.refresh(m)
    return RoofMarkupOut.model_validate(m)


@router.post("/pages/{page_id}/detect", response_model=RoofDetectionOut)
def detect_roof_page_elements(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    """Run Roofing AI detection (Jev visual + deterministic roofing extraction) for a page."""
    page = get_roof_page(db, page_id, user)
    doc = db.get(RoofDocument, page.document_id)
    if not doc:
        raise HTTPException(404, "Roof document not found.")
    cls_row = db.query(RoofPageClassification).filter(RoofPageClassification.page_id == page.id).first()
    page_category = cls_row.detected_page_type if cls_row else "Other / Unknown"

    lines, source, _, _ = _read_page_lines(doc, page, run_ocr=False)
    from app.services.ai import llm
    from app.services.roofing.extraction import extract_roofing_entities_and_refs
    from app.services.roofing.intelligence import build_cross_sheet_context_digest, generate_document_review_issues

    cross_ctx, _ = build_cross_sheet_context_digest(db, page.project_id, page.id)
    ai_err_code: str | None = None
    ai_err_msg: str | None = None
    try:
        detected = _lines_for_visual_detect(
            page.image_path,
            lines,
            page_category,
            cross_sheet_context=cross_ctx,
            raise_on_error=True,
        )
    except llm.AIError as exc:
        st, ai_err_code = classify_ai_error(exc)
        ai_err_msg = str(exc)
        doc.ai_status = st
        doc.ai_error = f"[{ai_err_code}] {ai_err_msg}"[:1000]
        upsert_ai_provider_issue(
            db,
            project_id=page.project_id,
            document_id=doc.id,
            page_id=page.id,
            error_code=ai_err_code,
            detail=doc.ai_error,
        )
        detected, _ = extract_roofing_entities_and_refs(
            lines,
            source_type="pdf_text",
            page_category=page_category,
        )

    db.query(RoofExtractedEntity).filter(RoofExtractedEntity.page_id == page.id).delete(synchronize_session=False)
    saved: list[RoofExtractedEntity] = []
    for ent in detected:
        row = RoofExtractedEntity(
            project_id=page.project_id,
            document_id=page.document_id,
            page_id=page.id,
            page_number=page.page_number,
            category=ent["category"],
            entity_type=ent["entity_type"],
            label=ent["label"],
            normalized_value=ent["normalized_value"],
            raw_text=ent["raw_text"],
            bbox=ent.get("bbox"),
            source_type=ent.get("source_type") or source,
            confidence=float(ent.get("confidence") or 0.7),
            verified=bool(ent.get("verified", False)),
            details=ent.get("details") or {},
        )
        db.add(row)
        saved.append(row)
    db.flush()
    generate_document_review_issues(db, page.project_id)
    db.commit()
    for row in saved:
        db.refresh(row)

    used_jev = any(e.entity_type.startswith("jev_") for e in saved)
    if ai_err_code:
        return RoofDetectionOut(
            page_id=page.id,
            status="degraded",
            source=f"rules_fallback:{ai_err_code}",
            detections_count=len(saved),
            entities=[RoofExtractedEntityOut.model_validate(r) for r in saved],
        )
    return RoofDetectionOut(
        page_id=page.id,
        status="done",
        source="jev+rules" if used_jev else "deterministic_rules",
        detections_count=len(saved),
        entities=[RoofExtractedEntityOut.model_validate(r) for r in saved],
    )


@router.get("/projects/{project_id}/summary/by-sheet", response_model=list[RoofSheetSummaryOut])
def roofing_summary_by_sheet(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    return roof_summary_by_sheet(db, project_id)


@router.get("/projects/{project_id}/boq", response_model=RoofBoqOut)
def get_roofing_project_boq(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return full structured Phase 4 Roofing BOQ with category/level/plane/assembly/material/scope grouping."""
    get_project(db, project_id, user, expected_trade="roofing")
    return RoofBoqOut(**build_roofing_boq(db, project_id))


@router.get("/projects/{project_id}/export.csv")
def export_roofing_csv(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    boq = build_roofing_boq(db, project_id)
    data = export_roof_boq_csv(boq) if boq["lines"] else export_roof_csv(roof_summary_by_sheet(db, project_id))
    return StreamingResponse(
        iter([data]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="roofing-takeoff.csv"'},
    )


@router.get("/projects/{project_id}/export.xlsx")
def export_roofing_xlsx(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    boq = build_roofing_boq(db, project_id)
    data = export_roof_xlsx_boq(boq)
    return StreamingResponse(
        iter([data]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="roofing-takeoff.xlsx"'},
    )


# ---------------------------------------------------------------------------
# Phase 1 Foundation Endpoints: Rules ([CONFIRM]), Levels, Products, Assemblies,
# Calculation Snapshots / Approval, Review Issues, Audit Log & AI Provider Status
# ---------------------------------------------------------------------------

def _serialize_rule_profile(p: RoofRuleProfile) -> RoofRuleProfileOut:
    out = RoofRuleProfileOut.model_validate(p)
    out.pending_confirmation_count = count_pending_confirmations(p.rules)
    return out


def _serialize_assembly(db: Session, asm: RoofAssembly) -> RoofAssemblyOut:
    layers = (
        db.query(RoofMaterialLayer)
        .filter(RoofMaterialLayer.assembly_id == asm.id)
        .order_by(RoofMaterialLayer.layer_order, RoofMaterialLayer.created_at)
        .all()
    )
    out = RoofAssemblyOut.model_validate(asm)
    out.layers = [RoofMaterialLayerOut.model_validate(l) for l in layers]
    return out


@router.get("/rules", response_model=RoofRuleProfileOut)
def get_company_roof_rules(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    profile = ensure_company_rule_profile(db, user.org_id, actor_email=user.email)
    return _serialize_rule_profile(profile)


@router.put("/rules", response_model=RoofRuleProfileOut)
def update_company_roof_rules(
    body: RoofRuleProfileUpdateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    unknown = [k for k in body.updates if k not in CONFIRM_RULE_KEYS]
    if unknown:
        raise HTTPException(400, f"Unknown Roofing rule key(s): {', '.join(unknown)}")
    profile = create_new_rule_version(
        db,
        org_id=user.org_id,
        scope="company",
        project_id=None,
        updates={k: v.model_dump() for k, v in body.updates.items()},
        actor_email=user.email,
        name=body.name,
        reason=body.reason,
    )
    return _serialize_rule_profile(profile)


@router.post("/rules/{profile_id}/confirm", response_model=RoofRuleProfileOut)
def confirm_roof_rule(
    profile_id: str,
    body: RoofRuleConfirmIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    if body.key not in CONFIRM_RULE_KEYS:
        raise HTTPException(400, f"Unknown [CONFIRM] rule key: {body.key}")
    existing = db.get(RoofRuleProfile, profile_id)
    if not existing or existing.org_id != user.org_id:
        raise HTTPException(404, "Roof rule profile not found.")
    profile = create_new_rule_version(
        db,
        org_id=user.org_id,
        scope=existing.scope,
        project_id=existing.project_id,
        updates={body.key: {"value": body.value, "unit": body.unit, "confirm": True, "note": body.note}},
        actor_email=user.email,
        reason=body.note or f"Confirmed rule {body.key}",
    )
    return _serialize_rule_profile(profile)


@router.get("/projects/{project_id}/rules", response_model=RoofRuleProfileOut)
def get_project_roof_rules(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    profile = get_effective_project_rule_profile(db, org_id=user.org_id, project_id=project_id, actor_email=user.email)
    return _serialize_rule_profile(profile)


@router.put("/projects/{project_id}/rules", response_model=RoofRuleProfileOut)
def update_project_roof_rules(
    project_id: str,
    body: RoofRuleProfileUpdateIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    get_project(db, project_id, user, expected_trade="roofing")
    unknown = [k for k in body.updates if k not in CONFIRM_RULE_KEYS]
    if unknown:
        raise HTTPException(400, f"Unknown Roofing rule key(s): {', '.join(unknown)}")
    profile = create_new_rule_version(
        db,
        org_id=user.org_id,
        scope="project",
        project_id=project_id,
        updates={k: v.model_dump() for k, v in body.updates.items()},
        actor_email=user.email,
        name=body.name,
        reason=body.reason,
    )
    return _serialize_rule_profile(profile)


@router.get("/projects/{project_id}/levels", response_model=list[RoofLevelOut])
def list_roof_levels(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    rows = (
        db.query(RoofLevel)
        .filter(RoofLevel.project_id == project_id)
        .order_by(RoofLevel.sort_order, RoofLevel.created_at)
        .all()
    )
    return [RoofLevelOut.model_validate(r) for r in rows]


@router.post("/projects/{project_id}/levels", response_model=RoofLevelOut, status_code=201)
def create_roof_level(
    project_id: str,
    body: RoofLevelIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    get_project(db, project_id, user, expected_trade="roofing")
    if body.source_page_id:
        p = get_roof_page(db, body.source_page_id, user)
        if p.project_id != project_id:
            raise HTTPException(400, "Source page belongs to another project.")
    order = db.query(RoofLevel).filter(RoofLevel.project_id == project_id).count()
    lvl = RoofLevel(project_id=project_id, sort_order=order, **body.model_dump())
    db.add(lvl)
    db.flush()
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=project_id,
        entity_type="level",
        entity_id=lvl.id,
        action="created",
        actor_email=user.email,
        after_state={"name": lvl.name, "roof_system": lvl.roof_system, "parapet_height_ft": lvl.parapet_height_ft},
    )
    db.commit()
    db.refresh(lvl)
    return RoofLevelOut.model_validate(lvl)


@router.patch("/levels/{level_id}", response_model=RoofLevelOut)
def update_roof_level(
    level_id: str,
    body: RoofLevelPatch,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    lvl = db.get(RoofLevel, level_id)
    if not lvl:
        raise HTTPException(404, "Roof level not found.")
    get_project(db, lvl.project_id, user, expected_trade="roofing")
    data = body.model_dump(exclude_unset=True)
    if data.get("source_page_id"):
        p = get_roof_page(db, data["source_page_id"], user)
        if p.project_id != lvl.project_id:
            raise HTTPException(400, "Source page belongs to another project.")
    before = {"name": lvl.name, "roof_system": lvl.roof_system, "parapet_height_ft": lvl.parapet_height_ft}
    for k, v in data.items():
        setattr(lvl, k, v)
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=lvl.project_id,
        entity_type="level",
        entity_id=lvl.id,
        action="updated",
        actor_email=user.email,
        before_state=before,
        after_state={"name": lvl.name, "roof_system": lvl.roof_system, "parapet_height_ft": lvl.parapet_height_ft},
    )
    db.commit()
    db.refresh(lvl)
    return RoofLevelOut.model_validate(lvl)


@router.delete("/levels/{level_id}", status_code=204)
def delete_roof_level(
    level_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    lvl = db.get(RoofLevel, level_id)
    if not lvl:
        raise HTTPException(404, "Roof level not found.")
    get_project(db, lvl.project_id, user, expected_trade="roofing")
    db.delete(lvl)
    db.commit()
    return Response(status_code=204)


@router.get("/products", response_model=list[RoofProductOut])
def list_roof_products(
    project_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(RoofProduct).filter(RoofProduct.org_id == user.org_id)
    if project_id:
        get_project(db, project_id, user, expected_trade="roofing")
        q = q.filter((RoofProduct.project_id.is_(None)) | (RoofProduct.project_id == project_id))
    rows = q.order_by(RoofProduct.category, RoofProduct.name).all()
    return [RoofProductOut.model_validate(r) for r in rows]


@router.post("/products", response_model=RoofProductOut, status_code=201)
def create_roof_product(
    body: RoofProductIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    if body.project_id:
        get_project(db, body.project_id, user, expected_trade="roofing")
    if body.source_page_id:
        get_roof_page(db, body.source_page_id, user)
    prod = RoofProduct(org_id=user.org_id, **body.model_dump())
    db.add(prod)
    db.commit()
    db.refresh(prod)
    return RoofProductOut.model_validate(prod)


@router.patch("/products/{product_id}", response_model=RoofProductOut)
def update_roof_product(
    product_id: str,
    body: RoofProductPatch,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    prod = db.get(RoofProduct, product_id)
    if not prod or prod.org_id != user.org_id:
        raise HTTPException(404, "Roof product not found.")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(prod, k, v)
    db.commit()
    db.refresh(prod)
    return RoofProductOut.model_validate(prod)


@router.delete("/products/{product_id}", status_code=204)
def delete_roof_product(
    product_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    prod = db.get(RoofProduct, product_id)
    if not prod or prod.org_id != user.org_id:
        raise HTTPException(404, "Roof product not found.")
    db.delete(prod)
    db.commit()
    return Response(status_code=204)


@router.get("/projects/{project_id}/assemblies", response_model=list[RoofAssemblyOut])
def list_roof_assemblies(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    rows = db.query(RoofAssembly).filter(RoofAssembly.project_id == project_id).order_by(RoofAssembly.code).all()
    return [_serialize_assembly(db, r) for r in rows]


@router.post("/projects/{project_id}/assemblies", response_model=RoofAssemblyOut, status_code=201)
def create_roof_assembly(
    project_id: str,
    body: RoofAssemblyIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    get_project(db, project_id, user, expected_trade="roofing")
    if body.source_page_id:
        p = get_roof_page(db, body.source_page_id, user)
        if p.project_id != project_id:
            raise HTTPException(400, "Source page belongs to another project.")
    data = body.model_dump(exclude={"layers"})
    asm = RoofAssembly(project_id=project_id, **data)
    db.add(asm)
    db.flush()
    for idx, layer_in in enumerate(body.layers):
        if layer_in.product_id:
            prod = db.get(RoofProduct, layer_in.product_id)
            if not prod or prod.org_id != user.org_id:
                raise HTTPException(400, "Material layer references unknown RoofProduct.")
        layer_data = layer_in.model_dump()
        layer_data["layer_order"] = layer_in.layer_order or idx
        db.add(RoofMaterialLayer(assembly_id=asm.id, **layer_data))
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=project_id,
        entity_type="assembly",
        entity_id=asm.id,
        action="created",
        actor_email=user.email,
        after_state={"code": asm.code, "roof_system": asm.roof_system, "layers": len(body.layers)},
    )
    db.commit()
    db.refresh(asm)
    return _serialize_assembly(db, asm)


@router.patch("/assemblies/{assembly_id}", response_model=RoofAssemblyOut)
def update_roof_assembly(
    assembly_id: str,
    body: RoofAssemblyPatch,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    asm = db.get(RoofAssembly, assembly_id)
    if not asm:
        raise HTTPException(404, "Roof assembly not found.")
    get_project(db, asm.project_id, user, expected_trade="roofing")
    data = body.model_dump(exclude_unset=True, exclude={"layers"})
    for k, v in data.items():
        setattr(asm, k, v)
    if body.layers is not None:
        db.query(RoofMaterialLayer).filter(RoofMaterialLayer.assembly_id == asm.id).delete(synchronize_session=False)
        for idx, layer_in in enumerate(body.layers):
            if layer_in.product_id:
                prod = db.get(RoofProduct, layer_in.product_id)
                if not prod or prod.org_id != user.org_id:
                    raise HTTPException(400, "Material layer references unknown RoofProduct.")
            layer_data = layer_in.model_dump()
            layer_data["layer_order"] = layer_in.layer_order or idx
            db.add(RoofMaterialLayer(assembly_id=asm.id, **layer_data))
        db.flush()
        recalculate_project_takeoff(db, asm.project_id, org_id=user.org_id, actor_email=user.email)
    db.commit()
    db.refresh(asm)
    return _serialize_assembly(db, asm)


@router.delete("/assemblies/{assembly_id}", status_code=204)
def delete_roof_assembly(
    assembly_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    asm = db.get(RoofAssembly, assembly_id)
    if not asm:
        raise HTTPException(404, "Roof assembly not found.")
    get_project(db, asm.project_id, user, expected_trade="roofing")
    db.delete(asm)
    db.commit()
    return Response(status_code=204)


@router.get("/pages/{page_id}/calculations", response_model=list[RoofCalculationResultOut])
def list_page_calculations(
    page_id: str,
    include_history: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_roof_page(db, page_id, user)
    q = db.query(RoofCalculationResult).filter(RoofCalculationResult.page_id == page_id)
    if not include_history:
        q = q.filter(RoofCalculationResult.approval_status != "stale")
    rows = q.order_by(RoofCalculationResult.calculated_at.desc()).all()
    return [RoofCalculationResultOut.model_validate(r) for r in rows]


@router.get("/projects/{project_id}/calculations", response_model=list[RoofCalculationResultOut])
def list_project_calculations(
    project_id: str,
    include_history: bool = False,
    scope: str | None = None,
    level_id: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    q = db.query(RoofCalculationResult).filter(RoofCalculationResult.project_id == project_id)
    if not include_history:
        q = q.filter(RoofCalculationResult.approval_status != "stale")
    if level_id:
        q = q.filter(RoofCalculationResult.level_id == level_id)
    rows = q.order_by(RoofCalculationResult.calculated_at.desc()).all()
    if scope:
        rows = [r for r in rows if (r.source_refs or {}).get("scope") == scope]
    return [RoofCalculationResultOut.model_validate(r) for r in rows]


@router.post("/projects/{project_id}/recalculate", response_model=RoofRecalculateOut)
def recalculate_project_roof_quantities(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    """Run full deterministic geometry + flat/parapet + material assembly calculation pass across non-approved items."""
    from app.services.roofing.intelligence import generate_document_review_issues

    get_project(db, project_id, user, expected_trade="roofing")
    report = recalculate_project_takeoff(db, project_id, org_id=user.org_id, actor_email=user.email)
    generate_document_review_issues(db, project_id)
    report["open_issues_count"] = (
        db.query(RoofReviewIssue)
        .filter(RoofReviewIssue.project_id == project_id, RoofReviewIssue.status == "open")
        .count()
    )
    db.commit()
    return RoofRecalculateOut(**report)


@router.post("/items/{item_id}/approve", response_model=RoofTakeoffItemOut)
def approve_roof_item(
    item_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    item = _get_roof_item(db, item_id, user)
    if item.deleted_at:
        raise HTTPException(400, "Deleted item cannot be approved.")
    if item.approval_status == "rejected":
        raise HTTPException(409, "Rejected item cannot be approved until restored/edited.")
    if item.surface_quantity is None:
        raise HTTPException(409, "Resolve missing scale/pitch before approving this item.")
    pending_snaps = (
        db.query(RoofCalculationResult)
        .filter(
            RoofCalculationResult.takeoff_item_id == item.id,
            RoofCalculationResult.approval_status == "pending_review",
        )
        .count()
    )
    if item.approval_status == "pending_review" or pending_snaps > 0:
        raise HTTPException(409, "Resolve pending calculation issues or unconfirmed rules before approving.")
    item.approval_status = "approved"
    item.approved_by = user.email
    item.approved_at = datetime.now(timezone.utc)
    db.query(RoofCalculationResult).filter(
        RoofCalculationResult.takeoff_item_id == item.id,
        RoofCalculationResult.approval_status != "stale",
    ).update({RoofCalculationResult.approval_status: "approved"}, synchronize_session=False)
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=item.project_id,
        entity_type="takeoff_item",
        entity_id=item.id,
        action="approved",
        actor_email=user.email,
        after_state={"surface_quantity": item.surface_quantity, "rule_version": item.rule_version},
    )
    db.commit()
    db.refresh(item)
    return RoofTakeoffItemOut.model_validate(item)


@router.post("/items/{item_id}/unlock", response_model=RoofTakeoffItemOut)
def unlock_roof_item(
    item_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    item = _get_roof_item(db, item_id, user)
    item.approval_status = "draft"
    item.approved_by = None
    item.approved_at = None
    db.query(RoofCalculationResult).filter(
        RoofCalculationResult.takeoff_item_id == item.id,
        RoofCalculationResult.approval_status == "approved",
    ).update({RoofCalculationResult.approval_status: "draft"}, synchronize_session=False)
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=item.project_id,
        entity_type="takeoff_item",
        entity_id=item.id,
        action="unlocked",
        actor_email=user.email,
    )
    db.commit()
    db.refresh(item)
    return RoofTakeoffItemOut.model_validate(item)


@router.post("/items/{item_id}/reject", response_model=RoofTakeoffItemOut)
def reject_roof_item(
    item_id: str,
    body: RoofItemRejectIn | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    item = _get_roof_item(db, item_id, user)
    if item.approval_status == "approved":
        raise HTTPException(409, "Approved item is locked. Unlock it explicitly before rejecting.")
    before = {"approval_status": item.approval_status}
    item.approval_status = "rejected"
    db.query(RoofCalculationResult).filter(
        RoofCalculationResult.takeoff_item_id == item.id,
        RoofCalculationResult.approval_status.notin_(("approved", "stale")),
    ).update({RoofCalculationResult.approval_status: "stale"}, synchronize_session=False)
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=item.project_id,
        entity_type="takeoff_item",
        entity_id=item.id,
        action="rejected",
        actor_email=user.email,
        before_state=before,
        after_state={"approval_status": "rejected"},
        reason=(body.reason if body else ""),
    )
    db.commit()
    db.refresh(item)
    return RoofTakeoffItemOut.model_validate(item)


@router.get("/projects/{project_id}/issues", response_model=list[RoofReviewIssueOut])
def list_roof_issues(
    project_id: str,
    status: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    q = db.query(RoofReviewIssue).filter(RoofReviewIssue.project_id == project_id)
    if status:
        q = q.filter(RoofReviewIssue.status == status)
    rows = q.order_by(RoofReviewIssue.created_at.desc()).limit(300).all()
    return [RoofReviewIssueOut.model_validate(r) for r in rows]


@router.post("/projects/{project_id}/issues", response_model=RoofReviewIssueOut, status_code=201)
def create_roof_issue(
    project_id: str,
    body: RoofReviewIssueIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    get_project(db, project_id, user, expected_trade="roofing")
    if body.document_id:
        get_roof_document(db, body.document_id, user)
    if body.page_id:
        get_roof_page(db, body.page_id, user)
    if body.takeoff_item_id:
        _get_roof_item(db, body.takeoff_item_id, user)
    issue = RoofReviewIssue(project_id=project_id, **body.model_dump())
    db.add(issue)
    db.flush()
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=project_id,
        entity_type="issue",
        entity_id=issue.id,
        action="opened",
        actor_email=user.email,
        after_state={"issue_type": issue.issue_type, "severity": issue.severity},
    )
    db.commit()
    db.refresh(issue)
    return RoofReviewIssueOut.model_validate(issue)


@router.patch("/issues/{issue_id}", response_model=RoofReviewIssueOut)
def resolve_roof_issue(
    issue_id: str,
    body: RoofReviewIssueResolveIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    issue = db.get(RoofReviewIssue, issue_id)
    if not issue:
        raise HTTPException(404, "Review issue not found.")
    get_project(db, issue.project_id, user, expected_trade="roofing")
    before = {"status": issue.status}
    issue.status = body.status
    issue.resolution_note = body.resolution_note
    if body.status in ("resolved", "dismissed"):
        issue.resolved_by = user.email
        issue.resolved_at = datetime.now(timezone.utc)
    else:
        issue.resolved_by = None
        issue.resolved_at = None
    record_audit_event(
        db,
        org_id=user.org_id,
        project_id=issue.project_id,
        entity_type="issue",
        entity_id=issue.id,
        action=f"status:{body.status}",
        actor_email=user.email,
        before_state=before,
        after_state={"status": issue.status},
        reason=body.resolution_note,
    )
    db.commit()
    db.refresh(issue)
    return RoofReviewIssueOut.model_validate(issue)


@router.get("/projects/{project_id}/audit", response_model=list[RoofAuditEventOut])
def list_roof_audit_events(
    project_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    get_project(db, project_id, user, expected_trade="roofing")
    rows = (
        db.query(RoofAuditEvent)
        .filter(RoofAuditEvent.project_id == project_id)
        .order_by(RoofAuditEvent.created_at.desc())
        .limit(limit)
        .all()
    )
    return [RoofAuditEventOut.model_validate(r) for r in rows]


@router.get("/projects/{project_id}/ai-status", response_model=RoofAiStatusOut)
def get_roof_ai_status(
    project_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Report real live Jev/Gemini status, document ai_status (e.g. 402 payment_required), and open AI issues."""
    get_project(db, project_id, user, expected_trade="roofing")
    docs = (
        db.query(RoofDocument)
        .filter(RoofDocument.project_id == project_id, RoofDocument.archived_at.is_(None))
        .order_by(RoofDocument.created_at.desc())
        .all()
    )
    failed_jobs = (
        db.query(RoofProcessingJob)
        .filter(
            RoofProcessingJob.project_id == project_id,
            (RoofProcessingJob.status == "failed") | (RoofProcessingJob.error_code.isnot(None)),
        )
        .order_by(RoofProcessingJob.created_at.desc())
        .limit(20)
        .all()
    )
    open_ai_issues = (
        db.query(RoofReviewIssue)
        .filter(
            RoofReviewIssue.project_id == project_id,
            RoofReviewIssue.issue_type == "ai_provider_error",
            RoofReviewIssue.status == "open",
        )
        .count()
    )
    return RoofAiStatusOut(
        project_id=project_id,
        provider=configured_ai_diagnostics(),
        documents=[
            {
                "document_id": d.id,
                "filename": d.filename,
                "status": d.status,
                "ai_status": d.ai_status,
                "ai_error": d.ai_error,
            }
            for d in docs
        ],
        recent_failed_jobs=[RoofProcessingJobOut.model_validate(j) for j in failed_jobs],
        open_ai_issues=open_ai_issues,
    )


@router.get("/projects/{project_id}/intelligence", response_model=RoofProjectIntelligenceOut)
def get_roof_project_intelligence(
    project_id: str,
    include_superseded: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return structured Phase 2 document intelligence across active sheets of a Roofing project."""
    from app.services.roofing.intelligence import build_project_intelligence_summary

    get_project(db, project_id, user, expected_trade="roofing")
    data = build_project_intelligence_summary(db, project_id, include_superseded=include_superseded)
    return RoofProjectIntelligenceOut(**data)


@router.get("/pages/{page_id}/intelligence", response_model=RoofPageIntelligenceOut)
def get_roof_page_intelligence(
    page_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return structured Phase 2 document intelligence for a single Roofing sheet."""
    from app.services.roofing.intelligence import build_page_intelligence_payload

    page = get_roof_page(db, page_id, user)
    return RoofPageIntelligenceOut(**build_page_intelligence_payload(db, page))


@router.post("/pages/{page_id}/interpret-marking", response_model=RoofMarkingInterpretOut)
def interpret_roof_page_marking(
    page_id: str,
    body: RoofMarkingInterpretIn,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    """Interpret an estimator's marking using Jev/Gemini, nearby PDF/OCR text, and cross-sheet context.

    Never mutates the estimator's saved geometry or conditions; returns proposed classification + confirmation flag.
    """
    from app.services.roofing.intelligence import build_cross_sheet_context_digest

    page = get_roof_page(db, page_id, user)
    doc = db.get(RoofDocument, page.document_id)
    if not doc:
        raise HTTPException(404, "Roof document not found.")
    cls_row = db.query(RoofPageClassification).filter(RoofPageClassification.page_id == page.id).first()
    page_category = cls_row.detected_page_type if cls_row else "Other / Unknown"

    lines, _, _, _ = _read_page_lines(doc, page, run_ocr=False)
    cross_ctx, resolved_parapet = build_cross_sheet_context_digest(db, page.project_id, page.id)
    result = interpret_roof_marking(
        page_image_path=page.image_path,
        lines=lines,
        points=body.points,
        kind=body.kind,
        tool=body.tool,
        page_number=page.page_number,
        drawing_number=page.drawing_number or "",
        extracted_title=page.extracted_title or "",
        page_category=page_category,
        page_roof_system=page.roof_system,
        page_default_pitch=page.default_pitch,
        cross_sheet_context=cross_ctx,
        cross_sheet_parapet_ft=resolved_parapet,
    )

    if result.get("ai_error_code"):
        doc.ai_status = result["ai_status"]
        doc.ai_error = result["ai_error"]
        upsert_ai_provider_issue(
            db,
            project_id=page.project_id,
            document_id=doc.id,
            page_id=page.id,
            error_code=result["ai_error_code"],
            detail=result["ai_error"] or "AI interpretation failed",
        )
        db.commit()

    # Match best existing RoofCondition & RoofAssembly (strictly non-mutating suggestion)
    conds = db.query(RoofCondition).filter(RoofCondition.project_id == page.project_id, RoofCondition.kind == body.kind).all()
    comp_low = result["component"].lower()
    role = (result.get("edge_role") or "").lower()
    matched_cond = None
    for c in conds:
        if role and (c.edge_role or "").lower() == role:
            matched_cond = c
            break
    if not matched_cond:
        for c in conds:
            if any(tok in c.name.lower() for tok in comp_low.split("/") if len(tok.strip()) > 2):
                matched_cond = c
                break

    asms = db.query(RoofAssembly).filter(RoofAssembly.project_id == page.project_id).all()
    matched_asm = None
    for a in asms:
        if result.get("roof_system") and a.roof_system == result["roof_system"]:
            matched_asm = a
            break

    return RoofMarkingInterpretOut(
        page_id=page.id,
        item_id=body.item_id,
        component=result["component"],
        edge_role=result.get("edge_role"),
        scope=result.get("scope") or "new",
        roof_system=result.get("roof_system"),
        suggested_pitch=result.get("suggested_pitch"),
        suggested_parapet_height_ft=result.get("suggested_parapet_height_ft"),
        suggested_condition_id=matched_cond.id if matched_cond else None,
        suggested_assembly_id=matched_asm.id if matched_asm else None,
        confidence=result["confidence"],
        requires_confirmation=result["requires_confirmation"],
        detection_source=result["detection_source"],
        ai_status=result["ai_status"],
        ai_error=result.get("ai_error"),
        ai_error_code=result.get("ai_error_code"),
        reason=result.get("reason") or "",
        candidates=result.get("candidates") or [],
        nearby_evidence=result.get("nearby_evidence") or [],
        cross_sheet_evidence=cross_ctx[:1000],
    )


@router.post("/documents/{document_id}/analyze-intelligence", response_model=RoofProjectIntelligenceOut)
def analyze_roof_document_intelligence(
    document_id: str,
    allow_ai: bool = True,
    db: Session = Depends(get_db),
    user: User = Depends(require_editor),
):
    """Re-run Phase 2 revision precedence, ROOF_ASSEMBLY_AI_SCHEMA extraction, cross-sheet resolution & issue audit."""
    from app.services.roofing.ingestion import extract_roof_assembly_references
    from app.services.roofing.intelligence import build_project_intelligence_summary

    doc = get_roof_document(db, document_id, user)
    if doc.archived_at is not None:
        raise HTTPException(409, "Archived documents cannot be analyzed.")
    extract_roof_assembly_references(doc.id, allow_ai=allow_ai)
    db.expire_all()
    data = build_project_intelligence_summary(db, doc.project_id)
    return RoofProjectIntelligenceOut(**data)
