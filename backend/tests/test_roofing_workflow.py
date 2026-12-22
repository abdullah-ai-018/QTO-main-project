"""End-to-end tests for Roofing Estimator Phase 1: trade isolation, PDF upload, rendering, OCR,
classification, context extraction, cross-sheet refs, manual correction audit trail, Celery routing, and retries."""

from __future__ import annotations

import fitz
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import worker
from app.core import context_db
from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import Organization, Project, User
from app.roofing_models import (
    RoofDocument,
    RoofDocumentPage,
    RoofDocumentReference,
    RoofExtractedEntity,
    RoofPageClassification,
    RoofProcessingJob,
)
from app.routers import document_context, files, projects, roofing, sheets
from app.services.context import models as context_models
from app.services.roofing import ai_detector, classification, ingestion, quantities


def _make_roof_pdf_bytes(*, pages: list[tuple[str, list[str]]] | None = None) -> bytes:
    """Create a real multi-page vector PDF in memory with PyMuPDF."""
    doc = fitz.open()
    specs = pages or [
        (
            "A1.01",
            [
                "OVERALL ROOF PLAN",
                "SLOPE: 1/4\" / 1'-0\" TO ROOF DRAIN RD-1",
                "HIGH ROOF EL. 34'-6\" PARAPET SCUPPER 12'-6\"",
                "60 MIL TPO MEMBRANE OVER COVER BOARD AND POLYISO INSULATION",
                "DETAIL 3/A5.01",
                "SEE SCHEDULE A6.01",
                "SKYLIGHT AND FLASHING",
                "REV 2",
            ],
        ),
        (
            "A5.01",
            [
                "ROOF DETAILS",
                "PARAPET FLASHING DETAIL 3/A5.01",
                "CARLISLE 60 MIL TPO MECHANICALLY ATTACHED",
                "R-30 INSULATION AND COVER BOARD VAPOR BARRIER",
                "SPEC SECTION 07 54 23",
                "LINE 6",
                "LINE 7",
                "LINE 8",
            ],
        ),
        (
            "A6.01",
            [
                "ROOF ASSEMBLY SCHEDULE",
                "ROOF ASSEMBLY RA-1: 60 MIL TPO, 1/2 IN COVER BOARD, R-30 POLYISO",
                "FULLY ADHERED VAPOR BARRIER OVER METAL DECK",
                "SPEC SECTION 07 54 23",
                "LINE 5",
                "LINE 6",
                "LINE 7",
                "LINE 8",
            ],
        ),
    ]
    for sheet_no, lines in specs:
        page = doc.new_page(width=612, height=792)
        y = 72
        for line in lines:
            page.insert_text((60, y), line, fontsize=11)
            y += 20
        # Bottom-right title block hint
        page.insert_text((450, 740), sheet_no, fontsize=16)
    data = doc.tobytes()
    doc.close()
    return data


def _setup_env(tmp_path, monkeypatch):
    # Main app SQLite DB
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)

    # Context SQLite DB
    ctx_engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    context_models.ContextBase.metadata.create_all(ctx_engine)
    ctx_sessions = sessionmaker(bind=ctx_engine, expire_on_commit=False)

    monkeypatch.setattr(ingestion, "SessionLocal", sessions)
    monkeypatch.setattr(ingestion, "ContextSessionLocal", ctx_sessions)
    monkeypatch.setattr(ingestion, "init_context_database", lambda: True)
    monkeypatch.setattr(roofing, "ContextSessionLocal", ctx_sessions)
    monkeypatch.setattr(roofing, "init_context_database", lambda: True)
    monkeypatch.setattr(context_db, "ContextSessionLocal", ctx_sessions)
    monkeypatch.setattr(context_db, "init_context_database", lambda: True)
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path / "storage"))
    monkeypatch.setattr(settings, "context_database_url", "sqlite://")
    monkeypatch.setattr(settings, "ai_mock", True)

    with sessions() as db:
        db.add(Organization(id="org-1", name="Test Org"))
        db.add(User(id="user-1", org_id="org-1", email="estimator@roofing.test", name="Estimator", role="admin"))
        db.commit()

    user = User(id="user-1", org_id="org-1", email="estimator@roofing.test", name="Estimator", role="admin")

    app = FastAPI()
    app.include_router(projects.router)
    app.include_router(files.router)
    app.include_router(sheets.router)
    app.include_router(document_context.router)
    app.include_router(roofing.router)

    def _override_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_editor] = lambda: user

    return TestClient(app), sessions, ctx_sessions


