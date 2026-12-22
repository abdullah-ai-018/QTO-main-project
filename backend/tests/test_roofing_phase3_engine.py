"""Phase 3 Acceptance Tests — Deterministic Roofing Geometry & Material Takeoff Engine:
- 4/12, 6/12, and 12/12 pitch multipliers + separate roof planes & levels
- Shared ridge/hip edge deduplication + eave/rake/hip/valley rules + overlapping polygon warning
- Flat roof field, parapet upturn/return (pending unconfirmed rule -> computed when confirmed), tapered iso guard
- Missing pitch & missing scale pending reasons + RoofReviewIssue sync
- Product coverage (roll w/ lap, board, bundle), waste precedence, package ceiling rounding
- Opening/penetration deduction threshold policy ([CONFIRM] rule)
- Approval locking, reject flow & historical (`stale`) snapshot preservation on recalculation
"""

from __future__ import annotations

import math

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
from app.models import Organization, User
from app.routers import projects, roofing
from app.services.context import models as context_models
from app.services.roofing import ingestion
from app.services.roofing.quantities import hip_valley_multiplier, slope_multiplier


def _make_pdf(*, with_scale: bool = True) -> bytes:
    doc = fitz.open()
    p = doc.new_page(width=792, height=612)
    p.insert_text((72, 72), "A-103 PROPOSED ROOF PLAN", fontsize=11)
    if with_scale:
        p.insert_text((72, 96), "SCALE: 1/8\" = 1'-0\"", fontsize=10)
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
    monkeypatch.setattr(roofing.roofing_process_document_task, "delay", lambda doc_id: None)
    monkeypatch.setattr(roofing.roofing_index_documents_task, "delay", lambda doc_id: None)

    return TestClient(app), SessionLocal


def _create_project_with_page(client, *, pixels_per_foot: float | None = 10.0):
    rp = client.post("/projects", json={"name": "Phase 3 Roof", "trade": "roofing"}).json()
    up = client.post(
        f"/roofing/projects/{rp['id']}/documents",
        files={"file": ("roof.pdf", _make_pdf(with_scale=(pixels_per_foot is not None)), "application/pdf")},
    ).json()
    ingestion.process_roof_document(up["id"])
    pages = client.get(f"/roofing/projects/{rp['id']}/pages").json()
    page_id = pages[0]["id"]
    if pixels_per_foot is not None:
        assert client.patch(
            f"/roofing/pages/{page_id}",
            json={"pixels_per_foot": pixels_per_foot, "scale_verified": True, "scale_source": "calibrated"},
        ).status_code == 200
    return rp["id"], page_id


