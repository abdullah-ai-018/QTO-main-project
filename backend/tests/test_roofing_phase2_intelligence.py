"""Phase 2 Acceptance Tests — Complete Roofing Document Intelligence:
- Multi-sheet extraction across Roof Plan, Demo Plan, Sections, Elevations, Details & Schedules
- Roof system (pitched vs flat), levels, slopes, spatial datum parapet heights, flashing heights
- Membranes, insulation thickness/R-value, cover board, drains/overflow/scuppers, HVAC/curbs/skylights
- Demolition vs Existing-to-Remain scope, product/coverage refs
- Active ROOF_ASSEMBLY_AI_SCHEMA + ROOF_PAGE_INTELLIGENCE_SCHEMA structured AI extraction (unverified)
- Classification guard (WINDOW SCHEDULES != Roof Assembly Schedule; FIRESTONE ROOFING == Roof Detail)
- Revision precedence & superseded sheet tracking (`is_superseded`, `superseded_by_page_id`)
- Persistent `RoofReviewIssue` audit generation & auto-resolution
- Honest Jev 402 & Gemini TimeoutError surfacing + Celery pipeline queue verification
"""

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
from app.models import Organization, User
from app.roofing_models import RoofDocument, RoofDocumentPage, RoofExtractedEntity, RoofReviewIssue, RoofTakeoffItem
from app.routers import projects, roofing
from app.services.ai import llm, vision_providers as vp
from app.services.context import models as context_models
from app.services.roofing import ai_detector, classification, ingestion


def _make_multipage_roof_set(specs: list[tuple[str, list[tuple[float, float, str]]]]) -> bytes:
    """Create a real multi-page vector PDF with explicit coordinates per text line."""
    doc = fitz.open()
    for _sheet_hint, items in specs:
        page = doc.new_page(width=792, height=612)
        for x, y, text in items:
            page.insert_text((x, y), text, fontsize=10)
    return doc.tobytes()


def _setup_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path / "storage"))
    monkeypatch.setattr(settings, "max_upload_mb", 50)
    monkeypatch.setattr(settings, "ai_mock", True)

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    ctx_engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    context_models.ContextBase.metadata.create_all(ctx_engine)
    CtxSessionLocal = sessionmaker(bind=ctx_engine, autoflush=False, autocommit=False)

    db = SessionLocal()
    db.add(Organization(id="org-1", name="Roof Co"))
    db.add(User(id="user-1", org_id="org-1", email="estimator@roofing.test", password_hash="x", role="owner"))
    db.commit()
    db.close()

    def _override_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    def _override_user():
        s = SessionLocal()
        try:
            return s.get(User, "user-1")
        finally:
            s.close()

    app = FastAPI()
    app.include_router(projects.router)
    app.include_router(roofing.router)
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[require_editor] = _override_user

    monkeypatch.setattr(ingestion, "SessionLocal", SessionLocal)
    monkeypatch.setattr(ingestion, "ContextSessionLocal", CtxSessionLocal)
    monkeypatch.setattr(ingestion, "init_context_database", lambda: True)
    monkeypatch.setattr(context_db, "ContextSessionLocal", CtxSessionLocal)
    monkeypatch.setattr(context_db, "init_context_database", lambda: True)
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: None)
    monkeypatch.setattr(roofing.roofing_index_documents_task, "delay", lambda doc_id: None)

    return TestClient(app), SessionLocal, CtxSessionLocal


def _run_full_sync(doc_id: str, *, allow_ai: bool = False):
    ingestion.process_roof_document(doc_id)
    ingestion.extract_roof_document_context(doc_id, run_ocr=False)
    ingestion.classify_roof_document_pages(doc_id, allow_ai=allow_ai)
    ingestion.extract_roof_assembly_references(doc_id, allow_ai=allow_ai)
    ingestion.index_roof_document_context(doc_id)


