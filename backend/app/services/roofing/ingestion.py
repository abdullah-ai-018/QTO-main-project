"""Roofing PDF ingestion, rendering, OCR, classification, context extraction, and Context DB indexing.

Reuses existing pdf_processing rendering/text extraction, PaddleOCR/OCRia fallback, and context-db storage
without modifying Drywall's PlanFile/Sheet workflow.
"""

from __future__ import annotations

import json
import logging
import os
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterable

import fitz
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.context_db import ContextSessionLocal, init_context_database
from app.core.db import SessionLocal
from app.roofing_models import (
    RoofDocument,
    RoofDocumentPage,
    RoofDocumentReference,
    RoofExtractedEntity,
    RoofPageClassification,
    RoofProcessingJob,
)
from app.services.context import store as context_store
from app.services.documents import ocr as ocr_service
from app.services.documents import pdf_processing, search as search_service
from app.services.roofing.ai_detector import (
    extract_roof_assemblies_with_ai,
    extract_roof_intelligence_with_ai,
    gemini_configured,
    jev_configured,
)
from app.services.roofing.classification import classify_roof_page
from app.services.roofing.extraction import (
    extract_revision_identifier,
    extract_roofing_entities_and_refs,
    normalize_sheet_key,
)
from app.services.roofing.intelligence import (
    apply_revision_precedence,
    build_cross_sheet_context_digest,
    generate_document_review_issues,
    sync_page_inferred_metadata,
)
from app.services.roofing.rules import classify_ai_error, upsert_ai_provider_issue

log = logging.getLogger(__name__)

ROOF_EXTRACTOR_VERSION = 2
_ROOF_TEXT_MIN_LINES = 8


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _roof_asset_dir(project_id: str, doc_id: str) -> str:
    root = os.path.join(settings.storage_dir, "projects", project_id, "roofing", doc_id)
    os.makedirs(root, exist_ok=True)
    return root


def _roof_text_cache_path(image_path: str) -> str:
    return os.path.splitext(image_path)[0] + "_roof_lines.json"


def save_lines_cache(image_path: str | None, lines: list[dict]) -> None:
    if not image_path:
        return
    try:
        with open(_roof_text_cache_path(image_path), "w", encoding="utf-8") as fh:
            json.dump(lines, fh)
    except OSError:
        log.warning("Could not write roofing line cache beside %s", image_path)


def load_lines_cache(image_path: str | None) -> list[dict]:
    if not image_path:
        return []
    path = _roof_text_cache_path(image_path)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, list):
                return data
        except (OSError, ValueError):
            pass
    return []


# ---------------------------------------------------------------------------
# Duplicate & revision helpers (mirrors Drywall's revisions.py conventions)
# ---------------------------------------------------------------------------

def earlier_roof_copy(db: Session, project_id: str, sha256: str) -> RoofDocument | None:
    """Return the most useful earlier upload of the exact same PDF content in this Roofing project."""
    return (
        db.query(RoofDocument)
        .filter(
            RoofDocument.project_id == project_id,
            RoofDocument.sha256 == sha256,
            RoofDocument.status == "ready",
        )
        .order_by(RoofDocument.archived_at.is_not(None), RoofDocument.created_at.desc())
        .first()
    )


def archive_roof_document(db: Session, doc: RoofDocument, when: datetime | None = None) -> None:
    """Soft-archive a Roofing PDF and its pages while preserving audit & revision history."""
    when = when or _now()
    doc.archived_at = when
    (
        db.query(RoofDocumentPage)
        .filter(RoofDocumentPage.document_id == doc.id)
        .update({RoofDocumentPage.archived_at: when}, synchronize_session=False)
    )


def restore_roof_document(db: Session, doc: RoofDocument) -> int:
    """Restore an archived Roofing PDF with the same SHA-256 and archive any active same-filename superseded copy."""
    if doc.archived_at is not None:
        active_same_name = (
            db.query(RoofDocument)
            .filter(
                RoofDocument.project_id == doc.project_id,
                RoofDocument.id != doc.id,
                RoofDocument.archived_at.is_(None),
                RoofDocument.filename == doc.filename,
            )
            .all()
        )
        for other in active_same_name:
            archive_roof_document(db, other)
        doc.archived_at = None
        (
            db.query(RoofDocumentPage)
            .filter(RoofDocumentPage.document_id == doc.id)
            .update({RoofDocumentPage.archived_at: None}, synchronize_session=False)
        )
    return (
        db.query(RoofDocumentPage)
        .filter(RoofDocumentPage.document_id == doc.id, RoofDocumentPage.archived_at.is_(None))
        .count()
    )


def replaced_roof_docs(db: Session, project_id: str, filename: str, exclude_id: str) -> list[RoofDocument]:
    """Earlier non-archived documents with the same filename that are superseded by a revised upload."""
    return (
        db.query(RoofDocument)
        .filter(
            RoofDocument.project_id == project_id,
            RoofDocument.id != exclude_id,
            RoofDocument.archived_at.is_(None),
            RoofDocument.filename == filename,
        )
        .order_by(RoofDocument.created_at.desc())
        .all()
    )