def _run_pipeline_sync(document_id: str, *, allow_ocr: bool = True):
    assert ingestion.process_roof_document(document_id) is True
    assert ingestion.extract_roof_document_context(document_id, run_ocr=allow_ocr) is True
    assert ingestion.classify_roof_document_pages(document_id) is True
    assert ingestion.extract_roof_assembly_references(document_id) is True
    assert ingestion.index_roof_document_context(document_id) is True


def test_trade_selection_and_isolation(tmp_path, monkeypatch):
    client, sessions, _ = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: None)
    monkeypatch.setattr(files.process_file_task, "delay", lambda *args, **kwargs: None)

    dry = client.post("/projects", json={"name": "Drywall Office"})
    assert dry.status_code == 201
    assert dry.json()["trade"] == "drywall"
    dry_id = dry.json()["id"]

    # Empty project before any PDF upload/processing can safely assign trade
    assigned = client.patch(f"/projects/{dry_id}", json={"trade": "roofing"})
    assert assigned.status_code == 200
    assert assigned.json()["trade"] == "roofing"
    reverted = client.patch(f"/projects/{dry_id}", json={"trade": "drywall"})
    assert reverted.status_code == 200
    assert reverted.json()["trade"] == "drywall"

    roof = client.post("/projects", json={"name": "Warehouse Re-Roof", "trade": "roofing"})
    assert roof.status_code == 201
    roof_id = roof.json()["id"]
    assert roof.json()["trade"] == "roofing"

    # Drywall endpoints must refuse Roofing projects (including document_context)
    assert client.get(f"/projects/{roof_id}/files").status_code == 409
    assert client.get(f"/projects/{roof_id}/sheets").status_code == 409
    assert client.get(f"/projects/{roof_id}/document-context").status_code == 409
    assert client.get(f"/projects/{roof_id}/document-context/search?q=roof").status_code == 409

    # Roofing endpoints must refuse Drywall projects
    assert client.get(f"/roofing/projects/{dry_id}/documents").status_code == 409
    assert client.get(f"/roofing/projects/{dry_id}/pages").status_code == 409

    # Once documents exist, switching trades is blocked (409 Conflict) in both directions
    pdf_bytes = _make_roof_pdf_bytes()
    assert client.post(
        f"/roofing/projects/{roof_id}/documents",
        files={"file": ("roof.pdf", pdf_bytes, "application/pdf")},
    ).status_code == 201
    assert client.patch(f"/projects/{roof_id}", json={"trade": "drywall"}).status_code == 409
    assert client.get(f"/projects/{roof_id}").json()["trade"] == "roofing"

    assert client.post(
        f"/projects/{dry_id}/files",
        files={"file": ("walls.pdf", pdf_bytes, "application/pdf")},
    ).status_code == 201
    assert client.patch(f"/projects/{dry_id}", json={"trade": "roofing"}).status_code == 409
    assert client.get(f"/projects/{dry_id}").json()["trade"] == "drywall"