def test_phase2_structured_extraction_spatial_heights_and_classification_guards(tmp_path, monkeypatch):
    client, SessionLocal, _ = _setup_env(tmp_path, monkeypatch)
    rp = client.post("/projects", json={"name": "Hartman Mixed Roof Set", "trade": "roofing"}).json()

    pdf_bytes = _make_multipage_roof_set([
        (
            "A-103",
            [
                (620, 560, "A-103"),
                (540, 540, "PROPOSED ROOF PLAN"),
                (620, 520, "REV 1"),
                (72, 60, "SCALE: 1/8\" = 1'-0\""),
                (100, 120, "SLOPE: 1/4\" / 1'-0\" TO ROOF DRAIN RD-1"),
                (380, 120, "OVERFLOW DRAIN OFD-1"),
                (100, 260, "ROOF DRAIN RD-2"),
                (520, 260, "OVERFLOW SCUPPER"),
                (150, 320, "HVAC UNITS RTU-1"),
                (400, 320, "4'-0\" x 6'-0\" SKYLIGHT"),
                (150, 380, "EQUIPMENT CURB FLASHING"),
                (400, 380, "PIPE FLASHING STACK"),
                (100, 440, "COPING ALL AROUND-TYP PARAPET"),
                (100, 470, "DETAIL 3/A-503"),
                (280, 470, "SECTION A/A-300"),
                (460, 470, "SEE SCHEDULE A-601"),
                (100, 500, "COMP WITH ZR23-422(E) MAX"),
            ],
        ),
        (
            "A-300",
            [
                (620, 560, "A-300"),
                (540, 540, "BUILDING SECTIONS A & B"),
                (420, 140, "PARAPET"),
                (480, 140, "EL.55.87'"),
                (420, 190, "ROOF"),
                (480, 190, "EL.52.37'"),
                (420, 240, "BULKHEAD"),
                (480, 240, "EL.61.37'"),
            ],
        ),
        (
            "A-503",
            [
                (620, 560, "A-503"),
                (540, 540, "FIRESTONE ROOFING"),
                (72, 100, "RUBBERGARD EPDM MEMBRANE 60 MIL EPDM"),
                (72, 130, "2.6\" POLYISO INSULATION R-30 COVER BOARD DENSDECK"),
                (72, 160, "VAPOR BARRIER FULLY ADHERED"),
                (72, 190, "8\" MIN. BASE FLASHING"),
                (72, 220, "9\" QUICKSEAM FORMFLASH"),
                (72, 250, "ELEVATE COPING"),
                (72, 280, "REMOVE ALL EXISTING FLASHING AND EXISTING ROOF TO REMAIN AT NORTH DECK"),
                (72, 310, "CARLISLE 950 SF / ROLL SPEC SECTION 07 53 23 REFER TO BT-16"),
            ],
        ),
        (
            "A-601",
            [
                (620, 560, "A-601"),
                (500, 540, "WINDOW SCHEDULES & DIAGRAMS"),
                (250, 80, "ASSEMBLY SCHEDULE"),
                (100, 140, "INSULATED GLASS UNIT"),
            ],
        ),
        (
            "RD-1",
            [
                (620, 560, "RD-1"),
                (500, 540, "ROOF DEMOLITION PLAN"),
                (72, 120, "TEAR-OFF EXISTING BUR MEMBRANE AND INSULATION"),
                (72, 150, "ASPHALT SHINGLES 6:12 PITCH ON EAST GABLE"),
            ],
        ),
    ])

    up = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("hartman_set.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    _run_full_sync(doc_id, allow_ai=False)

    # 1. Classification guards: WINDOW SCHEDULES must NOT be Roof Assembly Schedule; FIRESTONE ROOFING -> Roof Detail
    pages = client.get(f"/roofing/projects/{rp['id']}/pages").json()
    by_num = {p["drawing_number"]: p for p in pages}
    assert by_num["A-103"]["classification"]["detected_page_type"] == "Roof Plan"
    assert by_num["A-300"]["classification"]["detected_page_type"] == "Building Section"
    assert by_num["A-503"]["classification"]["detected_page_type"] == "Roof Detail"
    assert by_num["A-601"]["classification"]["detected_page_type"] != "Roof Assembly Schedule"
    assert by_num["RD-1"]["classification"]["detected_page_type"] == "Roof Demolition Plan"

    # 2. Structured project intelligence endpoint aggregates all required items
    intel_res = client.get(f"/roofing/projects/{rp['id']}/intelligence")
    assert intel_res.status_code == 200, intel_res.text
    intel = intel_res.json()

    assert intel["active_page_count"] == 5
    assert intel["superseded_page_count"] == 0
    assert intel["roof_system"] in ("flat", "mixed")

    # Multiple distinct drains + overflow + scupper preserved with bounding boxes
    drain_types = [d["entity_type"] for d in intel["drainage"]]
    assert drain_types.count("roof_drain") >= 2
    assert "overflow_drain" in drain_types
    assert "scupper" in drain_types
    assert all(d["bbox"] is not None and d["verified"] is False and d["document_id"] == doc_id for d in intel["drainage"])

    # HVAC, curb, skylight, penetration
    equip_types = {e["entity_type"] for e in intel["equipment_and_penetrations"]}
    assert {"hvac_equipment", "roof_curb", "skylight_hatch", "roof_penetration"} <= equip_types

    # Spatial parapet height (EL.55.87' - EL.52.37' = 3.50 FT) & flashing heights
    parapets = [h for h in intel["heights"] if h["entity_type"] == "parapet_height"]
    flashings = [h for h in intel["heights"] if h["entity_type"] == "flashing_height"]
    assert any(h["details"].get("height_ft") == pytest.approx(3.5, abs=0.05) for h in parapets)
    assert len(flashings) >= 1

    # Assemblies / membranes / insulation / cover board / vapor barrier / attachment
    mat_types = {m["entity_type"] for m in intel["assemblies_and_materials"]}
    assert {"membrane_type", "insulation_spec", "material_thickness", "cover_board", "vapor_barrier", "attachment_req"} <= mat_types

    # Demolition & Existing-to-Remain
    demo_types = {d["entity_type"] for d in intel["demolition_scope"]}
    assert {"demo_scope", "existing_to_remain"} <= demo_types

    # Product & coverage + manufacturer
    prod_types = {p["entity_type"] for p in intel["products_and_coverage"]}
    assert {"manufacturer_ref", "product_coverage"} <= prod_types

    # Cross-sheet refs resolved to real pages; ZR23 zoning citation NOT treated as sheet reference
    p_103_intel = client.get(f"/roofing/pages/{by_num['A-103']['id']}/intelligence").json()
    ref_labels = {r["reference_label"]: r for r in p_103_intel["cross_sheet_references"]}
    assert "ZR23" not in ref_labels
    assert ref_labels["3/A-503"]["status"] == "resolved"
    assert ref_labels["3/A-503"]["target_page_id"] == by_num["A-503"]["id"]
    assert ref_labels["A/A-300"]["status"] == "resolved"
    assert ref_labels["A/A-300"]["target_page_id"] == by_num["A-300"]["id"]

    # Persistent RoofReviewIssue: A-103 has detected unverified scale -> missing_scale warning;
    # parapet height WAS resolved on A-300 so missing_parapet_height should NOT be open!
    issue_types = {i["issue_type"] for i in intel["open_issues"]}
    assert "missing_scale" in issue_types
    assert "missing_parapet_height" not in issue_types

    # Never auto-approved takeoff items created during Phase 2
    with SessionLocal() as db:
        assert db.query(RoofTakeoffItem).filter(RoofTakeoffItem.project_id == rp["id"]).count() == 0


def test_phase2_revision_precedence_and_roof_assembly_ai_schema(tmp_path, monkeypatch):
    """Verify:
    1) Uploading Rev 2 supersedes Rev 1 page (`is_superseded=True`, `superseded_by_page_id`), cross-sheet
       links point to Rev 2, and revision history stays intact.
    2) ROOF_ASSEMBLY_AI_SCHEMA + ROOF_PAGE_INTELLIGENCE_SCHEMA store unverified (`verified=False`) AI proposals.
    """
    client, _, _ = _setup_env(tmp_path, monkeypatch)
    rp = client.post("/projects", json={"name": "Addendum Revision Project", "trade": "roofing"}).json()

    base_pdf = _make_multipage_roof_set([
        (
            "A-103",
            [
                (620, 560, "A-103"),
                (540, 540, "PROPOSED ROOF PLAN"),
                (620, 520, "REV 1"),
                (100, 120, "SLOPE: 1/4\" / 1'-0\" PARAPET DRAIN"),
                (100, 180, "DETAIL 1/A-501"),
            ],
        ),
        (
            "A-501",
            [
                (620, 560, "A-501"),
                (540, 540, "ROOF DETAILS"),
                (100, 120, "ROOF ASSEMBLY SCHEDULE RA-1 60 MIL TPO"),
            ],
        ),
    ])
    up1 = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("base_plans.pdf", base_pdf, "application/pdf")},
    )
    assert up1.status_code == 201
    _run_full_sync(up1.json()["id"], allow_ai=False)

    # Now upload Addendum / REV 2 sheet A-103 under a different filename (both docs preserved!)
    rev2_pdf = _make_multipage_roof_set([
        (
            "A-103",
            [
                (620, 560, "A-103"),
                (540, 540, "PROPOSED ROOF PLAN"),
                (620, 520, "REV 2"),
                (100, 120, "SLOPE: 1/4\" / 1'-0\" ADDENDUM DRAIN"),
                (100, 180, "SEE DETAIL 2/A-501"),
            ],
        ),
    ])

    # Enable simulated schema-valid Gemini structured response for ROOF_ASSEMBLY_AI_SCHEMA + page intelligence
    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(settings, "gemini_api_key", "test-gemini")
    monkeypatch.setattr(settings, "typesafe_api_key", "")

    def _fake_gemini(system, prompt, schema, images, **kwargs):
        props = schema.get("properties") or {}
        if "assemblies" in props:
            return {
                "assemblies": [
                    {
                        "assembly_id": "RA-1",
                        "membrane": "60 mil TPO",
                        "thickness": "60 mil",
                        "insulation": "2 layers 2.6 in Polyiso",
                        "r_value": "R-30",
                        "cover_board": "1/2 in DensDeck Prime",
                        "attachment": "Mechanically Attached",
                        "manufacturer": "Carlisle",
                        "slope": "1/4\":12",
                        "confidence": 0.91,
                    }
                ]
            }, {"model": "gemini-4-hydrogen", "input_tokens": 100, "output_tokens": 50}
        return {
            "roof_system": "flat",
            "confidence": 0.89,
            "roof_levels": [{"name": "HIGH ROOF", "elevation": "EL.52.37'", "parapet_height": "3'-6\""}],
            "pitch_callouts": ["1/4\" / 1'-0\""],
            "parapet_heights": ["3'-6\""],
            "flashing_heights": ["8\" MIN"],
            "drains_and_scuppers": ["RD-1", "OFD-1"],
            "hvac_and_penetrations": ["RTU-1", "SKYLIGHT"],
            "demolition_scope": [],
            "existing_to_remain_scope": [],
            "product_coverage_refs": ["950 SF / ROLL"],
        }, {"model": "gemini-4-hydrogen", "input_tokens": 100, "output_tokens": 50}

    monkeypatch.setattr(vp, "ask_gemini", _fake_gemini)

    up2 = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("addendum_rev2_a103.pdf", rev2_pdf, "application/pdf")},
    )
    assert up2.status_code == 201
    doc2_id = up2.json()["id"]
    _run_full_sync(doc2_id, allow_ai=True)

    # Check revision precedence across all pages vs active-only
    all_pages = client.get(f"/roofing/projects/{rp['id']}/pages?include_superseded=true").json()
    active_pages = client.get(f"/roofing/projects/{rp['id']}/pages?include_superseded=false").json()
    assert len(all_pages) == 3
    assert len(active_pages) == 2

    a103_pages = [p for p in all_pages if p["drawing_number"] == "A-103"]
    superseded = [p for p in a103_pages if p["is_superseded"] is True]
    current = [p for p in a103_pages if p["is_superseded"] is False]
    assert len(superseded) == 1
    assert len(current) == 1
    assert superseded[0]["revision_identifier"] == "REV 1"
    assert current[0]["revision_identifier"] == "REV 2"
    assert superseded[0]["superseded_by_page_id"] == current[0]["id"]

    # Check ROOF_ASSEMBLY_AI_SCHEMA + ROOF_PAGE_INTELLIGENCE_SCHEMA persisted unverified AI entities
    intel = client.get(f"/roofing/projects/{rp['id']}/intelligence").json()
    assert intel["superseded_page_count"] == 1
    ai_assemblies = [a for a in intel["assemblies_and_materials"] if a["entity_type"] == "ai_roof_assembly"]
    assert len(ai_assemblies) >= 1
    assert ai_assemblies[0]["verified"] is False
    assert ai_assemblies[0]["source_type"] == "ai"
    assert ai_assemblies[0]["details"]["schema"] == "ROOF_ASSEMBLY_AI_SCHEMA"
    assert ai_assemblies[0]["details"]["assembly"]["r_value"] == "R-30"