def cleanup_roof_context(project_id: str, document_id: str) -> None:
    """Best-effort removal of a Roofing document from the Context DB when archived/deleted."""
    try:
        if not init_context_database():
            return
        with ContextSessionLocal() as context:
            context_store.delete_document(context, document_id)
            context.commit()
    except SQLAlchemyError as exc:
        log.warning("Could not delete roofing document %s (project %s) from context DB: %s", document_id, project_id, exc)


# ---------------------------------------------------------------------------
# Job tracking helpers
# ---------------------------------------------------------------------------

def start_job(
    db: Session,
    *,
    project_id: str,
    document_id: str,
    job_type: str,
    task_name: str,
    celery_task_id: str | None = None,
) -> RoofProcessingJob:
    job = RoofProcessingJob(
        project_id=project_id,
        document_id=document_id,
        job_type=job_type,
        task_name=task_name,
        celery_task_id=celery_task_id,
        status="running",
        started_at=_now(),
    )
    db.add(job)
    db.flush()
    return job


def complete_job(db: Session, job: RoofProcessingJob, *, result: dict | None = None) -> None:
    job.status = "completed"
    job.finished_at = _now()
    job.error = None
    if result is not None:
        job.result = result


def fail_job(db: Session, job: RoofProcessingJob, error: str, *, retrying: bool = False) -> None:
    job.status = "retrying" if retrying else "failed"
    if retrying:
        job.attempt = (job.attempt or 1) + 1
    job.error = str(error)[:4000]
    job.finished_at = None if retrying else _now()


# ---------------------------------------------------------------------------
# Step 1: Render pages & extract initial vector text / title-block metadata
# ---------------------------------------------------------------------------

def process_roof_document(document_id: str, *, celery_task_id: str | None = None) -> bool:
    """Render every page of a Roofing PDF, read initial title-block info, and persist RoofDocumentPage rows."""
    with SessionLocal() as db:
        doc = db.get(RoofDocument, document_id)
        if not doc or not doc.path or not os.path.exists(doc.path):
            log.warning("Roofing document %s missing on disk; skipping render", document_id)
            return False

        doc.status = "rendering"
        doc.error = None
        job = start_job(
            db,
            project_id=doc.project_id,
            document_id=doc.id,
            job_type="render",
            task_name="roofing.process_document",
            celery_task_id=celery_task_id,
        )
        db.commit()
        job_id = job.id
        pdf_path = doc.path
        project_id = doc.project_id

    out_dir = _roof_asset_dir(project_id, document_id)
    rendered_pages: list[dict] = []
    pdf_metadata: dict = {}

    try:
        with fitz.open(pdf_path) as pdf:
            pdf_metadata = dict(pdf.metadata or {})
            page_count = pdf.page_count
            reads = [pdf_processing.PageRead.from_page(pdf[idx]) for idx in range(page_count)]
            title_ctx = pdf_processing.sheet_context(reads)
            for idx in range(page_count):
                page = pdf[idx]
                read = reads[idx]
                img_path = os.path.join(out_dir, f"page_{idx + 1}.png")
                thumb_path = os.path.join(out_dir, f"page_{idx + 1}_thumb.png")
                width, height, dpi = pdf_processing._render(
                    page,
                    img_path,
                    settings.max_render_px,
                    settings.render_dpi,
                    thumb_path=thumb_path,
                )
                lines = search_service.page_lines(read, dpi)
                text = pdf_processing.page_text(read)
                scanned = pdf_processing.is_scanned(read, text)
                sheet_num, sheet_title = pdf_processing.guess_sheet_info(read, title_ctx)
                scale_info = pdf_processing.detect_scale(text)
                revision_id = extract_revision_identifier(lines, pdf_metadata=pdf_metadata)

                save_lines_cache(img_path, lines)
                rendered_pages.append({
                    "page_number": idx + 1,
                    "width": width,
                    "height": height,
                    "dpi": float(dpi),
                    "image_path": img_path,
                    "thumb_path": thumb_path,
                    "drawing_number": (sheet_num or f"P-{idx + 1}")[:64],
                    "extracted_title": (sheet_title or "")[:255],
                    "revision_identifier": (revision_id or "")[:64],
                    "scale_text": scale_info[0][:80] if scale_info else None,
                    "pixels_per_foot": float(scale_info[1]) if scale_info else None,
                    "scale_source": "detected" if scale_info else "none",
                    "text_source": "none" if (scanned and not lines) else "pdf",
                    "ocr_status": "pending" if (scanned or len(lines) < _ROOF_TEXT_MIN_LINES) else "skipped",
                    "ocr_text_count": len(lines),
                })
    except Exception as exc:
        log.exception("Failed rendering Roofing document %s", document_id)
        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if doc:
                doc.status = "failed"
                doc.error = f"PDF rendering failed: {exc}"[:4000]
            j = db.get(RoofProcessingJob, job_id)
            if j:
                fail_job(db, j, str(exc))
            db.commit()
        raise

    with SessionLocal() as db:
        doc = db.get(RoofDocument, document_id)
        if not doc:
            return False
        doc.page_count = len(rendered_pages)
        doc.pages_done = len(rendered_pages)
        if not doc.revision_label:
            first_rev = next((p["revision_identifier"] for p in rendered_pages if p["revision_identifier"]), "")
            doc.revision_label = first_rev or None

        existing_by_num = {
            p.page_number: p
            for p in db.query(RoofDocumentPage).filter(RoofDocumentPage.document_id == doc.id).all()
        }
        for row in rendered_pages:
            page_row = existing_by_num.get(row["page_number"])
            if page_row is None:
                page_row = RoofDocumentPage(
                    project_id=project_id,
                    document_id=doc.id,
                    page_number=row["page_number"],
                )
                db.add(page_row)
            page_row.width = row["width"]
            page_row.height = row["height"]
            page_row.dpi = row["dpi"]
            page_row.image_path = row["image_path"]
            page_row.thumb_path = row["thumb_path"]
            page_row.drawing_number = row["drawing_number"]
            page_row.extracted_title = row["extracted_title"]
            page_row.revision_identifier = row["revision_identifier"]
            page_row.scale_text = row["scale_text"]
            page_row.pixels_per_foot = row["pixels_per_foot"]
            if not page_row.scale_verified:
                page_row.scale_source = row["scale_source"]
            page_row.text_source = row["text_source"]
            page_row.ocr_status = row["ocr_status"]
            page_row.ocr_text_count = row["ocr_text_count"]
            page_row.processing_status = "rendered"
            page_row.ocr_error = None

        doc.status = "rendered"
        doc.error = None

        # Archive explicitly replaced document once new revision renders cleanly
        if doc.replaces_id:
            old_explicit = db.get(RoofDocument, doc.replaces_id)
            if old_explicit and old_explicit.project_id == doc.project_id and old_explicit.archived_at is None:
                archive_roof_document(db, old_explicit)

        # Also archive any same-filename earlier copy
        for old in replaced_roof_docs(db, doc.project_id, doc.filename, doc.id):
            if not doc.replaces_id:
                doc.replaces_id = old.id
            archive_roof_document(db, old)

        db.flush()
        rev_summary = apply_revision_precedence(db, doc.project_id)

        j = db.get(RoofProcessingJob, job_id)
        if j:
            complete_job(db, j, result={"page_count": len(rendered_pages), "superseded_pages": rev_summary["superseded_pages"]})
        db.commit()
    return True


