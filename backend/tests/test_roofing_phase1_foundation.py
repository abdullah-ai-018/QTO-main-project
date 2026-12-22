"""Acceptance tests for Roofing Phase 1 Foundation:
- Configurable [CONFIRM] rules registry (default pending_confirmation, versioned confirmation + audit log)
- Roof levels, products, assemblies & ordered material layers CRUD + trade/org isolation
- Traceable takeoff item calculation snapshots (rule_version, source_refs, formula) + approve/unlock lock
- Review issues lifecycle + immutable audit trail
- Production AI 402 Payment Required / AIError surfacing (classification, detect, /ai-status) without masking
"""

from __future__ import annotations

import fitz
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import context_db
from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import Organization, Project, User
from app.roofing_models import RoofAuditEvent, RoofDocumentPage, RoofReviewIssue
from app.routers import projects, roofing
from app.services.ai import llm, vision_providers as vp
from app.services.context import models as context_models
from app.services.roofing import classification, ingestion
from app.services.roofing.rules import CONFIRM_RULE_DEFINITIONS


def _make_pdf_bytes(*, lines: list[str] | None = None) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=792, height=612)
    text_lines = lines or [
        "A1.01",
        "OVERALL ROOF PLAN",
        "SLOPE: 1/4\" / 1'-0\" TO ROOF DRAIN RD-1",
        "60 MIL TPO MEMBRANE OVER POLYISO INSULATION",
        "PARAPET HEIGHT 2'-6\"",
        "SEE DETAIL 3/A5.01",
    ]
    for i, text in enumerate(text_lines):
        page.insert_text((72, 72 + i * 24), text, fontsize=11)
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
    org1 = Organization(id="org-1", name="Roof Co 1")
    org2 = Organization(id="org-2", name="Other Co 2")
    user1 = User(id="user-1", org_id="org-1", email="estimator@roofing.test", password_hash="x", role="owner")
    user2 = User(id="user-2", org_id="org-2", email="other@other.test", password_hash="x", role="owner")
    db.add_all([org1, org2, user1, user2])
    db.commit()
    db.close()

    active_user = {"id": "user-1", "org_id": "org-1"}

    def _override_db():
        s = SessionLocal()
        try:
            yield s
        finally:
            s.close()

    def _override_user():
        s = SessionLocal()
        try:
            return s.get(User, active_user["id"])
        finally:
            s.close()

    app = FastAPI()
    app.include_router(projects.router)
    app.include_router(roofing.router)
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[require_editor] = _override_user

    monkeypatch.setattr(ingestion, "SessionLocal", SessionLocal)
    monkeypatch.setattr(context_db, "ContextSessionLocal", CtxSessionLocal)
    monkeypatch.setattr(context_db, "init_context_database", lambda: True)
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: None)

    client = TestClient(app)
    return client, SessionLocal, active_user


