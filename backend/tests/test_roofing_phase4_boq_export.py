"""Phase 4 Acceptance Tests — Complete Roofing BOQ & 9-Sheet Professional Excel Export:
- All 6 BOQ categories & groupings (level, plane, assembly, material, scope)
- Manual-vs-Calculated exact verification (pitched 6:12 w/ cutout, flat membrane w/ coverage, parapet upturn, accessories, demo)
- Guard against fabricating order_quantity when product coverage is missing or assembly/rules unverified
- 9-sheet Excel workbook structure, Excel formulas, Pending items audit, Calculation Traceability (incl. approved + stale history), and Company Rules
- Approval snapshot preservation across rule version upgrades & recalculations
"""

from __future__ import annotations

import io
import math

import fitz
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user, require_editor
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import Organization, User
from app.routers import projects, roofing
from app.services.context import models as context_models
from app.services.roofing import ingestion


def _make_pdf() -> bytes:
    doc = fitz.open()
    p1 = doc.new_page(width=792, height=612)
    p1.insert_text((72, 72), "A-103 ROOF PLAN - PHASE 4 BOQ", fontsize=12)
    p1.insert_text((72, 92), "SCALE: 1/8\" = 1'-0\"", fontsize=10)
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
    db.add(Organization(id="org-1", name="Phase 4 Roof Co"))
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

    return TestClient(app)