# ---------------------------------------------------------------------------
# Helpers to load unified lines (PDF text + OCR fallback) for a Roofing page
# ---------------------------------------------------------------------------

def _ocr_words_to_lines(words: list[dict] | None) -> list[dict]:
    out = []
    for item in words or []:
        text = str(item.get("text") or "").strip()
        if text:
            out.append({
                "text": text,
                "box": item.get("box"),
                "score": item.get("score"),
            })
    return out


def _read_page_lines(
    doc: RoofDocument,
    page: RoofDocumentPage,
    *,
    run_ocr: bool = False,
) -> tuple[list[dict], str, str | None, str | None]:
    """Return (lines, text_source, ocr_error, ocr_engine) for a Roofing page."""
    cached = load_lines_cache(page.image_path)
    if not cached and doc.path and os.path.exists(doc.path):
        try:
            with fitz.open(doc.path) as pdf:
                if 0 <= page.page_number - 1 < pdf.page_count:
                    cached = search_service.page_lines(pdf[page.page_number - 1], page.dpi or float(settings.render_dpi))
                    save_lines_cache(page.image_path, cached)
        except Exception as exc:
            log.warning("Could not extract PDF lines for roof page %s: %s", page.id, exc)

    ocr_error: str | None = None
    ocr_engine: str | None = None
    ocr_lines: list[dict] = []
    if page.image_path and os.path.exists(page.image_path):
        needs_ocr = len(cached) < _ROOF_TEXT_MIN_LINES or page.text_source in ("ocr", "none")
        if run_ocr and needs_ocr and ocr_service.ocr_enabled():
            try:
                words = ocr_service.sheet_ocr(page.image_path, run=True, timeout_s=settings.ocr_page_timeout_s)
                ocr_lines = _ocr_words_to_lines(words)
                ocr_engine = ocr_service.last_engine()
            except (ocr_service.OcrFailed, ocr_service.OcrTimeout) as exc:
                ocr_error = str(exc)
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                ocr_error = str(exc)
        else:
            words = ocr_service.sheet_ocr(page.image_path, run=False)
            ocr_lines = _ocr_words_to_lines(words)
            if ocr_lines:
                ocr_engine = ocr_service.cached_engine(page.image_path)

    if ocr_lines and cached:
        return list(cached) + list(ocr_lines), "pdf_and_ocr", ocr_error, ocr_engine
    if ocr_lines:
        return ocr_lines, "ocr", ocr_error, ocr_engine
    if cached:
        return cached, "pdf", ocr_error, ocr_engine
    return [], "none", ocr_error, ocr_engine


# ---------------------------------------------------------------------------
# Step 2: Roofing OCR & Context Extraction (entities + cross-sheet refs)
# ---------------------------------------------------------------------------