def test_pitches_4_6_12_multiple_planes_levels_and_overlap_detection(tmp_path, monkeypatch):
    client, _ = _setup_env(tmp_path, monkeypatch)
    pid, page_id = _create_project_with_page(client, pixels_per_foot=10.0)

    # Distinct levels
    lvl_high = client.post(f"/roofing/projects/{pid}/levels", json={"name": "High Wing", "roof_system": "pitched", "elevation_ft": 32.0}).json()
    lvl_low = client.post(f"/roofing/projects/{pid}/levels", json={"name": "Low Wing", "roof_system": "pitched", "elevation_ft": 18.0}).json()

    cond = client.post(
        f"/roofing/projects/{pid}/conditions",
        json={"name": "Shingle Plane", "kind": "area", "roof_system": "pitched", "waste_pct": 10.0},
    ).json()

    # Plane 1: 100x100 px at 10 px/ft = 100 SF plan, pitch 4/12
    p4 = client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": cond["id"], "level_id": lvl_high["id"], "pitch": "4/12", "points": [[0, 0], [100, 0], [100, 100], [0, 100]]},
    ).json()
    assert p4["quantity"] == pytest.approx(100.0)
    assert p4["slope_factor"] == pytest.approx(slope_multiplier("4/12"), rel=1e-5)
    assert p4["surface_quantity"] == pytest.approx(100.0 * math.sqrt(1 + (4 / 12) ** 2), rel=1e-3)

    # Plane 2: non-overlapping adjacent plane, pitch 6/12
    p6 = client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": cond["id"], "level_id": lvl_low["id"], "pitch": "6/12", "points": [[200, 0], [300, 0], [300, 100], [200, 100]]},
    ).json()
    assert p6["slope_factor"] == pytest.approx(math.sqrt(1 + 0.25), rel=1e-4)
    assert p6["surface_quantity"] == pytest.approx(111.803, rel=1e-3)

    # Plane 3: non-overlapping 12/12 pitch
    p12 = client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": cond["id"], "level_id": lvl_low["id"], "pitch": "12/12", "points": [[400, 0], [500, 0], [500, 100], [400, 100]]},
    ).json()
    assert p12["slope_factor"] == pytest.approx(math.sqrt(2.0), rel=1e-4)
    assert p12["surface_quantity"] == pytest.approx(141.421, rel=1e-3)

    # Plane 4 overlapping Plane 2 on same level -> recalculate flags overlapping_planes == 1 + conflicting_info issue
    client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": cond["id"], "level_id": lvl_low["id"], "pitch": "6/12", "points": [[250, 20], [350, 20], [350, 120], [250, 120]]},
    )
    rec = client.post(f"/roofing/projects/{pid}/recalculate").json()
    assert rec["overlapping_planes"] == 1
    issues = client.get(f"/roofing/projects/{pid}/issues?status=open").json()
    assert any(i["issue_type"] == "conflicting_info" for i in issues)


def test_shared_ridge_hip_edge_deduplication_and_edge_pitch_rules(tmp_path, monkeypatch):
    client, _ = _setup_env(tmp_path, monkeypatch)
    pid, page_id = _create_project_with_page(client, pixels_per_foot=10.0)

    c_ridge = client.post(f"/roofing/projects/{pid}/conditions", json={"name": "Ridge", "kind": "linear", "edge_role": "ridge", "pitch": "6/12", "waste_pct": 0.0}).json()
    c_rake = client.post(f"/roofing/projects/{pid}/conditions", json={"name": "Rake", "kind": "linear", "edge_role": "rake", "pitch": "6/12", "waste_pct": 0.0}).json()
    c_hip = client.post(f"/roofing/projects/{pid}/conditions", json={"name": "Hip", "kind": "linear", "edge_role": "hip", "pitch": "12/12", "waste_pct": 0.0}).json()

    # Two ridge items sharing 100 px (10 ft) along y=50: [0..200] = 20 ft, [100..300] = 20 ft -> union = 30 ft!
    r1 = client.post(f"/roofing/pages/{page_id}/items", json={"condition_id": c_ridge["id"], "points": [[0, 50], [200, 50]]}).json()
    r2 = client.post(f"/roofing/pages/{page_id}/items", json={"condition_id": c_ridge["id"], "points": [[100, 50], [300, 50]]}).json()
    assert r1["quantity"] == pytest.approx(20.0)
    assert r2["quantity"] == pytest.approx(10.0)  # 10 ft shared portion deduplicated!
    # Ridge is horizontal -> slope_factor == 1.0 even though pitch='6/12'
    assert r1["slope_factor"] == pytest.approx(1.0)
    assert r1["surface_quantity"] == pytest.approx(20.0)
    assert r2["surface_quantity"] == pytest.approx(10.0)

    # Rake applies pitch slope_multiplier(6/12) = 1.11803
    rake = client.post(f"/roofing/pages/{page_id}/items", json={"condition_id": c_rake["id"], "points": [[0, 100], [100, 100]]}).json()
    assert rake["quantity"] == pytest.approx(10.0)
    assert rake["slope_factor"] == pytest.approx(slope_multiplier("6/12"), rel=1e-4)
    assert rake["surface_quantity"] == pytest.approx(11.18, rel=1e-3)

    # Hip applies hip_valley_multiplier(12/12) = sqrt(1 + 0.5) = 1.22474
    hip = client.post(f"/roofing/pages/{page_id}/items", json={"condition_id": c_hip["id"], "points": [[0, 200], [100, 200]]}).json()
    assert hip["slope_factor"] == pytest.approx(hip_valley_multiplier("12/12"), rel=1e-4)
    assert hip["surface_quantity"] == pytest.approx(12.247, rel=1e-3)