def test_complete_phase4_boq_all_6_categories_and_manual_math(tmp_path, monkeypatch):
    client = _setup_env(tmp_path, monkeypatch)

    # Confirm governing rules explicitly (no invented defaults)
    prof = client.get("/roofing/rules").json()
    prof = client.post(f"/roofing/rules/{prof['id']}/confirm", json={"key": "opening_deduction_threshold", "value": 4.0, "unit": "SF"}).json()
    prof = client.post(f"/roofing/rules/{prof['id']}/confirm", json={"key": "parapet_membrane_upturn_return", "value": 0.5, "unit": "FT"}).json()

    rp = client.post("/projects", json={"name": "Phase 4 Complete BOQ", "trade": "roofing"}).json()
    pid = rp["id"]
    up = client.post(
        f"/roofing/projects/{pid}/documents",
        files={"file": ("roof4.pdf", _make_pdf(), "application/pdf")},
    ).json()
    ingestion.process_roof_document(up["id"])
    pages = client.get(f"/roofing/projects/{pid}/pages").json()
    page_id = pages[0]["id"]
    assert client.patch(
        f"/roofing/pages/{page_id}",
        json={"pixels_per_foot": 10.0, "scale_verified": True, "scale_source": "calibrated"},
    ).status_code == 200

    # Two levels: Upper Pitched & Main Flat
    lvl_pitched = client.post(f"/roofing/projects/{pid}/levels", json={"name": "Upper Pitched", "code": "L2", "roof_system": "pitched", "default_pitch": "6:12"}).json()
    lvl_flat = client.post(f"/roofing/projects/{pid}/levels", json={"name": "Main Flat", "code": "L1", "roof_system": "flat", "parapet_height_ft": 3.5}).json()

    # Products:
    # 1. Verified shingle bundle (33.333 SF/bundle)
    # 2. Verified TPO roll (10' x 100' w/ 10% lap => 900 SF effective coverage)
    # 3. Verified Polyiso board (4' x 8' => 32 SF/sheet)
    # 4. Product WITHOUT coverage -> must NOT fabricate order_quantity!
    prod_shingle = client.post("/roofing/products", json={"name": "Architectural Shingles", "category": "shingle", "manufacturer": "GAF", "unit": "SF", "bundle_coverage_sqft": 33.333, "packaging_unit": "bundle", "default_waste_pct": 10.0}).json()
    prod_tpo = client.post("/roofing/products", json={"name": "60 mil TPO Membrane", "category": "membrane", "manufacturer": "Carlisle", "unit": "SF", "coverage_qty": 900.0, "packaging_unit": "roll", "default_waste_pct": 10.0}).json()
    prod_iso = client.post("/roofing/products", json={"name": "Polyiso R-30", "category": "insulation", "manufacturer": "Johns Manville", "unit": "SF", "board_width_ft": 4.0, "board_length_ft": 8.0, "packaging_unit": "sheet", "default_waste_pct": 5.0}).json()
    prod_nocov = client.post("/roofing/products", json={"name": "Custom Flashing Sealant", "category": "flashing", "manufacturer": "Generic", "unit": "LF", "packaging_unit": "tube"}).json()

    # Assemblies: Pitched & Flat
    asm_pitched = client.post(
        f"/roofing/projects/{pid}/assemblies",
        json={
            "code": "SH-1", "name": "Architectural Shingle Roof", "roof_system": "pitched", "verified": True,
            "layers": [{"layer_order": 0, "role": "shingle", "material_name": "GAF Timberline HDZ", "product_id": prod_shingle["id"]}],
        },
    ).json()
    asm_flat = client.post(
        f"/roofing/projects/{pid}/assemblies",
        json={
            "code": "TPO-1", "name": "60 mil TPO over R-30 Polyiso", "roof_system": "flat", "verified": True,
            "layers": [
                {"layer_order": 0, "role": "membrane", "material_name": "60 mil TPO Membrane", "product_id": prod_tpo["id"]},
                {"layer_order": 1, "role": "insulation", "material_name": "Polyiso R-30 Board", "product_id": prod_iso["id"]},
            ],
        },
    ).json()
    asm_nocov = client.post(
        f"/roofing/projects/{pid}/assemblies",
        json={
            "code": "FL-NC", "name": "Unpriced Flashing", "roof_system": "flat", "verified": True,
            "layers": [{"layer_order": 0, "role": "flashing", "material_name": "Custom Flashing Sealant", "product_id": prod_nocov["id"]}],
        },
    ).json()

    conds = client.get(f"/roofing/projects/{pid}/conditions").json()
    cond_area = next(c for c in conds if c["kind"] == "area")
    cond_lin = next(c for c in conds if c["kind"] == "linear")
    cond_cnt = next(c for c in conds if c["kind"] == "count")

    # 1. Pitched roof plane: 400px x 300px at 10 px/ft = 40ft x 30ft = 1,200 SF gross; minus 40px x 40px = 16 SF skylight cutout = 1,184 SF net;
    # Pitch 6:12 factor = sqrt(1 + 0.25) = 1.11803 -> Surface = 1323.748 SF -> +10% waste = 1456.123 SF -> ceil(1456.123 / 33.333) = 44 bundles!
    pitched_it = client.post(
        f"/roofing/pages/{page_id}/items",
        json={
            "condition_id": cond_area["id"],
            "level_id": lvl_pitched["id"],
            "assembly_id": asm_pitched["id"],
            "pitch": "6:12",
            "points": [[0, 0], [400, 0], [400, 300], [0, 300]],
            "holes": [[[50, 50], [90, 50], [90, 90], [50, 90]]],
        },
    ).json()

    # 2. Flat roof field: 50ft x 20ft = 1,000 SF net, 0:12 -> TPO +10% = 1,100 SF -> ceil(1100 / 900) = 2 rolls; Polyiso +5% = 1,050 SF -> ceil(1050 / 32) = 33 sheets
    flat_it = client.post(
        f"/roofing/pages/{page_id}/items",
        json={
            "condition_id": cond_area["id"],
            "level_id": lvl_flat["id"],
            "assembly_id": asm_flat["id"],
            "pitch": "0:12",
            "points": [[500, 0], [1000, 0], [1000, 200], [500, 200]],
        },
    ).json()

    # 3. Parapet run: 100ft x (3.5' parapet + 0.5' return = 4.0') = 400 SF membrane upturn (+10% waste = 440 SF)
    client.post(
        f"/roofing/pages/{page_id}/items",
        json={
            "condition_id": cond_lin["id"],
            "level_id": lvl_flat["id"],
            "edge_role": "parapet",
            "parapet_height_ft": 3.5,
            "points": [[500, 250], [1500, 250]],
        },
    )

    # 4. Accessory count: 3 Roof Drains
    client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": cond_cnt["id"], "level_id": lvl_flat["id"], "points": [[550, 100], [700, 100], [850, 100]]},
    )

    # 5. Demolition item: 20ft x 10ft tear-off = 200 SF
    client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": cond_area["id"], "scope": "demo", "pitch": "0:12", "points": [[0, 400], [200, 400], [200, 500], [0, 500]]},
    )

    # 6. Pending item: Pitched roof polygon WITHOUT pitch & product WITHOUT coverage
    client.post(
        f"/roofing/pages/{page_id}/items",
        json={"condition_id": cond_lin["id"], "assembly_id": asm_nocov["id"], "edge_role": "flashing", "points": [[0, 550], [300, 550]]},
    )

    # Approve pitched item at current rule version (v3), then change a rule so v4 is active -> recalculation preserves approved pitched item at v3!
    assert client.post(f"/roofing/items/{pitched_it['id']}/approve").status_code == 200
    proj_prof = client.get(f"/roofing/projects/{pid}/rules").json()
    assert client.post(f"/roofing/rules/{proj_prof['id']}/confirm", json={"key": "soffit_unit", "value": "SF", "unit": "SF"}).status_code == 200
    assert client.post(f"/roofing/projects/{pid}/recalculate").status_code == 200

    # Fetch Phase 4 BOQ JSON
    boq_res = client.get(f"/roofing/projects/{pid}/boq")
    assert boq_res.status_code == 200, boq_res.text
    boq = boq_res.json()

    cats_present = {l["category"] for l in boq["lines"]}
    assert {
        "Pitched Roof",
        "Flat / Low-Slope Roof",
        "Roof Accessories",
        "Flashing and Edge Metal",
        "Insulation and Cover Board",
        "Demolition and Disposal",
    }.issubset(cats_present)

    # Verify manual vs calculated quantities on Pitched shingle layer (locked/approved!)
    shingle_line = next(l for l in boq["lines"] if l["takeoff_item_id"] == pitched_it["id"] and l["material_name"] == "SH-1: GAF Timberline HDZ")
    expected_factor = round(math.sqrt(1.0 + (6.0 / 12.0) ** 2), 5)
    expected_surf = round(1184.0 * expected_factor, 3)
    expected_total = round(expected_surf * 1.10, 3)
    assert shingle_line["gross_quantity"] == 1200.0
    assert shingle_line["deduction_quantity"] == 16.0
    assert shingle_line["net_quantity"] == 1184.0
    assert shingle_line["surface_quantity"] == expected_surf
    assert shingle_line["total_quantity"] == expected_total
    assert shingle_line["order_quantity"] == float(math.ceil(expected_total / 33.333))
    assert shingle_line["approval_status"] == "approved"
    # Pinned to rule version before soffit_unit confirmation bumped version!
    assert shingle_line["rule_version"] < boq["project"]["rule_version"]

    # Verify Flat membrane & Polyiso order math
    tpo_line = next(l for l in boq["lines"] if l["takeoff_item_id"] == flat_it["id"] and "60 mil TPO" in l["material_name"])
    iso_line = next(l for l in boq["lines"] if l["takeoff_item_id"] == flat_it["id"] and "Polyiso R-30" in l["material_name"])
    assert tpo_line["order_quantity"] == 2.0
    assert iso_line["order_quantity"] == 33.0

    # Verify product without coverage NEVER fabricates order_quantity
    nocov_line = next(l for l in boq["lines"] if "Custom Flashing Sealant" in l["material_name"])
    assert nocov_line["order_quantity"] is None
    assert nocov_line["is_pending"] is True
    assert "missing_coverage" in nocov_line["pending_reasons"]

    # Download & inspect 9-sheet Excel workbook
    xlsx_res = client.get(f"/roofing/projects/{pid}/export.xlsx")
    assert xlsx_res.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_res.content), data_only=False)
    assert wb.sheetnames == [
        "Executive Summary",
        "Pitched Roof BOQ",
        "Flat Roof BOQ",
        "Material Breakdown",
        "Roof Accessories",
        "Demolition",
        "Pending & Unverified",
        "Calculation Traceability",
        "Company Rules & Assumptions",
    ]

    # Verify Pitched Roof BOQ has Excel formulas and SUBTOTAL row
    ws_pitched = wb["Pitched Roof BOQ"]
    pitched_formulas = [str(cell.value) for row in ws_pitched.iter_rows() for cell in row if isinstance(cell.value, str) and cell.value.startswith("=")]
    assert any(f.startswith("=SUM(") for f in pitched_formulas)
    assert any(f.startswith("=CEILING(") for f in pitched_formulas)

    # Verify Flat Roof BOQ shows PENDING (never fabricated order qty) on missing coverage row
    ws_flat = wb["Flat Roof BOQ"]
    flat_values = [str(cell.value) for row in ws_flat.iter_rows() for cell in row if cell.value is not None]
    assert any("missing_coverage" in v for v in flat_values)

    # Verify Calculation Traceability preserves stale historical snapshots alongside approved snapshot
    ws_trace = wb["Calculation Traceability"]
    trace_statuses = [row[15].value for row in list(ws_trace.iter_rows())[4:]]
    assert "approved" in trace_statuses
    assert "stale" in trace_statuses

    # Verify Drywall trade isolation on /boq
    dw_proj = client.post("/projects", json={"name": "Drywall Only", "trade": "drywall"}).json()
    assert client.get(f"/roofing/projects/{dw_proj['id']}/boq").status_code == 409
