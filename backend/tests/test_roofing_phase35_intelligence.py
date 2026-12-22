"""Phase 3.5 Acceptance Tests — Advanced Roofing Intelligence Enhancement:
- Spatial nearby text extraction & cross-sheet context injection into Jev / Gemini
- Marking interpretation endpoint (non-mutating, cross-sheet parapet linking, nearby bbox evidence)
- Honest Jev 402 & timeout failure surfacing + Gemini fallback
- Validation checks (unlinked_detail, conflicting datum elevations, ambiguous_component, unsupported_assumption)
- Proposed assemblies synthesis from extracted material entities (verified=False)
- End-to-end marking -> interpret -> confirm -> recalculate -> approve -> lock QTO flow
"""

from __future__ import annotations

import fitz
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import Organization, User
from app.roofing_models import RoofReviewIssue, RoofTakeoffItem
from app.routers import projects, roofing
from app.services.ai import llm, vision_providers as vp
from app.services.context import models as context_models
from app.services.roofing import ai_detector, ingestion


def _make_multipage_roof_pdf() -> bytes:
    doc = fitz.open()
    # Page 1: Roof plan with nearby callouts & an unlinked detail reference to A-502
    p1 = doc.new_page(width=792, height=612)
    p1.insert_text((60, 60), "A-103 PROPOSED ROOF PLAN", fontsize=12)
    p1.insert_text((60, 82), "SCALE: 1/8\" = 1'-0\"", fontsize=10)
    p1.insert_text((180, 180), "COPING ALL AROUND AT PARAPET WALL - SEE DETAIL 1/A-502", fontsize=9)
    p1.insert_text((420, 260), "60 MIL TPO MEMBRANE OVER R-30 POLYISO INSULATION AND 1/2\" COVER BOARD", fontsize=9)
    p1.insert_text((260, 380), "OVERFLOW DRAIN (OD-1)", fontsize=9)
    p1.insert_text((500, 400), "NEW 4'-0\" X 6'-0\" SKYLIGHT CURB", fontsize=9)
    p1.insert_text((140, 480), "MAIN ROOF EL. +24.0' SECTION SEE A-300", fontsize=9)

    # Page 2: Building section with parapet height and conflicting MAIN ROOF datum
    p2 = doc.new_page(width=792, height=612)
    p2.insert_text((60, 60), "A-300 BUILDING SECTIONS A & B", fontsize=12)
    p2.insert_text((60, 82), "SCALE: 1/4\" = 1'-0\"", fontsize=10)
    p2.insert_text((150, 200), "PARAPET HEIGHT 3'-6\" ABOVE ROOF DECK", fontsize=10)
    p2.insert_text((150, 240), "MAIN ROOF EL. +28.5' T.O. DECK", fontsize=10)
    p2.insert_text((150, 280), "VAPOR BARRIER OVER METAL DECK", fontsize=9)
    return doc.tobytes()


def _setup_env(tmp_path, monkeypatch, *, ai_mock: bool = True):
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path / "storage"))
    monkeypatch.setattr(settings, "max_upload_mb", 50)
    monkeypatch.setattr(settings, "ai_mock", ai_mock)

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
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: None)
    monkeypatch.setattr(roofing.roofing_index_documents_task, "delay", lambda doc_id: None)

    return TestClient(app), SessionLocal


def _ingest_multipage(client):
    rp = client.post("/projects", json={"name": "Phase 3.5 Roof", "trade": "roofing"}).json()
    up = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("roof35.pdf", _make_multipage_roof_pdf(), "application/pdf")},
    ).json()
    ingestion.process_roof_document(up["id"])
    ingestion.extract_roof_document_context(up["id"], run_ocr=False)
    ingestion.classify_roof_document_pages(up["id"], allow_ai=False)
    ingestion.extract_roof_assembly_references(up["id"], allow_ai=False)
    pages = client.get(f"/roofing/projects/{rp['id']}/pages").json()
    for p in pages:
        client.patch(
            f"/roofing/pages/{p['id']}",
            json={"pixels_per_foot": 10.0, "scale_verified": True, "scale_source": "calibrated"},
        )
    return rp["id"], pages