def resolve_roof_references(db: Session, project_id: str, document_id: str | None = None) -> int:
    """Resolve pending/ambiguous cross-sheet references across active non-superseded pages by normalized sheet key."""
    active_pages = (
        db.query(RoofDocumentPage)
        .filter(
            RoofDocumentPage.project_id == project_id,
            RoofDocumentPage.archived_at.is_(None),
        )
        .all()
    )
    by_sheet_key: dict[str, list[RoofDocumentPage]] = {}
    for p in active_pages:
        key = normalize_sheet_key(p.drawing_number)
        if key:
            by_sheet_key.setdefault(key, []).append(p)

    query = db.query(RoofDocumentReference).filter(RoofDocumentReference.project_id == project_id)
    if document_id:
        query = query.filter(RoofDocumentReference.document_id == document_id)
    refs = query.all()
    resolved_count = 0
    for ref in refs:
        key = normalize_sheet_key(ref.target_sheet_key or ref.target_drawing_number)
        if not key:
            continue
        all_matches = by_sheet_key.get(key, [])
        # Revision precedence: prefer latest non-superseded pages over older revisions
        non_superseded = [m for m in all_matches if not m.is_superseded]
        matches = non_superseded or all_matches
        if len(matches) == 1:
            ref.target_page_id = matches[0].id
            ref.status = "resolved"
            resolved_count += 1
        elif len(matches) > 1:
            same_doc = [m for m in matches if m.document_id == ref.document_id]
            if len(same_doc) == 1:
                ref.target_page_id = same_doc[0].id
                ref.status = "resolved"
                resolved_count += 1
            else:
                ref.target_page_id = None
                ref.status = "ambiguous"
        else:
            ref.target_page_id = None
            ref.status = "pending"
    return resolved_count


def extract_roof_document_context(
    document_id: str,
    *,
    page_id: str | None = None,
    run_ocr: bool = True,
    celery_task_id: str | None = None,
) -> bool:
    """Run OCR fallback if needed, refresh title-block metadata, extract Roofing entities & cross-sheet references."""
    with SessionLocal() as db:
        doc = db.get(RoofDocument, document_id)
        if not doc:
            return False
        doc.status = "processing"
        job = start_job(
            db,
            project_id=doc.project_id,
            document_id=doc.id,
            job_type="extract_context",
            task_name="roofing.extract_roofing_context",
            celery_task_id=celery_task_id,
        )
        db.commit()
        job_id = job.id
        project_id = doc.project_id

    entities_saved = 0
    refs_saved = 0
    ocr_failures = 0

    try:
        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if not doc:
                return False
            page_query = db.query(RoofDocumentPage).filter(RoofDocumentPage.document_id == doc.id)
            if page_id:
                page_query = page_query.filter(RoofDocumentPage.id == page_id)
            pages = page_query.order_by(RoofDocumentPage.page_number).all()

            for page in pages:
                lines, source, ocr_error, ocr_engine = _read_page_lines(doc, page, run_ocr=run_ocr)
                if ocr_error:
                    page.ocr_status = "failed"
                    page.ocr_error = ocr_error[:2000]
                    ocr_failures += 1
                elif "ocr" in source:
                    page.ocr_status = "done"
                    page.ocr_error = None
                elif page.ocr_status == "pending":
                    page.ocr_status = "skipped" if len(lines) >= _ROOF_TEXT_MIN_LINES else "pending"

                page.text_source = source
                page.ocr_engine = ocr_engine
                page.ocr_text_count = len(lines)

                # Refresh drawing number / title from OCR corner if initially empty/fallback
                if "ocr" in source and (not page.extracted_title or re.match(r"^P-\d+$", page.drawing_number or "")):
                    ocr_only = _ocr_words_to_lines(
                        ocr_service.sheet_ocr(page.image_path, run=False) if page.image_path else []
                    )
                    if ocr_only and page.width and page.height:
                        num, title, _ = ocr_service.title_block_info(ocr_only, page.width, page.height)
                        if num and re.match(r"^P-\d+$", page.drawing_number or ""):
                            page.drawing_number = num[:64]
                        if title and not page.extracted_title:
                            page.extracted_title = title[:255]

                if not page.revision_identifier:
                    rev = extract_revision_identifier(lines)
                    if rev:
                        page.revision_identifier = rev[:64]

                if not page.scale_text and lines:
                    scale_info = pdf_processing.detect_scale(" ".join(l.get("text", "") for l in lines))
                    if scale_info:
                        page.scale_text = scale_info[0][:80]
                        page.pixels_per_foot = float(scale_info[1])
                        if not page.scale_verified:
                            page.scale_source = "detected"

                cls_row = db.query(RoofPageClassification).filter(RoofPageClassification.page_id == page.id).first()
                page_category = cls_row.detected_page_type if cls_row else "Other / Unknown"

                # Clear previous extracted rows for idempotency
                db.query(RoofExtractedEntity).filter(RoofExtractedEntity.page_id == page.id).delete(
                    synchronize_session=False
                )
                db.query(RoofDocumentReference).filter(RoofDocumentReference.source_page_id == page.id).delete(
                    synchronize_session=False
                )

                ent_source = "ocr" if source == "ocr" else "pdf_text"
                entities, references = extract_roofing_entities_and_refs(
                    lines,
                    source_type=ent_source,
                    page_category=page_category,
                )
                for ent in entities:
                    db.add(
                        RoofExtractedEntity(
                            project_id=project_id,
                            document_id=doc.id,
                            page_id=page.id,
                            page_number=page.page_number,
                            category=ent["category"],
                            entity_type=ent["entity_type"],
                            label=ent["label"],
                            normalized_value=ent["normalized_value"],
                            raw_text=ent["raw_text"],
                            bbox=ent.get("bbox"),
                            source_type=ent.get("source_type") or ent_source,
                            confidence=float(ent.get("confidence") or 0.7),
                            verified=bool(ent.get("verified", False)),
                            details=ent.get("details") or {},
                        )
                    )
                    entities_saved += 1

                for ref in references:
                    db.add(
                        RoofDocumentReference(
                            project_id=project_id,
                            document_id=doc.id,
                            source_page_id=page.id,
                            source_page_number=page.page_number,
                            reference_type=ref["reference_type"],
                            reference_label=ref["reference_label"],
                            target_drawing_number=ref.get("target_drawing_number"),
                            target_sheet_key=ref.get("target_sheet_key"),
                            target_identifier=ref.get("target_identifier"),
                            evidence_text=ref.get("evidence_text") or "",
                            bbox=ref.get("bbox"),
                            confidence=float(ref.get("confidence") or 0.7),
                            status="pending",
                        )
                    )
                    refs_saved += 1

                sync_page_inferred_metadata(page, entities)
                page.processing_status = "ready" if not ocr_error else "partial"

            db.flush()
            rev_summary = apply_revision_precedence(db, project_id)
            resolved = resolve_roof_references(db, project_id)
            j = db.get(RoofProcessingJob, job_id)
            if j:
                complete_job(
                    db,
                    j,
                    result={
                        "entities_saved": entities_saved,
                        "references_saved": refs_saved,
                        "references_resolved": resolved,
                        "superseded_pages": rev_summary["superseded_pages"],
                        "ocr_failures": ocr_failures,
                    },
                )
            db.commit()
        return True
    except SoftTimeLimitExceeded as exc:
        with SessionLocal() as db:
            j = db.get(RoofProcessingJob, job_id)
            if j:
                fail_job(db, j, f"Context extraction timed out: {exc}")
            db.commit()
        return False
    except Exception as exc:
        log.exception("Roofing context extraction failed for %s", document_id)
        with SessionLocal() as db:
            j = db.get(RoofProcessingJob, job_id)
            if j:
                fail_job(db, j, str(exc))
            db.commit()
        raise