def test_flat_roof_parapet_tapered_guard_product_coverage_rounding_and_waste(tmp_path, monkeypatch):
    client, _ = _setup_env(tmp_path, monkeypatch)
    pid, page_id = _create_project_with_page(client, pixels_per_foot=10.0)

    # Products with verified dimensions/coverage + one product with missing coverage
    p_tpo = client.post(
        "/roofing/products",
        json={
            "name": "60 mil TPO Roll",
            "category": "membrane",
            "project_id": pid,
            "unit": "SF",
            "roll_width_in": 120.0,
            "roll_length_ft": 100.0,
            "lap_pct": 5.0,
            "packaging_unit": "roll",
            "default_waste_pct": 8.0,
        },
    ).json()  # gross=1000 SF -> eff = 1000/1.05 = 952.381 SF/roll
    p_iso = client.post(
        "/roofing/products",
        json={
            "name": "2.6 in Polyiso 4x8",
            "category": "insulation",
            "project_id": pid,
            "unit": "SF",
            "board_width_ft": 4.0,
            "board_length_ft": 8.0,
            "packaging_unit": "sheet",
        },
    ).json()  # 32 SF/sheet
    p_missing = client.post(
        "/roofing/products",
        json={"name": "Mystery Fasteners", "category": "fastener", "project_id": pid, "unit": "EA", "packaging_unit": "pail"},
    ).json()

    asm = client.post(
        f"/roofing/projects/{pid}/assemblies",
        json={
            "code": "RA-FLAT",
            "name": "Flat TPO + Tapered + Missing Coverage",
            "roof_system": "flat",
            "layers": [
                {"layer_order": 1, "role": "insulation", "material_name": "Polyiso", "product_id": p_iso["id"], "waste_pct_override": 5.0},
                {"layer_order": 2, "role": "tapered_insulation", "material_name": "Tapered Cricket Iso"},
                {"layer_order": 3, "role": "membrane", "material_name": "60 mil TPO", "product_id": p_tpo["id"]},
                {"layer_order": 4, "role": "accessories", "material_name": "Fasteners", "product_id": p_missing["id"]},
            ],
        },
    ).json()

    c_field = client.post(
        f"/roofing/projects/{pid}/conditions",
        json={"name": "Flat Roof Field", "kind": "area", "roof_system": "flat", "assembly_id": asm["id"], "pitch": "0:12", "waste_pct": 10.0},
    ).json()
    c_parapet = client.post(
        f"/roofing/projects/{pid}/conditions",
        json={"name": "Parapet Wall", "kind": "linear", "edge_role": "parapet", "parapet_height_ft": 3.5, "waste_pct": 5.0},
    ).json()

    # 300x300 px at 10 px/ft = 900 SF field
    field_item = client.post(f"/roofing/pages/{page_id}/items", json={"condition_id": c_field["id"], "points": [[0, 0], [300, 0], [300, 300], [0, 300]]}).json()
    parapet_item = client.post(f"/roofing/pages/{page_id}/items", json={"condition_id": c_parapet["id"], "points": [[0, 350], [400, 350]]}).json()

    # While tapered_insulation_method & parapet_membrane_upturn_return are unconfirmed -> held pending_review!
    assert field_item["approval_status"] == "pending_review"
    assert parapet_item["approval_status"] == "pending_review"

    calcs = {c["material_name"]: c for c in client.get(f"/roofing/pages/{page_id}/calculations").json()}

    # Polyiso: 900 SF * 1.05 (layer override) = 945 SF / 32 SF/sheet = 29.53 -> ceil = 30 sheets
    iso_c = calcs["RA-FLAT: Polyiso"]
    assert iso_c["waste_pct"] == pytest.approx(5.0)
    assert iso_c["total_quantity"] == pytest.approx(945.0)
    assert iso_c["order_quantity"] == pytest.approx(30.0)
    assert iso_c["packaging_unit"] == "sheet"

    # TPO: 900 SF * 1.08 (product default) = 972 SF / 952.381 = 1.0206 -> ceil = 2 rolls
    tpo_c = calcs["RA-FLAT: 60 mil TPO"]
    assert tpo_c["waste_pct"] == pytest.approx(8.0)
    assert tpo_c["total_quantity"] == pytest.approx(972.0)
    assert tpo_c["order_quantity"] == pytest.approx(2.0)

    # Tapered insulation & missing coverage product MUST stay pending_review with order_quantity=None
    tap_c = calcs["RA-FLAT: Tapered Cricket Iso"]
    assert tap_c["approval_status"] == "pending_review"
    assert tap_c["order_quantity"] is None
    assert "unconfirmed_rule:tapered_insulation_method" in tap_c["source_refs"]["pending_reasons"]

    acc_c = calcs["RA-FLAT: Fasteners"]
    assert acc_c["approval_status"] == "pending_review"
    assert acc_c["order_quantity"] is None
    assert "missing_coverage" in acc_c["source_refs"]["pending_reasons"]

    par_c = calcs["Parapet Wall — Membrane Upturn & Return"]
    assert par_c["approval_status"] == "pending_review"
    assert par_c["total_quantity"] is None
    assert "unconfirmed_rule:parapet_membrane_upturn_return" in par_c["source_refs"]["pending_reasons"]

    # Confirm parapet_membrane_upturn_return (6" return) & recalculate -> Parapet Upturn = 40 LF * (3.5 + 0.5)' * 1.05 = 168 SF!
    comp_rules = client.get("/roofing/rules").json()
    client.post(
        f"/roofing/rules/{comp_rules['id']}/confirm",
        json={"key": "parapet_membrane_upturn_return", "value": {"return_in": 6}, "unit": "IN", "note": "6 in top cap return"},
    )
    rec = client.post(f"/roofing/projects/{pid}/recalculate").json()
    assert rec["rule_version"] == 2
    calcs_v2 = {c["material_name"]: c for c in client.get(f"/roofing/projects/{pid}/calculations").json()}
    par_v2 = calcs_v2["Parapet Wall — Membrane Upturn & Return"]
    assert par_v2["approval_status"] == "draft"
    assert par_v2["rule_version"] == 2
    assert par_v2["net_quantity"] == pytest.approx(160.0)
    assert par_v2["total_quantity"] == pytest.approx(168.0)