def test_marking_interpretation_non_mutating_and_cross_sheet_parapet(tmp_path, monkeypatch):
    client, SessionLocal = _setup_env(tmp_path, monkeypatch, ai_mock=True)
    pid, pages = _ingest_multipage(client)
    plan_id = pages[0]["id"]
    scale = pages[0]["dpi"] / 72.0

    conds = client.get(f"/roofing/projects/{pid}/conditions").json()
    lin_cond = next(c for c in conds if c["kind"] == "linear")
    cnt_cond = next(c for c in conds if c["kind"] == "count")

    # Draw a parapet perimeter line in rendered pixel coords near "COPING ALL AROUND AT PARAPET WALL"
    parapet_pts = [[185 * scale, 180 * scale], [350 * scale, 180 * scale]]
    parapet_item = client.post(
        f"/roofing/pages/{plan_id}/items",
        json={"condition_id": lin_cond["id"], "points": parapet_pts},
    ).json()
    assert parapet_item["edge_role"] == lin_cond["edge_role"]

    # Interpret marking — proposes Parapet, extracts cross-sheet 3.5 ft height from A-300,
    # includes nearby bbox evidence, and NEVER silently mutates the saved item.
    interp = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={
            "kind": "linear",
            "tool": "segment",
            "points": parapet_pts,
            "item_id": parapet_item["id"],
            "condition_id": lin_cond["id"],
        },
    )
    assert interp.status_code == 200, interp.text
    body = interp.json()
    assert body["component"] == "Parapet"
    assert body["edge_role"] == "parapet"
    assert body["suggested_parapet_height_ft"] == 3.5
    assert "parapet" in body["cross_sheet_evidence"].lower()
    assert len(body["nearby_evidence"]) >= 1

    # Confirm original DB record was NOT silently mutated
    with SessionLocal() as db:
        saved = db.get(RoofTakeoffItem, parapet_item["id"])
        assert saved.parapet_height_ft is None

    # Interpret a count near "OVERFLOW DRAIN (OD-1)"
    drain_pts = [[280 * scale, 380 * scale]]
    drain_item = client.post(
        f"/roofing/pages/{plan_id}/items",
        json={"condition_id": cnt_cond["id"], "points": drain_pts},
    ).json()
    drain_interp = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={"kind": "count", "tool": "count", "points": drain_pts, "item_id": drain_item["id"]},
    ).json()
    assert drain_interp["component"] in ("Overflow Drain", "Drain")

    # Ambiguous marking far from any label sets requires_confirmation=True
    ambig = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={"kind": "linear", "tool": "linear", "points": [[5 * scale, 600 * scale], [25 * scale, 600 * scale]]},
    ).json()
    assert ambig["requires_confirmation"] is True