# ---------------------------------------------------------------------------
# Step 3: Roofing Document Page Classification (11 categories)
# ---------------------------------------------------------------------------

def classify_roof_document_pages(
    document_id: str,
    *,
    allow_ai: bool = True,
    celery_task_id: str | None = None,
) -> bool:
    """Classify every page of a Roofing PDF, preserving human-corrected/verified overrides."""
    with SessionLocal() as db:
        doc = db.get(RoofDocument, document_id)
        if not doc:
            return False
        job = start_job(
            db,
            project_id=doc.project_id,
            document_id=doc.id,
            job_type="classify",
            task_name="roofing.classify_pages",
            celery_task_id=celery_task_id,
        )
        db.commit()
        job_id = job.id
        project_id = doc.project_id

    classified = 0
    try:
        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if not doc:
                return False
            pages = (
                db.query(RoofDocumentPage)
                .filter(RoofDocumentPage.document_id == doc.id)
                .order_by(RoofDocumentPage.page_number)
                .all()
            )
            ai_state: dict = {"jev": True, "gemini": True, "last_error": None, "gemini_error": None}
            for page in pages:
                existing = (
                    db.query(RoofPageClassification)
                    .filter(RoofPageClassification.page_id == page.id)
                    .first()
                )
                # Preserve verified / manually corrected estimator classifications
                if existing and existing.review_status in ("verified", "corrected"):
                    continue

                lines, source, _, _ = _read_page_lines(doc, page, run_ocr=False)
                result = classify_roof_page(
                    drawing_number=page.drawing_number or "",
                    extracted_title=page.extracted_title or "",
                    lines=lines,
                    image_path=page.image_path,
                    page_number=page.page_number,
                    is_ocr=(source == "ocr"),
                    allow_ai=allow_ai,
                    ai_state=ai_state,
                )

                if existing is None:
                    existing = RoofPageClassification(
                        project_id=project_id,
                        document_id=doc.id,
                        page_id=page.id,
                        page_number=page.page_number,
                    )
                    db.add(existing)
                existing.detected_page_type = result["detected_page_type"]
                existing.extracted_title = (page.extracted_title or "")[:255]
                existing.drawing_number = (page.drawing_number or "")[:64]
                existing.revision_identifier = (page.revision_identifier or doc.revision_label or "")[:64]
                existing.classification_confidence = float(result["classification_confidence"])
                existing.detection_source = result["detection_source"]
                # CRITICAL rule: never silently classify uncertain pages as verified
                existing.review_status = result["review_status"]
                existing.evidence = result.get("evidence")
                classified += 1

            err_info = ai_state.get("last_error") or ai_state.get("gemini_error")
            if err_info:
                doc.ai_status = err_info["status"]
                doc.ai_error = f"[{err_info['code']}] {err_info['message']}"[:1000]
                upsert_ai_provider_issue(
                    db,
                    project_id=project_id,
                    document_id=doc.id,
                    page_id=None,
                    error_code=err_info["code"],
                    detail=doc.ai_error,
                )
            else:
                doc.ai_status = "disabled_mock" if settings.ai_mock else "ready"
                doc.ai_error = None

            j = db.get(RoofProcessingJob, job_id)
            if j:
                if err_info:
                    j.error_code = err_info["code"]
                complete_job(
                    db,
                    j,
                    result={
                        "pages_classified": classified,
                        "ai_status": doc.ai_status,
                        "error_code": err_info["code"] if err_info else None,
                    },
                )
            db.commit()
        return True
    except Exception as exc:
        log.exception("Roofing classification failed for %s", document_id)
        st, code = classify_ai_error(exc)
        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if doc:
                doc.ai_status = st
                doc.ai_error = f"[{code}] {exc}"[:1000]
            j = db.get(RoofProcessingJob, job_id)
            if j:
                j.error_code = code
                fail_job(db, j, str(exc))
            db.commit()
        raise