def test_confirm_rules_start_pending_and_version_on_confirm(tmp_path, monkeypatch):
    client, SessionLocal, active_user = _setup_env(tmp_path, monkeypatch)

    # 1. Company rules auto-seed v1 with ALL [CONFIRM] items pending_confirmation and value=None
    res = client.get("/roofing/rules")
    assert res.status_code == 200, res.text
    profile = res.json()
    assert profile["scope"] == "company"
    assert profile["version"] == 1
    assert profile["is_active"] is True
    assert len(profile["rules"]) == len(CONFIRM_RULE_DEFINITIONS) == 16
    assert profile["pending_confirmation_count"] == 16
    for key, entry in profile["rules"].items():
        assert entry["status"] == "pending_confirmation", key
        assert entry["value"] is None, key

    # 2. Confirm one [CONFIRM] rule -> creates immutable v2, retains v1, lowers pending count to 15
    confirm_res = client.post(
        f"/roofing/rules/{profile['id']}/confirm",
        json={
            "key": "stack_definition_unit",
            "value": "Pipe flashing stack counted per penetration",
            "unit": "EA",
            "note": "Approved by lead estimator",
        },
    )
    assert confirm_res.status_code == 200, confirm_res.text
    v2 = confirm_res.json()
    assert v2["version"] == 2
    assert v2["parent_profile_id"] == profile["id"]
    assert v2["pending_confirmation_count"] == 15
    assert v2["rules"]["stack_definition_unit"]["status"] == "confirmed"
    assert v2["rules"]["stack_definition_unit"]["unit"] == "EA"
    assert v2["rules"]["stack_definition_unit"]["confirmed_by"] == "estimator@roofing.test"
    # Unconfirmed items remain pending_confirmation with value=None
    assert v2["rules"]["rake_board_rule"]["status"] == "pending_confirmation"
    assert v2["rules"]["rake_board_rule"]["value"] is None

    # 3. Unknown rule key rejected with 400
    bad_res = client.put("/roofing/rules", json={"updates": {"nonexistent_rule": {"value": 1}}})
    assert bad_res.status_code == 400

    # 4. Create Roofing & Drywall projects; project rules inherit v2 snapshot and reject Drywall (409)
    rp = client.post("/projects", json={"name": "Flat Roof Spec", "trade": "roofing"}).json()
    dp = client.post("/projects", json={"name": "Drywall Spec", "trade": "drywall"}).json()

    assert client.get(f"/roofing/projects/{dp['id']}/rules").status_code == 409

    proj_rules = client.get(f"/roofing/projects/{rp['id']}/rules")
    assert proj_rules.status_code == 200
    pr = proj_rules.json()
    assert pr["scope"] == "company"
    assert pr["version"] == 2

    # 5. Project-level override creates scope='project' v1 without mutating company profile
    override = client.put(
        f"/roofing/projects/{rp['id']}/rules",
        json={
            "reason": "Job-specific parapet upturn rule",
            "updates": {"parapet_membrane_upturn_return": {"value": {"upturn_in": 12, "return_in": 6}, "unit": "LF", "confirm": True}},
        },
    )
    assert override.status_code == 200
    ov = override.json()
    assert ov["scope"] == "project"
    assert ov["project_id"] == rp["id"]
    assert ov["version"] == 1
    assert ov["pending_confirmation_count"] == 14

    comp_after = client.get("/roofing/rules").json()
    assert comp_after["version"] == 2
    assert comp_after["pending_confirmation_count"] == 15

    # 6. Cross-org isolation: user2 cannot confirm org1 profile
    active_user["id"] = "user-2"
    active_user["org_id"] = "org-2"
    assert client.post(f"/roofing/rules/{v2['id']}/confirm", json={"key": "soffit_unit", "value": "SF"}).status_code == 404