def test_jev_cross_sheet_context_gemini_fallback_and_honest_402_failure(tmp_path, monkeypatch):
    client, SessionLocal = _setup_env(tmp_path, monkeypatch, ai_mock=False)
    pid, pages = _ingest_multipage(client)
    plan_id = pages[0]["id"]
    scale = pages[0]["dpi"] / 72.0

    monkeypatch.setattr(ai_detector, "jev_configured", lambda: True)
    monkeypatch.setattr(ai_detector, "gemini_configured", lambda: True)

    # Case A: Live Jev succeeds with cross-sheet prompt check
    captured_prompts: list[str] = []

    def fake_jev_ok(prompt, questions, png):
        captured_prompts.append(prompt)
        return (
            {
                "component": {"choice": "Skylight / Hatch", "confidence": 0.94},
                "scope": {"choice": "new", "confidence": 0.95},
            },
            {"model": "jev-test"},
        )

    monkeypatch.setattr(vp, "ask_jev", fake_jev_ok)
    monkeypatch.setattr(vp, "ask_gemini", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Gemini should not run when Jev succeeds")))

    res_ok = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={"kind": "count", "tool": "count", "points": [[510 * scale, 400 * scale]]},
    )
    assert res_ok.status_code == 200
    d_ok = res_ok.json()
    assert d_ok["ai_status"] == "ready"
    assert d_ok["detection_source"] == "jev+context"
    assert d_ok["component"] == "Skylight / Hatch"
    assert captured_prompts and "Related Sections/Details/Context:" in captured_prompts[0]
    assert "parapet" in captured_prompts[0].lower()

    # Case B: Jev returns HTTP 402 -> Gemini unavailable -> honest payment_required + ReviewIssue
    def fake_jev_402(*a, **k):
        raise llm.AIError("HTTP 402 Payment Required: The Jev account is out of credit")

    def fake_gemini_down(*a, **k):
        raise llm.AIError("GEMINI_API_KEY not configured")

    monkeypatch.setattr(vp, "ask_jev", fake_jev_402)
    monkeypatch.setattr(vp, "ask_gemini", fake_gemini_down)

    res_402 = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={"kind": "count", "tool": "count", "points": [[280 * scale, 380 * scale]]},
    )
    assert res_402.status_code == 200
    d_402 = res_402.json()
    assert d_402["ai_error_code"] is not None
    assert d_402["requires_confirmation"] is True
    assert d_402["detection_source"].startswith("rules_fallback:")

    # Confirm an open AI failure ReviewIssue was persisted
    with SessionLocal() as db:
        ai_issues = (
            db.query(RoofReviewIssue)
            .filter(RoofReviewIssue.project_id == pid, RoofReviewIssue.issue_type == "ai_provider_error")
            .all()
        )
        assert len(ai_issues) >= 1

    # Pure Jev 402 without Gemini fallback reports exact payment_required
    monkeypatch.setattr(ai_detector, "gemini_configured", lambda: False)
    pure_402 = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={"kind": "count", "tool": "count", "points": [[280 * scale, 380 * scale]]},
    ).json()
    assert pure_402["ai_status"] == "payment_required"
    assert pure_402["ai_error_code"] == "jev_payment_required"
    assert pure_402["detection_source"] == "rules_fallback:jev_payment_required"
    assert "402" in (pure_402["ai_error"] or "")

    # Case C: Jev times out -> Gemini succeeds with cross-sheet context
    monkeypatch.setattr(ai_detector, "gemini_configured", lambda: True)

    def fake_jev_timeout(*a, **k):
        raise TimeoutError("Jev request timed out after 90s")

    monkeypatch.setattr(vp, "ask_jev", fake_jev_timeout)
    monkeypatch.setattr(
        vp,
        "ask_gemini",
        lambda system, prompt, schema, images, **kwargs: (
            {
                "component": "Membrane Area",
                "edge_role": None,
                "scope": "new",
                "roof_system": "flat",
                "suggested_pitch": "0:12",
                "suggested_parapet_height_ft": 3.5,
                "confidence": 0.91,
                "reason": "60 mil TPO roof field on A-103.",
            },
            {"model": "gemini-test"},
        ),
    )
    res_gem = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={"kind": "area", "tool": "area", "points": [[200 * scale, 200 * scale], [500 * scale, 200 * scale], [500 * scale, 420 * scale], [200 * scale, 420 * scale]]},
    ).json()
    assert res_gem["detection_source"] == "gemini+context"
    assert res_gem["ai_status"] == "ready"
    assert res_gem["component"] == "Membrane Area"