# ---------------------------------------------------------------------------
# Step 4: Revision precedence, ROOF_ASSEMBLY_AI_SCHEMA + Intelligence AI,
# cross-sheet linking & persistent RoofReviewIssue generation
# ---------------------------------------------------------------------------

_INTELLIGENCE_AI_CATEGORIES = {
    "Roof Plan",
    "Roof Framing Plan",
    "Roof Demolition Plan",
    "Roof Assembly Schedule",
    "Roof Detail",
    "Building Section",
    "Building Elevation",
    "Roof Drainage Plan",
    "Roofing Specification",
}


def extract_roof_assembly_references(
    document_id: str,
    *,
    allow_ai: bool = True,
    celery_task_id: str | None = None,
) -> bool:
    """Apply revision precedence, run structured Roofing AI (ROOF_ASSEMBLY_AI_SCHEMA),
    resolve cross-sheet references, and generate persistent RoofReviewIssue records."""
    from app.services.ai import llm

    with SessionLocal() as db:
        doc = db.get(RoofDocument, document_id)
        if not doc:
            return False
        job = start_job(
            db,
            project_id=doc.project_id,
            document_id=doc.id,
            job_type="extract_references",
            task_name="roofing.extract_assembly_references",
            celery_task_id=celery_task_id,
        )
        db.flush()

        rev_summary = apply_revision_precedence(db, doc.project_id)
        resolved = resolve_roof_references(db, doc.project_id)

        ai_entities_saved = 0
        ai_err_info: dict | None = None
        if allow_ai and not settings.ai_mock and (gemini_configured() or jev_configured()):
            pages = (
                db.query(RoofDocumentPage)
                .filter(
                    RoofDocumentPage.document_id == doc.id,
                    RoofDocumentPage.archived_at.is_(None),
                    RoofDocumentPage.is_superseded.is_(False),
                )
                .order_by(RoofDocumentPage.page_number)
                .all()
            )
            cls_by_page = {
                c.page_id: c
                for c in db.query(RoofPageClassification).filter(RoofPageClassification.document_id == doc.id).all()
            }
            for page in pages:
                if ai_err_info and ai_err_info["status"] in ("payment_required", "failed"):
                    break
                cls_row = cls_by_page.get(page.id)
                cat = cls_row.detected_page_type if cls_row else "Other / Unknown"
                if cat not in _INTELLIGENCE_AI_CATEGORIES:
                    continue
                lines, _, _, _ = _read_page_lines(doc, page, run_ocr=False)
                cross_ctx, _ = build_cross_sheet_context_digest(db, doc.project_id, page.id)
                proposed_ents: list[dict] = []
                try:
                    if gemini_configured():
                        asm_ents, _, _ = extract_roof_assemblies_with_ai(
                            page.image_path,
                            lines,
                            page_category=cat,
                            drawing_number=page.drawing_number or "",
                            page_number=page.page_number,
                            cross_sheet_context=cross_ctx,
                            raise_on_error=True,
                        )
                        proposed_ents.extend(asm_ents)
                    intel_ents, _ = extract_roof_intelligence_with_ai(
                        page.image_path,
                        lines,
                        page_category=cat,
                        drawing_number=page.drawing_number or "",
                        page_number=page.page_number,
                        cross_sheet_context=cross_ctx,
                        raise_on_error=True,
                    )
                    proposed_ents.extend(intel_ents)
                except (llm.AIError, TimeoutError) as exc:
                    st, code = classify_ai_error(exc)
                    ai_err_info = {"status": st, "code": code, "message": str(exc)}
                    doc.ai_status = st
                    doc.ai_error = f"[{code}] {exc}"[:1000]
                    job.error_code = code
                    upsert_ai_provider_issue(
                        db,
                        project_id=doc.project_id,
                        document_id=doc.id,
                        page_id=page.id,
                        error_code=code,
                        detail=doc.ai_error,
                    )
                    continue

                if proposed_ents:
                    db.query(RoofExtractedEntity).filter(
                        RoofExtractedEntity.page_id == page.id,
                        RoofExtractedEntity.source_type == "ai",
                    ).delete(synchronize_session=False)
                    for ent in proposed_ents:
                        db.add(
                            RoofExtractedEntity(
                                project_id=doc.project_id,
                                document_id=doc.id,
                                page_id=page.id,
                                page_number=page.page_number,
                                category=ent["category"],
                                entity_type=ent["entity_type"],
                                label=ent["label"],
                                normalized_value=ent["normalized_value"],
                                raw_text=ent["raw_text"],
                                bbox=ent.get("bbox"),
                                source_type="ai",
                                confidence=float(ent.get("confidence") or 0.7),
                                verified=False,
                                details=ent.get("details") or {},
                            )
                        )
                        ai_entities_saved += 1
                    sync_page_inferred_metadata(page, proposed_ents)

        issue_summary = generate_document_review_issues(db, doc.project_id)
        doc.status = "ready"
        complete_job(
            db,
            job,
            result={
                "references_resolved": resolved,
                "superseded_pages": rev_summary["superseded_pages"],
                "ai_entities_saved": ai_entities_saved,
                "ai_error_code": ai_err_info["code"] if ai_err_info else None,
                "issues": issue_summary,
            },
        )
        db.commit()
    return True