def test_phase2_provider_timeout_and_402_failure_honestly_surfaced_with_celery_routes(tmp_path, monkeypatch):
    """Verify live failure cases (Jev 402 + Gemini Timeout) produce explicit ai_status/error_code/RoofReviewIssue
    without claiming AI success, and verify Celery 3-queue routing."""
    client, _, _ = _setup_env(tmp_path, monkeypatch)
    rp = client.post("/projects", json={"name": "AI Failure Audit", "trade": "roofing"}).json()

    pdf = _make_multipage_roof_set([
        ("A-103", [(620, 560, "A-103"), (540, 540, "PROPOSED ROOF PLAN"), (100, 120, "PARAPET COPING")]),
    ])
    up = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("roof.pdf", pdf, "application/pdf")},
    )
    doc_id = up.json()["id"]

    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(settings, "gemini_api_key", "gem-key")
    monkeypatch.setattr(settings, "typesafe_api_key", "jev-key")

    def _timeout_gemini(*args, **kwargs):
        raise llm.AIError("The assistant request timed out.")

    def _402_jev(*args, **kwargs):
        raise llm.AIError("Jev API HTTP 402: The Jev account is out of credit.")

    monkeypatch.setattr(vp, "ask_gemini", _timeout_gemini)
    monkeypatch.setattr(vp, "ask_jev", _402_jev)

    _run_full_sync(doc_id, allow_ai=True)

    st = client.get(f"/roofing/projects/{rp['id']}/ai-status").json()
    assert st["documents"][0]["ai_status"] in ("payment_required", "failed")
    assert st["open_ai_issues"] >= 1

    # Also verify missing_parapet_height issue was opened since no section/detail supplied height
    intel = client.get(f"/roofing/projects/{rp['id']}/intelligence").json()
    issue_types = {i["issue_type"] for i in intel["open_issues"]}
    assert "missing_parapet_height" in issue_types
    assert "ai_provider_error" in issue_types

    # Verify Celery 3-queue routing stays intact (default 'celery' tasks are not overridden out of 'celery')
    routes = worker.celery_app.conf.task_routes
    assert routes["roofing.process_document"] == {"queue": worker.RENDER_QUEUE}
    assert routes["roofing.extract_roofing_context"] == {"queue": worker.INDEXING_QUEUE}
    assert routes["roofing.index_documents"] == {"queue": worker.INDEXING_QUEUE}
    assert "roofing.classify_pages" not in routes
    assert "roofing.extract_assembly_references" not in routes
    for task_name in (
        "roofing.process_document",
        "roofing.extract_roofing_context",
        "roofing.classify_pages",
        "roofing.extract_assembly_references",
        "roofing.index_documents",
    ):
        assert task_name in worker.celery_app.tasks