def test_upload_validation_duplicate_and_revision(tmp_path, monkeypatch):
    client, _, _ = _setup_env(tmp_path, monkeypatch)
    queued: list[str] = []
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: queued.append(doc_id))

    roof = client.post("/projects", json={"name": "School Roof", "trade": "roofing"}).json()
    pid = roof["id"]

    # Reject non-PDF
    bad_ext = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("notes.txt", b"hello world", "text/plain")},
    )
    assert bad_ext.status_code == 400

    bad_hdr = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("fake.pdf", b"NOT A PDF HEADER", "application/pdf")},
    )
    assert bad_hdr.status_code == 400

    # Valid multi-page upload
    pdf_v1 = _make_roof_pdf_bytes()
    up1 = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("roof-set.pdf", pdf_v1, "application/pdf")},
    )
    assert up1.status_code == 201
    doc1 = up1.json()
    assert doc1["page_count"] == 3
    assert queued == [doc1["id"]]

    _run_pipeline_sync(doc1["id"])

    # Duplicate SHA-256 upload returns existing document without re-queueing
    dup = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("roof-set-copy.pdf", pdf_v1, "application/pdf")},
    )
    assert dup.status_code == 201
    assert dup.json()["id"] == doc1["id"]
    assert dup.json()["restored"] == "already_here"
    assert len(queued) == 1

    # Archive & restore same SHA-256
    assert client.delete(f"/roofing/documents/{doc1['id']}").status_code == 204
    assert client.get(f"/roofing/projects/{pid}/documents").json() == []

    restored = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("roof-set.pdf", pdf_v1, "application/pdf")},
    )
    assert restored.status_code == 201
    assert restored.json()["id"] == doc1["id"]
    assert restored.json()["restored"] == "restored"

    # Revised PDF with ?replaces= archives old copy once processed
    pdf_v2 = _make_roof_pdf_bytes(pages=[("A1.01", ["OVERALL ROOF PLAN REV 3", "TPO MEMBRANE"] * 5)])
    up2 = client.post(
        f"/roofing/projects/{pid}/documents?replaces={doc1['id']}&revision_label=REV+3",
        files={"file": ("roof-set-rev3.pdf", pdf_v2, "application/pdf")},
    )
    assert up2.status_code == 201
    doc2 = up2.json()
    assert doc2["id"] != doc1["id"]
    _run_pipeline_sync(doc2["id"])

    active_docs = client.get(f"/roofing/projects/{pid}/documents").json()
    assert [d["id"] for d in active_docs] == [doc2["id"]]


def test_multipage_intelligence_classification_refs_and_audit(tmp_path, monkeypatch):
    client, _, _ = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: None)
    monkeypatch.setattr(roofing.roofing_index_documents_task, "delay", lambda doc_id: None)

    pid = client.post("/projects", json={"name": "Hospital Roof", "trade": "roofing"}).json()["id"]
    pdf_bytes = _make_roof_pdf_bytes()
    doc_id = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("hospital-roof.pdf", pdf_bytes, "application/pdf")},
    ).json()["id"]

    _run_pipeline_sync(doc_id)

    pages = client.get(f"/roofing/projects/{pid}/pages").json()
    assert len(pages) == 3

    by_num = {p["page_number"]: p for p in pages}
    assert by_num[1]["classification"]["detected_page_type"] == "Roof Plan"
    assert by_num[2]["classification"]["detected_page_type"] == "Roof Detail"
    assert by_num[3]["classification"]["detected_page_type"] == "Roof Assembly Schedule"

    # Thumbnail & full image endpoints serve PNG
    assert client.get(f"/roofing/pages/{by_num[1]['id']}/thumbnail").headers["content-type"] == "image/png"
    assert client.get(f"/roofing/pages/{by_num[1]['id']}/image").headers["content-type"] == "image/png"

    # Entities extracted: geometry, terminology, assembly/spec
    entities = client.get(f"/roofing/projects/{pid}/entities").json()
    categories = {e["category"] for e in entities}
    assert {"geometry", "terminology", "assembly"}.issubset(categories)
    labels = {e["label"] for e in entities}
    assert "TPO" in labels
    assert "Parapet" in labels

    # Cross-sheet reference resolved from Roof Plan (page 1) -> Roof Detail (page 2, A5.01)
    refs = client.get(f"/roofing/projects/{pid}/references").json()
    detail_ref = next(r for r in refs if r["target_drawing_number"] == "A5.01")
    assert detail_ref["reference_type"] == "roof_plan_to_detail"
    assert detail_ref["status"] == "resolved"
    assert detail_ref["target_page_id"] == by_num[2]["id"]

    # Category filter works
    details_only = client.get(f"/roofing/projects/{pid}/pages?filter_group=details").json()
    assert [p["page_number"] for p in details_only] == [2]

    # Context DB search returns Roofing pages
    hits = client.get(f"/roofing/projects/{pid}/context/search?q=Carlisle").json()["hits"]
    assert any(h["page_number"] == 2 for h in hits)

    # Manual classification correction preserves audit trail
    patch = client.patch(
        f"/roofing/pages/{by_num[1]['id']}/classification",
        json={
            "detected_page_type": "Roof Drainage Plan",
            "review_status": "corrected",
            "note": "Primary drain & slope arrows make this a drainage plan",
        },
    )
    assert patch.status_code == 200
    body = patch.json()
    assert body["detected_page_type"] == "Roof Drainage Plan"
    assert body["review_status"] == "corrected"
    assert body["corrected_by"] == "estimator@roofing.test"
    assert len(body["correction_history"]) == 1
    assert body["correction_history"][0]["from_page_type"] == "Roof Plan"
    assert body["correction_history"][0]["to_page_type"] == "Roof Drainage Plan"