# ---------------------------------------------------------------------------
# Step 5: Persist Roofing pages, entities, and references to Context DB
# ---------------------------------------------------------------------------

@contextmanager
def _roof_context_lock():
    if not init_context_database():
        yield None
        return
    with ContextSessionLocal() as context:
        yield context


def index_roof_document_context(document_id: str, *, celery_task_id: str | None = None) -> bool:
    """Persist Roofing document pages, Roofing-tagged entities, and cross-sheet refs in Context DB."""
    if not init_context_database():
        log.info("Context DB disabled or unavailable; skipping roofing context indexing for %s", document_id)
        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if doc:
                doc.status = "ready"
                db.commit()
        return False

    with SessionLocal() as db:
        doc = db.get(RoofDocument, document_id)
        if not doc or doc.archived_at is not None:
            return False
        doc.context_index_started_at = _now()
        doc.context_index_error = None
        job = start_job(
            db,
            project_id=doc.project_id,
            document_id=doc.id,
            job_type="index",
            task_name="roofing.index_documents",
            celery_task_id=celery_task_id,
        )
        db.commit()
        job_id = job.id

    indexed_pages = 0
    try:
        with _roof_context_lock() as context:
            if context is None:
                return False
            with SessionLocal() as db:
                doc = db.get(RoofDocument, document_id)
                if not doc:
                    return False
                context_store.ensure_document(
                    context,
                    document_id=doc.id,
                    project_id=doc.project_id,
                    filename=doc.filename,
                    page_count=doc.page_count or 0,
                    original_path=doc.path,
                    metadata={
                        "trade": "roofing",
                        "revision_label": doc.revision_label,
                        "sha256": doc.sha256,
                    },
                )
                context.commit()

                pages = (
                    db.query(RoofDocumentPage)
                    .filter(RoofDocumentPage.document_id == doc.id)
                    .order_by(RoofDocumentPage.page_number)
                    .all()
                )
                cls_by_page = {
                    c.page_id: c
                    for c in db.query(RoofPageClassification)
                    .filter(RoofPageClassification.document_id == doc.id)
                    .all()
                }
                entities_by_page: dict[str, list[RoofExtractedEntity]] = {}
                for ent in db.query(RoofExtractedEntity).filter(RoofExtractedEntity.document_id == doc.id).all():
                    entities_by_page.setdefault(ent.page_id, []).append(ent)
                refs_by_page: dict[str, list[RoofDocumentReference]] = {}
                for ref in db.query(RoofDocumentReference).filter(RoofDocumentReference.document_id == doc.id).all():
                    refs_by_page.setdefault(ref.source_page_id, []).append(ref)

                for page in pages:
                    lines, source, _, _ = _read_page_lines(doc, page, run_ocr=False)
                    ctx_source = "ocr" if source == "ocr" else "pdf"
                    texts = [
                        {
                            "text": line.get("text") or "",
                            "box": line.get("box"),
                            "source": ctx_source,
                            "kind": "line",
                            "confidence": line.get("score"),
                        }
                        for line in lines
                        if (line.get("text") or "").strip()
                    ]
                    cls_row = cls_by_page.get(page.id)
                    categories: list[dict] = [{"kind": "trade:roofing", "confidence": 1.0}]
                    if cls_row:
                        categories.append({
                            "kind": f"roof_{cls_row.detected_page_type}",
                            "confidence": cls_row.classification_confidence,
                            "evidence": cls_row.detection_source,
                        })

                    ctx_entities = [
                        {
                            "kind": f"roof_{ent.category}_{ent.entity_type}",
                            "value": ent.label,
                            "box": ent.bbox,
                            "confidence": ent.confidence,
                            "metadata": {
                                "trade": "roofing",
                                "category": ent.category,
                                "entity_type": ent.entity_type,
                                "raw_text": ent.raw_text,
                                **(ent.details or {}),
                            },
                        }
                        for ent in entities_by_page.get(page.id, [])
                    ]
                    ctx_refs = [
                        {
                            "kind": ref.reference_type,
                            "target_sheet_number": ref.target_drawing_number,
                            "label": ref.reference_label,
                            "box": ref.bbox,
                            "evidence": ref.evidence_text,
                            "confidence": ref.confidence,
                        }
                        for ref in refs_by_page.get(page.id, [])
                    ]

                    status = context_store.PAGE_OK
                    if page.ocr_status == "pending" and not texts:
                        status = context_store.PAGE_NEEDS_OCR
                    elif not texts:
                        status = context_store.PAGE_NO_TEXT

                    context_store.save_page_context(
                        context,
                        document_id=doc.id,
                        page_id=page.id,
                        page_number=page.page_number,
                        sheet_number=page.drawing_number or f"P-{page.page_number}",
                        title=page.extracted_title or "",
                        width=page.width or 0,
                        height=page.height or 0,
                        dpi=page.dpi or float(settings.render_dpi),
                        image_path=page.image_path,
                        thumbnail_path=page.thumb_path,
                        scale={"text": page.scale_text} if page.scale_text else None,
                        text_source=source,
                        texts=texts,
                        categories=categories,
                        entities=ctx_entities,
                        references=ctx_refs,
                        status=status,
                        error=page.ocr_error,
                        metadata={
                            "trade": "roofing",
                            "extractor_version": ROOF_EXTRACTOR_VERSION,
                            "detected_page_type": cls_row.detected_page_type if cls_row else "Other / Unknown",
                            "review_status": cls_row.review_status if cls_row else "needs_review",
                            "revision_identifier": page.revision_identifier or doc.revision_label,
                            "roof_system": page.roof_system,
                            "is_superseded": page.is_superseded,
                            "superseded_by_page_id": page.superseded_by_page_id,
                        },
                    )
                    context.commit()
                    indexed_pages += 1

        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if doc:
                doc.status = "ready"
                doc.context_index_started_at = None
                doc.context_index_error = None
            j = db.get(RoofProcessingJob, job_id)
            if j:
                complete_job(db, j, result={"indexed_pages": indexed_pages})
            db.commit()
        return True
    except SoftTimeLimitExceeded as exc:
        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if doc:
                doc.context_index_started_at = None
                doc.context_index_error = f"Context indexing timed out: {exc}"
            j = db.get(RoofProcessingJob, job_id)
            if j:
                fail_job(db, j, f"Context indexing timed out: {exc}")
            db.commit()
        return False
    except Exception as exc:
        log.exception("Roofing context indexing failed for %s", document_id)
        with SessionLocal() as db:
            doc = db.get(RoofDocument, document_id)
            if doc:
                doc.context_index_started_at = None
                doc.context_index_error = str(exc)[:2000]
            j = db.get(RoofProcessingJob, job_id)
            if j:
                fail_job(db, j, str(exc))
            db.commit()
        raise