def test_validation_checks_proposed_assemblies_and_end_to_end_marking_to_qto(tmp_path, monkeypatch):
    client, _ = _setup_env(tmp_path, monkeypatch, ai_mock=True)
    pid, pages = _ingest_multipage(client)
    plan_id = pages[0]["id"]

    # Check intelligence summary: proposed assemblies synthesized (unverified) + validation issues generated
    intel = client.get(f"/roofing/projects/{pid}/intelligence")
    assert intel.status_code == 200, intel.text
    intel_data = intel.json()
    assert len(intel_data["proposed_assemblies"]) >= 1
    assert intel_data["proposed_assemblies"][0]["verified"] is False
    layer_roles = {ly["role"] for asm in intel_data["proposed_assemblies"] for ly in asm["layers"]}
    assert "membrane" in layer_roles

    # Unlinked detail (1/A-502 missing) + conflicting elevation datums (MAIN ROOF 24.0 vs 28.5)
    issues = client.get(f"/roofing/projects/{pid}/issues").json()
    issue_types = {iss["issue_type"] for iss in issues}
    assert "unlinked_detail" in issue_types
    assert "conflicting_info" in issue_types

    # Add a linear hip item -> triggers unsupported_assumption when hip/valley rule is pending_confirmation
    conds = client.get(f"/roofing/projects/{pid}/conditions").json()
    lin_cond = next(c for c in conds if c["kind"] == "linear")
    area_cond = next(c for c in conds if c["kind"] == "area")

    hip_item = client.post(
        f"/roofing/pages/{plan_id}/items",
        json={"condition_id": lin_cond["id"], "points": [[100, 100], [200, 200]], "edge_role": "hip"},
    ).json()

    # Create a real verified assembly + area marking -> interpret -> confirm via PATCH -> recalculate -> approve -> lock
    asm = client.post(
        f"/roofing/projects/{pid}/assemblies",
        json={
            "code": "ROOF-TPO-1",
            "name": "60 mil TPO over R-30 Polyiso",
            "roof_system": "flat",
            "scope": "new",
            "verified": True,
            "layers": [
                {"layer_order": 0, "role": "membrane", "material_name": "60 mil TPO Membrane", "waste_pct_override": 10.0},
                {"layer_order": 1, "role": "insulation", "material_name": "R-30 Polyiso Insulation", "waste_pct_override": 5.0},
            ],
        },
    ).json()

    area_item = client.post(
        f"/roofing/pages/{plan_id}/items",
        json={"condition_id": area_cond["id"], "points": [[100, 100], [300, 100], [300, 300], [100, 300]]},
    ).json()
    assert round(area_item["quantity"], 2) == 400.0

    # Interpret area marking (does not alter item)
    interp = client.post(
        f"/roofing/pages/{plan_id}/interpret-marking",
        json={"kind": "area", "tool": "area", "points": area_item["points"], "item_id": area_item["id"]},
    ).json()
    assert interp["component"] in ("Membrane Area", "Pitched Roof Plane")

    # Estimator confirms assembly & pitch via PATCH
    patched = client.patch(
        f"/roofing/items/{area_item['id']}",
        json={"assembly_id": asm["id"], "pitch": "2:12", "scope": "new"},
    )
    assert patched.status_code == 200
    assert patched.json()["assembly_id"] == asm["id"]

    # Recalculate & verify layered QTO calculation results and validation issues
    recalc = client.post(f"/roofing/projects/{pid}/recalculate")
    assert recalc.status_code == 200, recalc.text

    calcs = client.get(f"/roofing/pages/{plan_id}/calculations").json()
    item_calcs = [c for c in calcs if c["takeoff_item_id"] == area_item["id"]]
    assert len(item_calcs) >= 2
    assert {"ROOF-TPO-1: 60 mil TPO Membrane", "ROOF-TPO-1: R-30 Polyiso Insulation"}.issubset({c["material_name"] for c in item_calcs})

    all_issues = client.get(f"/roofing/projects/{pid}/issues").json()
    assert any(iss["issue_type"] == "unsupported_assumption" and hip_item["id"] in (iss["affected_items"] or []) for iss in all_issues)

    # Approve item -> verify locked against subsequent PATCH
    approved = client.post(f"/roofing/items/{area_item['id']}/approve")
    assert approved.status_code == 200
    assert approved.json()["approval_status"] == "approved"
    assert client.patch(f"/roofing/items/{area_item['id']}", json={"pitch": "6:12"}).status_code == 409