def test_levels_products_assemblies_traceable_calcs_approval_and_issues(tmp_path, monkeypatch):
    client, SessionLocal, _ = _setup_env(tmp_path, monkeypatch)

    rp = client.post("/projects", json={"name": "TPO Re-Roof", "trade": "roofing"}).json()
    dp = client.post("/projects", json={"name": "Drywall Job", "trade": "drywall"}).json()

    # Upload + synchronously process PDF
    up = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("roof.pdf", _make_pdf_bytes(), "application/pdf")},
    )
    assert up.status_code == 201, up.text
    doc_id = up.json()["id"]
    ingestion.process_roof_document(doc_id)
    ingestion.extract_roof_document_context(doc_id, run_ocr=False)
    ingestion.classify_roof_document_pages(doc_id)

    pages = client.get(f"/roofing/projects/{rp['id']}/pages").json()
    page_id = pages[0]["id"]
    # Calibrate scale: 10 px = 1 ft
    assert client.patch(f"/roofing/pages/{page_id}", json={"pixels_per_foot": 10.0, "scale_verified": True, "scale_source": "calibrated"}).status_code == 200

    # Drywall isolation on new Phase 1 endpoints
    assert client.post(f"/roofing/projects/{dp['id']}/levels", json={"name": "Main"}).status_code == 409
    assert client.post(f"/roofing/projects/{dp['id']}/assemblies", json={"code": "A1", "name": "Bad"}).status_code == 409
    assert client.get(f"/roofing/projects/{dp['id']}/issues").status_code == 409
    assert client.get(f"/roofing/projects/{dp['id']}/audit").status_code == 409

    # Create RoofLevel
    lvl_res = client.post(
        f"/roofing/projects/{rp['id']}/levels",
        json={
            "name": "High Roof",
            "code": "HR-1",
            "roof_system": "flat",
            "elevation_ft": 34.5,
            "parapet_height_ft": 2.5,
            "source_page_id": page_id,
        },
    )
    assert lvl_res.status_code == 201, lvl_res.text
    level_id = lvl_res.json()["id"]

    # Create RoofProduct
    prod_res = client.post(
        "/roofing/products",
        json={
            "name": "Carlisle Sure-Weld 60 mil TPO",
            "category": "membrane",
            "project_id": rp["id"],
            "manufacturer": "Carlisle",
            "unit": "SF",
            "roll_width_in": 120.0,
            "roll_length_ft": 100.0,
            "coverage_qty": 950.0,
            "coverage_unit": "SF",
            "lap_pct": 5.0,
            "packaging_unit": "roll",
            "source_page_id": page_id,
        },
    )
    assert prod_res.status_code == 201, prod_res.text
    prod_id = prod_res.json()["id"]

    # Create RoofAssembly with ordered RoofMaterialLayers
    asm_res = client.post(
        f"/roofing/projects/{rp['id']}/assemblies",
        json={
            "code": "RA-1",
            "name": "60 mil TPO over Polyiso",
            "roof_system": "flat",
            "scope": "new",
            "attachment_method": "mechanically_attached",
            "spec_section": "07 54 23",
            "source_page_id": page_id,
            "layers": [
                {"layer_order": 1, "role": "insulation", "material_name": "2.6in Polyiso", "thickness": "2.6 in", "r_value": 15.0},
                {"layer_order": 2, "role": "membrane", "material_name": "60 mil TPO", "product_id": prod_id, "waste_pct_override": 8.0},
            ],
        },
    )
    assert asm_res.status_code == 201, asm_res.text
    asm = asm_res.json()
    assert len(asm["layers"]) == 2
    assert asm["layers"][0]["role"] == "insulation"
    assert asm["layers"][1]["product_id"] == prod_id

    # Create RoofCondition + RoofTakeoffItem linked to level & assembly -> generates traceable RoofCalculationResult
    cond_res = client.post(
        f"/roofing/projects/{rp['id']}/conditions",
        json={
            "name": "High Roof Field",
            "kind": "area",
            "level_id": level_id,
            "assembly_id": asm["id"],
            "roof_system": "pitched",
            "scope": "new",
            "pitch": "6/12",
            "waste_pct": 10.0,
        },
    )
    assert cond_res.status_code == 201, cond_res.text
    cond_id = cond_res.json()["id"]

    # 100 px x 100 px = 10 ft x 10 ft = 100 SF plan area; 6/12 pitch -> factor sqrt(1 + 0.25) = 1.118034
    item_res = client.post(
        f"/roofing/pages/{page_id}/items",
        json={
            "condition_id": cond_id,
            "points": [[0, 0], [100, 0], [100, 100], [0, 100]],
            "level_id": level_id,
            "assembly_id": asm["id"],
        },
    )
    assert item_res.status_code == 201, item_res.text
    item = item_res.json()
    assert item["rule_version"] == 1
    assert item["approval_status"] == "draft"
    assert item["quantity"] == pytest.approx(100.0, rel=1e-4)
    assert item["surface_quantity"] == pytest.approx(111.8034, rel=1e-3)

    calcs = client.get(f"/roofing/pages/{page_id}/calculations").json()
    assert len(calcs) == 3  # 1 base geometry snapshot + 2 assembly layer snapshots
    c = next(x for x in calcs if x["material_name"] == "High Roof Field")
    assert c["takeoff_item_id"] == item["id"]
    assert c["level_id"] == level_id
    assert c["assembly_id"] == asm["id"]
    assert c["rule_version"] == 1
    assert c["source_refs"]["document_id"] == doc_id
    assert c["source_refs"]["page_id"] == page_id
    assert c["source_refs"]["rule_version"] == 1
    assert "1.11803x" in c["formula"]

    # Approve item -> locks edits with 409 Conflict; unlock re-allows edits
    app_res = client.post(f"/roofing/items/{item['id']}/approve")
    assert app_res.status_code == 200
    assert app_res.json()["approval_status"] == "approved"

    locked_patch = client.patch(f"/roofing/items/{item['id']}", json={"pitch": "4/12"})
    assert locked_patch.status_code == 409

    unlock_res = client.post(f"/roofing/items/{item['id']}/unlock")
    assert unlock_res.status_code == 200
    assert unlock_res.json()["approval_status"] == "draft"

    patched = client.patch(f"/roofing/items/{item['id']}", json={"pitch": "4/12"})
    assert patched.status_code == 200
    assert patched.json()["pitch"] == "4/12"

    # Review issue open + resolve lifecycle + audit log verification
    issue_res = client.post(
        f"/roofing/projects/{rp['id']}/issues",
        json={
            "document_id": doc_id,
            "page_id": page_id,
            "takeoff_item_id": item["id"],
            "issue_type": "missing_parapet_height",
            "severity": "warning",
            "title": "Confirm parapet height against Detail 3/A5.01",
            "required_action": "Verify section elevation before finalizing membrane upturn.",
        },
    )
    assert issue_res.status_code == 201
    issue_id = issue_res.json()["id"]

    res_issue = client.patch(
        f"/roofing/issues/{issue_id}",
        json={"status": "resolved", "resolution_note": "Verified 2'-6\" parapet height on A5.01"},
    )
    assert res_issue.status_code == 200
    assert res_issue.json()["status"] == "resolved"
    assert res_issue.json()["resolved_by"] == "estimator@roofing.test"

    audit = client.get(f"/roofing/projects/{rp['id']}/audit").json()
    actions = {(ev["entity_type"], ev["action"]) for ev in audit}
    assert ("level", "created") in actions
    assert ("assembly", "created") in actions
    assert ("takeoff_item", "created") in actions
    assert ("takeoff_item", "approved") in actions
    assert ("takeoff_item", "unlocked") in actions
    assert ("issue", "opened") in actions
    assert ("issue", "status:resolved") in actions