# ---------------------------------------------------------------------------
# Processing gate & summary helpers for Roofing Workspace
# ---------------------------------------------------------------------------

_STEP_DEFS = (
    ("render", "roofing.process_document", "Rendering PDF pages"),
    ("extract_context", "roofing.extract_roofing_context", "OCR & roofing context extraction"),
    ("classify", "roofing.classify_pages", "Roofing document classification"),
    ("extract_references", "roofing.extract_assembly_references", "Cross-sheet & assembly references"),
    ("index", "roofing.index_documents", "Indexing Roofing context DB"),
)


def _step_from_jobs(
    jobs: Iterable[RoofProcessingJob],
    doc: RoofDocument,
    key: str,
    task_name: str,
    label: str,
) -> dict:
    matching = [j for j in jobs if j.task_name == task_name]
    if not matching:
        if key == "render" and doc.status in ("rendered", "processing", "ready"):
            return {"key": key, "label": label, "state": "done", "message": "Rendered PDF pages"}
        if doc.status == "failed" and key == "render":
            return {"key": key, "label": label, "state": "failed", "message": doc.error or "Rendering failed"}
        if key == "index" and not settings.context_database_url and doc.status == "ready":
            return {"key": key, "label": label, "state": "done", "message": "Context DB optional/disabled"}
        return {"key": key, "label": label, "state": "waiting", "message": "Queued"}
    latest = max(matching, key=lambda j: (j.created_at or _now(), j.id))
    state_map = {
        "completed": "done",
        "done": "done",
        "running": "running",
        "retrying": "running",
        "queued": "waiting",
        "failed": "failed",
    }
    state = state_map.get(latest.status, "waiting")
    if latest.error:
        msg = latest.error
    elif state == "done":
        msg = "Completed"
    elif state == "running":
        msg = "In progress"
    else:
        msg = "Queued"
    return {"key": key, "label": label, "state": state, "message": msg}


def roof_processing_state(db: Session, doc: RoofDocument) -> dict:
    """Summarize step-by-step status for one Roofing PDF."""
    jobs = (
        db.query(RoofProcessingJob)
        .filter(RoofProcessingJob.document_id == doc.id)
        .order_by(RoofProcessingJob.created_at.desc())
        .all()
    )
    steps = [_step_from_jobs(jobs, doc, key, task_name, label) for key, task_name, label in _STEP_DEFS]
    failed = any(s["state"] == "failed" for s in steps) or doc.status == "failed"
    all_done = doc.status == "ready" and all(s["state"] == "done" for s in steps)
    return {
        "document_id": doc.id,
        "filename": doc.filename,
        "status": "failed" if failed else "ready" if all_done else doc.status,
        "page_count": doc.page_count or 0,
        "processing_done": all_done,
        "error": doc.error or next((s["message"] for s in steps if s["state"] == "failed"), None),
        "steps": steps,
    }


def project_roof_processing_state(db: Session, project_id: str) -> dict:
    docs = (
        db.query(RoofDocument)
        .filter(RoofDocument.project_id == project_id, RoofDocument.archived_at.is_(None))
        .order_by(RoofDocument.created_at.desc())
        .all()
    )
    items = [roof_processing_state(db, doc) for doc in docs]
    return {
        "processing_done": all(item["processing_done"] for item in items),
        "documents": items,
    }