def test_missing_pitch_missing_scale_opening_policy_approval_lock_and_history(tmp_path, monkeypatch):
    client, _ = _setup_env(tmp_path, monkeypatch)
    # Start without calibrated scale
    pid, page_id = _create_project_with_page(client, pixels_per_foot=None)

    c_pitched = client.post(
        f"/roofing/projects/{pid}/conditions",
        json={"name": "Pitched Wing", "kind": "area", "roof_system": "pitched", "waste_pct": 10.0},
    ).json()

    # Draw polygon with 5 SF hole (50 px? 10 px/ft later -> 50 px x 10 px wait: [10,10]..[30,35] = 20*25=500 px^2 = 5 SF)
    # Without scale -> pending_review & missing_scale issue, approve blocked with 409!
    item = client.post(
        f"/roofing/pages/{page_id}/items",
        json={
            "condition_id": c_pitched["id"],
            "points": [[0, 0], [100, 0], [100, 100], [0, 100]],
            "holes": [[[10, 10], [30, 10], [30, 35], [10, 35]]],
        },
    ).json()
    assert item["quantity"] is None
    assert item["approval_status"] == "pending_review"
    assert client.post(f"/roofing/items/{item['id']}/approve").status_code == 409

    # Calibrate scale -> still pitched without pitch -> pending_review (missing_pitch)!
    client.patch(f"/roofing/pages/{page_id}", json={"pixels_per_foot": 10.0, "scale_verified": True})
    items_after_scale = client.get(f"/roofing/pages/{page_id}/items").json()
    assert items_after_scale[0]["quantity"] == pytest.approx(95.0)  # 100 - 5 SF cutout deducted
    assert items_after_scale[0]["surface_quantity"] is None
    assert items_after_scale[0]["approval_status"] == "pending_review"

    # Set pitch 6/12 -> still pending_review until [CONFIRM] rule opening_deduction_threshold is confirmed!
    patched = client.patch(f"/roofing/items/{item['id']}", json={"pitch": "6/12"}).json()
    assert patched["approval_status"] == "pending_review"
    assert patched["surface_quantity"] == pytest.approx(95.0 * slope_multiplier("6/12"), rel=1e-3)
    assert client.post(f"/roofing/items/{item['id']}/approve").status_code == 409

    # Confirm opening_deduction_threshold = 2.0 SF (deduct holes >= 2 SF) & recalculate -> item becomes draft -> approve!
    rules_v1 = client.get("/roofing/rules").json()
    rules_v2 = client.post(
        f"/roofing/rules/{rules_v1['id']}/confirm",
        json={"key": "opening_deduction_threshold", "value": {"min_sqft": 2.0}, "unit": "SF"},
    ).json()
    client.post(f"/roofing/projects/{pid}/recalculate")
    ready_item = next(x for x in client.get(f"/roofing/pages/{page_id}/items").json() if x["id"] == item["id"])
    assert ready_item["approval_status"] == "draft"
    assert ready_item["quantity"] == pytest.approx(95.0)

    approved = client.post(f"/roofing/items/{item['id']}/approve").json()
    assert approved["approval_status"] == "approved"
    assert client.patch(f"/roofing/items/{item['id']}", json={"pitch": "4/12"}).status_code == 409
    assert client.post(f"/roofing/items/{item['id']}/reject", json={"reason": "bad"}).status_code == 409

    # Update opening_deduction_threshold = 10.0 SF & create second identical item (unapproved) + recalculate:
    # - First APPROVED item MUST NOT change!
    # - Second unapproved item MUST ignore the 5 SF cutout -> net=100 SF!
    # - Historical snapshots preserved (`include_history=true` shows `stale` snapshots from earlier runs!)
    client.post(
        f"/roofing/rules/{rules_v2['id']}/confirm",
        json={"key": "opening_deduction_threshold", "value": {"min_sqft": 10.0}, "unit": "SF"},
    )
    item2 = client.post(
        f"/roofing/pages/{page_id}/items",
        json={
            "condition_id": c_pitched["id"],
            "pitch": "6/12",
            "points": [[200, 0], [300, 0], [300, 100], [200, 100]],
            "holes": [[[210, 10], [230, 10], [230, 35], [210, 35]]],
        },
    ).json()
    assert item2["quantity"] == pytest.approx(100.0)  # 5 SF < 10 SF threshold -> NOT deducted!

    rec = client.post(f"/roofing/projects/{pid}/recalculate").json()
    assert rec["approved_locked_items"] == 1
    assert rec["recalculated_items"] == 1

    # Approved item quantity stayed 95.0, unapproved item2 stayed 100.0
    all_items = {x["id"]: x for x in client.get(f"/roofing/pages/{page_id}/items").json()}
    assert all_items[item["id"]]["quantity"] == pytest.approx(95.0)
    assert all_items[item2["id"]]["quantity"] == pytest.approx(100.0)

    # Historical (`stale`) snapshots preserved cleanly
    hist = client.get(f"/roofing/pages/{page_id}/calculations?include_history=true").json()
    assert any(s["approval_status"] == "stale" for s in hist)
    assert any(s["approval_status"] == "approved" for s in hist)

    # Reject flow on unapproved item2
    rej = client.post(f"/roofing/items/{item2['id']}/reject", json={"reason": "Duplicate polygon"}).json()
    assert rej["approval_status"] == "rejected"