def test_uncertain_pages_and_ocr_fallback_and_retries(tmp_path, monkeypatch):
    client, sessions, _ = _setup_env(tmp_path, monkeypatch)
    retried: list[str] = []
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: retried.append(f"proc:{doc_id}"))
    monkeypatch.setattr(roofing.roofing_extract_context_task, "delay", lambda doc_id, **kw: retried.append(f"ctx:{doc_id}"))

    pid = client.post("/projects", json={"name": "Scanned Roof", "trade": "roofing"}).json()["id"]

    # Create a scanned-style page with zero vector text
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.draw_rect(fitz.Rect(50, 50, 500, 700))
    scanned_bytes = doc.tobytes()
    doc.close()

    doc_id = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("scan.pdf", scanned_bytes, "application/pdf")},
    ).json()["id"]

    # Simulate OCR engine returning roofing text lines
    monkeypatch.setattr(ingestion.ocr_service, "ocr_enabled", lambda: True)
    monkeypatch.setattr(
        ingestion.ocr_service,
        "sheet_ocr",
        lambda path, run=True, **kw: [
            {"text": "ROOF PLAN", "box": [100, 100, 300, 130], "score": 0.91},
            {"text": "EPDM BALLASTED ROOF", "box": [100, 150, 350, 180], "score": 0.89},
        ],
    )
    monkeypatch.setattr(ingestion.ocr_service, "last_engine", lambda: "paddle")

    _run_pipeline_sync(doc_id, allow_ocr=True)

    pages = client.get(f"/roofing/projects/{pid}/pages").json()
    assert len(pages) == 1
    assert pages[0]["ocr_status"] == "done"
    assert pages[0]["ocr_engine"] == "paddle"
    # OCR-classified pages are never silently marked verified
    assert pages[0]["classification"]["review_status"] != "verified"

    # Simulate failure & retry API
    with sessions() as db:
        d = db.get(RoofDocument, doc_id)
        d.status = "failed"
        d.error = "Simulated render failure"
        db.commit()

    res = client.post(f"/roofing/documents/{doc_id}/retry")
    assert res.status_code == 202
    assert f"proc:{doc_id}" in retried


def test_roofing_celery_task_routing():
    routes = worker.celery_app.conf.task_routes
    assert routes["roofing.process_document"] == {"queue": worker.RENDER_QUEUE}
    assert routes["roofing.extract_roofing_context"] == {"queue": worker.INDEXING_QUEUE}
    assert routes["roofing.index_documents"] == {"queue": worker.INDEXING_QUEUE}
    assert "roofing.classify_pages" in worker.celery_app.tasks
    assert "roofing.extract_assembly_references" in worker.celery_app.tasks
    assert "roofing.classify_pages" not in routes
    assert "roofing.extract_assembly_references" not in routes