def test_jev_402_payment_required_is_surfaced_not_hidden(tmp_path, monkeypatch):
    """Simulate real Jev HTTP 402 AIError during classification & detection; verify ai_status, error_code,
    open review issue, degraded response, and /ai-status diagnostic endpoint report it honestly."""
    client, SessionLocal, _ = _setup_env(tmp_path, monkeypatch)
    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(settings, "typesafe_api_key", "test-key")
    monkeypatch.setattr(settings, "gemini_api_key", "")

    def _raise_402(*args, **kwargs):
        raise llm.AIError("Jev API HTTP 402: The Jev account is out of credit.")

    monkeypatch.setattr(vp, "ask_jev", _raise_402)

    rp = client.post("/projects", json={"name": "Jev 402 Test", "trade": "roofing"}).json()
    up = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("roof.pdf", _make_pdf_bytes(lines=["X9", "TAPERED CRICKET", "FLASHING NOTE"]), "application/pdf")},
    )
    assert up.status_code == 201
    doc_id = up.json()["id"]
    ingestion.process_roof_document(doc_id)
    ingestion.extract_roof_document_context(doc_id, run_ocr=False)
    ingestion.classify_roof_document_pages(doc_id)

    pages = client.get(f"/roofing/projects/{rp['id']}/pages").json()
    page_id = pages[0]["id"]

    # Detect endpoint must NOT falsely report source="jev+rules" or status="done"
    det = client.post(f"/roofing/pages/{page_id}/detect")
    assert det.status_code == 200, det.text
    det_body = det.json()
    assert det_body["status"] == "degraded"
    assert det_body["source"] == "rules_fallback:jev_payment_required"

    # /ai-status must surface payment_required + error_code + open AI issue
    status_res = client.get(f"/roofing/projects/{rp['id']}/ai-status")
    assert status_res.status_code == 200, status_res.text
    st = status_res.json()
    assert st["provider"]["ai_mock"] is False
    assert st["provider"]["jev_configured"] is True
    assert len(st["documents"]) == 1
    assert st["documents"][0]["ai_status"] == "payment_required"
    assert "402" in (st["documents"][0]["ai_error"] or "")
    assert st["open_ai_issues"] >= 1
    assert any(j["error_code"] == "jev_payment_required" for j in st["recent_failed_jobs"])