def test_roofing_studio_quantities_pitch_markups_exports_and_jev_ai(tmp_path, monkeypatch):
    client, _, _ = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: None)

    pid = client.post("/projects", json={"name": "Unified Studio Roof", "trade": "roofing"}).json()["id"]
    doc_id = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("roof.pdf", _make_roof_pdf_bytes(), "application/pdf")},
    ).json()["id"]
    _run_pipeline_sync(doc_id)

    pages = client.get(f"/roofing/projects/{pid}/pages").json()
    page_id = pages[0]["id"]

    # Seeded default Roofing conditions
    conds = client.get(f"/roofing/projects/{pid}/conditions").json()
    area_cond = next(c for c in conds if c["kind"] == "area")

    # Set sheet scale (10 px/ft) and default pitch 4:12
    patched_page = client.patch(
        f"/roofing/pages/{page_id}",
        json={"pixels_per_foot": 10.0, "scale_text": "1/10\" = 1'", "scale_source": "manual", "default_pitch": "4:12"},
    )
    assert patched_page.status_code == 200
    assert patched_page.json()["scale_verified"] is True
    assert patched_page.json()["default_pitch"] == "4:12"

    # Draw a 100x100 px rectangle (= 10x10 ft = 100 sq ft flat plan) with 4:12 pitch
    created = client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": area_cond["id"], "points": [[0, 0], [100, 0], [100, 100], [0, 100]], "pitch": "4:12"},
    )
    assert created.status_code == 201
    item = created.json()
    assert item["quantity"] == pytest.approx(100.0)
    assert item["slope_factor"] == pytest.approx(quantities.slope_multiplier("4:12"), rel=1e-4)
    assert item["surface_quantity"] == pytest.approx(100.0 * item["slope_factor"], rel=1e-3)

    # Update pitch to 6:12 and verify slope factor recalculates
    upd = client.patch(f"/roofing/items/{item['id']}", json={"pitch": "6:12"})
    assert upd.status_code == 200
    assert upd.json()["surface_quantity"] > item["surface_quantity"]

    # Duplicate, delete, restore item
    dup = client.post(f"/roofing/items/{item['id']}/duplicate", json={"dx": 10, "dy": 10})
    assert dup.status_code == 201
    assert client.delete(f"/roofing/items/{dup.json()['id']}").status_code == 204
    assert client.post(f"/roofing/items/{dup.json()['id']}/restore").status_code == 200

    # Markups CRUD
    mk = client.post(f"/roofing/pages/{page_id}/markups", json={"kind": "note", "points": [[50, 50]], "text": "Check scupper"})
    assert mk.status_code == 201
    assert client.delete(f"/roofing/markups/{mk.json()['id']}").status_code == 204
    assert client.post(f"/roofing/markups/{mk.json()['id']}/restore").status_code == 200

    # By-sheet summary & CSV / XLSX exports
    summary = client.get(f"/roofing/projects/{pid}/summary/by-sheet").json()
    assert len(summary) == 3
    assert summary[0]["rows"][0]["squares"] > 0
    csv_res = client.get(f"/roofing/projects/{pid}/export.csv")
    assert csv_res.status_code == 200 and "Roofing Squares" in csv_res.text
    xlsx_res = client.get(f"/roofing/projects/{pid}/export.xlsx")
    assert xlsx_res.status_code == 200 and len(xlsx_res.content) > 200

    # Jev AI integration for Roofing page classification & visual element localization
    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(settings, "typesafe_api_key", "test-jev-key")
    monkeypatch.setattr(
        ai_detector.vp,
        "ask_jev",
        lambda state, questions, png=None: (
            {
                "kind": {"choice": "Roof Drainage Plan", "confidence": 0.78},
                "has_assemblies": {"noul": 0.2},
                **{
                    k: {"confidence": 0.85, "box": {"left": 0.1, "top": 0.1, "right": 0.4, "bottom": 0.4}}
                    for k in questions
                    if k.startswith("feature_")
                },
            },
            {"model": "jev-latest", "calls": 1, "input_tokens": 10, "output_tokens": 5},
        ),
    )
    cls_res = classification.classify_roof_page(
        drawing_number="X9",
        extracted_title="",
        lines=[{"text": "TAPERED CRICKET"}],
        image_path=f"{tmp_path}/storage/projects/{pid}/roofing/{doc_id}/page_1.png",
        page_number=1,
    )
    assert cls_res["detection_source"] == "jev"
    assert cls_res["detected_page_type"] == "Roof Drainage Plan"
    assert cls_res["review_status"] == "needs_review"

    det_res = client.post(f"/roofing/pages/{page_id}/detect")
    assert det_res.status_code == 200
    det_body = det_res.json()
    assert det_body["source"] == "jev+rules"
    assert any(e["entity_type"].startswith("jev_") for e in det_body["entities"])
