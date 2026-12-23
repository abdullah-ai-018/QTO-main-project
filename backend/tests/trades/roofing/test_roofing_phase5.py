"""Phase 5 Roofing Estimator tests: valley geometry, waste/ordering precedence, overlaps, OCR false-positive fixes, cross-sheet linking & BOQ grouping."""

from __future__ import annotations

import io
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import Classification, Organization, PlanFile, Project, Sheet, User
from app.routers import classifications, items, sheets
from app.trades.roofing import ai as roof_ai, router as roofing_router
from app.trades.roofing.calculations import compute_product_order_quantity, valley_multiplier
from app.trades.roofing.models import (
    RoofingExtractedEntity,
    RoofingReviewIssue,
    RoofingSheetMeta,
    RoofingSheetReference,
)
from app.trades.roofing.rules import create_new_rule_version


@pytest.fixture
def phase5_world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    user = User(id="u1", org_id="org1", email="estimator@roof.test", password_hash="x", role="editor")
    with sessions() as db:
        db.add_all([
            Organization(id="org1", name="Roof Org"),
            user,
            Project(id="p1", org_id="org1", name="Phase5 Roofing", trades=["roofing"]),
            PlanFile(id="f1", project_id="p1", filename="plans.pdf", path="plans.pdf", status="ready", page_count=3),
            Sheet(
                id="s1", project_id="p1", file_id="f1", page_index=0, number="A-107.01", title="ROOF PLAN",
                image_path="p1.png", thumb_path="t1.png", width=4000, height=3000,
                dpi=150.0, scale_text='1/8" = 1\'-0"', pixels_per_foot=18.75, scale_verified=True,
            ),
            Sheet(
                id="s2", project_id="p1", file_id="f1", page_index=1, number="A-201.01", title="FRONT ELEVATION",
                image_path="p2.png", thumb_path="t2.png", width=4000, height=3000,
                dpi=150.0, scale_text='1/8" = 1\'-0"', pixels_per_foot=18.75, scale_verified=True,
            ),
            Sheet(
                id="s3", project_id="p1", file_id="f1", page_index=2, number="M-302.00", title="ROOF DETAILS",
                image_path="p3.png", thumb_path="t3.png", width=4000, height=3000,
                dpi=150.0, scale_text='1/8" = 1\'-0"', pixels_per_foot=18.75, scale_verified=True,
            ),
        ])
        db.commit()

    app = FastAPI()
    for mod in (classifications, items, sheets, roofing_router):
        app.include_router(mod.router)

    def _db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _db
    return TestClient(app), sessions


def _confirm_rule(db, key: str, value, unit: str):
    create_new_rule_version(
        db,
        org_id="org1",
        scope="project",
        project_id="p1",
        updates={key: {"value": value, "unit": unit, "confirm": True}},
        actor_email="estimator@roof.test",
    )


def test_valley_equal_asymmetric_and_oblique_geometry(phase5_world):
    http, _ = phase5_world
    # Equal 6:12 perpendicular intersection: sqrt(1 + (6^2 / (2 * 144))) = 1.060660...
    mult, method, nonstd = valley_multiplier("6:12")
    assert mult == pytest.approx(math.sqrt(1 + (36.0 / 288.0)), rel=1e-5)
    assert method == "linear_valley_geometric"
    assert nonstd is False

    # Asymmetric intersection (6:12 meeting 12:12): 1/s1=0.5, 1/s2=1.0 => sqrt(1 + 1 / (4 + 1)) = sqrt(1.2)
    mult_a, method_a, nonstd_a = valley_multiplier("6:12", secondary_pitch="12:12")
    assert mult_a == pytest.approx(math.sqrt(1.0 + 1.0 / (4.0 + 1.0)), rel=1e-5)
    assert method_a == "linear_valley_asymmetric"
    assert nonstd_a is True

    # Oblique valley angle (120 deg) flags nonstandard geometry
    mult_o, method_o, nonstd_o = valley_multiplier("6:12", valley_angle_deg=120.0)
    assert mult_o == pytest.approx(math.sqrt(1.0 + (0.5 * math.sin(math.radians(60.0))) ** 2), rel=1e-5)
    assert method_o == "linear_valley_oblique"
    assert nonstd_o is True

    # End-to-end API update on a valley item
    cond = http.post(
        "/projects/p1/classifications",
        json={"name": "Main Valley", "kind": "linear", "trade": "roofing", "tag": "valley", "color": "#06b6d4"},
    ).json()
    px100 = 100.0 * 18.75
    item = http.post(
        "/sheets/s1/items?trade=roofing",
        json={"classification_id": cond["id"], "kind": "linear", "points": [[0, 0], [px100, 0]]},
    ).json()
    patch = http.patch(
        f"/trades/roofing/items/{item['id']}/config",
        json={"pitch": "6:12", "secondary_pitch": "12:12", "waste_pct_override": 0.0, "waste_confirmed": True},
    )
    assert patch.status_code == 200
    c = patch.json()["calculations"][0]
    assert c["slope_factor"] == pytest.approx(round(math.sqrt(1.2), 5), rel=1e-4)
    assert c["surface_quantity"] == pytest.approx(100.0 * math.sqrt(1.2), rel=1e-3)


def test_waste_precedence_and_package_rounding(phase5_world):
    http, sessions = phase5_world
    with sessions() as db:
        _confirm_rule(db, "material_waste_percentages", {"membrane": 5.0}, "%")
        db.commit()

    prod = http.post("/trades/roofing/products", json={
        "project_id": "p1",
        "name": "60 mil TPO Roll",
        "category": "membrane",
        "unit": "SF",
        "coverage_qty": 1000.0,
        "coverage_unit": "SF",
        "packaging_unit": "roll",
        "units_per_package": 2.0,
        "min_order_qty": 4.0,
        "confirmed_waste_pct": 8.0,
        "coverage_verified": True,
    }).json()
    assert prod["units_per_package"] == 2.0
    assert prod["min_order_qty"] == 4.0

    # Pure unit test of compute_product_order_quantity
    class _P:
        coverage_verified = True
        coverage_qty = 1000.0
        units_per_package = 2.0
        min_order_qty = 4.0

    assert compute_product_order_quantity(1200.0, 1000.0, _P) == 4.0  # ceil(1.2)=2 -> step2=2 -> min 4
    assert compute_product_order_quantity(4100.0, 1000.0, _P) == 6.0  # ceil(4.1)=5 -> step2=6

    asm = http.post("/trades/roofing/projects/p1/assemblies", json={
        "code": "RA-1",
        "name": "Flat TPO System",
        "roof_system": "flat",
        "confirmed_waste_pct": 12.0,
        "verified": True,
        "layers": [
            {"layer_order": 0, "role": "membrane", "material_name": "60 mil TPO", "product_id": prod["id"], "confirmed_waste_pct": 15.0},
            {"layer_order": 1, "role": "insulation", "material_name": "Polyiso R-30"},
        ],
    }).json()
    assert asm["confirmed_waste_pct"] == 12.0

    cond = http.post(
        "/projects/p1/classifications",
        json={"name": "Main Field", "kind": "area", "trade": "roofing", "tag": "roof_field", "color": "#2563eb"},
    ).json()
    side = 100.0 * 18.75
    item = http.post(
        "/sheets/s1/items?trade=roofing",
        json={"classification_id": cond["id"], "kind": "area", "points": [[0, 0], [side, 0], [side, 50.0 * 18.75], [0, 50.0 * 18.75]]},
    ).json()
    cfg = http.patch(
        f"/trades/roofing/items/{item['id']}/config",
        json={"assembly_id": asm["id"]},
    ).json()
    calcs_by_mat = {c["material_name"]: c for c in cfg["calculations"]}
    # Layer 0 has verified Product (8%) vs Layer (15%) -> Product wins (8%)!
    assert calcs_by_mat["RA-1: 60 mil TPO"]["waste_pct"] == pytest.approx(8.0)
    # 5000 SF * 1.08 = 5400 SF -> / 1000 = 5.4 rolls -> ceil=6 -> step2=6
    assert calcs_by_mat["RA-1: 60 mil TPO"]["order_quantity"] == pytest.approx(6.0)
    # Layer 1 has no product & no layer waste -> falls back to Assembly confirmed_waste_pct (12%)!
    assert calcs_by_mat["RA-1: Polyiso R-30"]["waste_pct"] == pytest.approx(12.0)

    # Estimator override takes highest precedence (3%) over Product (8%)
    cfg2 = http.patch(
        f"/trades/roofing/items/{item['id']}/config",
        json={"waste_pct_override": 3.0, "waste_confirmed": True},
    ).json()
    layer_tpo = [c for c in cfg2["calculations"] if c["material_name"] == "RA-1: 60 mil TPO"][0]
    assert layer_tpo["waste_pct"] == pytest.approx(3.0)


def test_overlapping_polygons_and_duplicate_edge_review_issues(phase5_world):
    http, sessions = phase5_world
    cond = http.post(
        "/projects/p1/classifications",
        json={"name": "Membrane", "kind": "area", "trade": "roofing", "tag": "membrane_area", "color": "#2563eb"},
    ).json()
    s100 = 100.0 * 18.75
    s50 = 50.0 * 18.75
    # Two overlapping polygons
    http.post("/sheets/s1/items?trade=roofing", json={"classification_id": cond["id"], "kind": "area", "points": [[0, 0], [s100, 0], [s100, s100], [0, s100]]})
    http.post("/sheets/s1/items?trade=roofing", json={"classification_id": cond["id"], "kind": "area", "points": [[s50, 0], [s100 + s50, 0], [s100 + s50, s100], [s50, s100]]})

    # Duplicate linear ridges on same coordinates
    rcond = http.post(
        "/projects/p1/classifications",
        json={"name": "Ridge", "kind": "linear", "trade": "roofing", "tag": "ridge", "color": "#f59e0b"},
    ).json()
    http.post("/sheets/s1/items?trade=roofing", json={"classification_id": rcond["id"], "kind": "linear", "points": [[0, 200], [s100, 200]]})
    http.post("/sheets/s1/items?trade=roofing", json={"classification_id": rcond["id"], "kind": "linear", "points": [[0, 200], [s100, 200]]})

    http.post("/trades/roofing/projects/p1/recalculate").raise_for_status()
    with sessions() as db:
        issue_types = {i.issue_type for i in db.query(RoofingReviewIssue).filter_by(project_id="p1", status="open").all()}
    assert "overlapping_geometry" in issue_types
    assert "duplicate_measurement" in issue_types


def test_ai_false_positive_fixes_and_cross_sheet_elevation_links(phase5_world):
    _, sessions = phase5_world
    # 1. Date 12/12/2017 & CURB LEVEL must NOT trigger 12:12 pitched pitch or HVAC curb
    elev_lines = [
        {"text": "ISSUED 12/12/2017", "box": [10, 10, 100, 20]},
        {"text": "CURB LEVEL +0.00'", "box": [20, 40, 160, 60]},
        {"text": "MAIN ROOF EL. 44.50'", "box": [20, 80, 180, 100]},
    ]
    ents, _ = roof_ai.extract_roofing_entities_and_refs(elev_lines, source_type="pdf_text", page_category="Building Elevation")
    assert not any(e["entity_type"] == "rise_run" for e in ents)
    assert not any(e["entity_type"] == "hvac_curb" for e in ents)
    assert any(e["entity_type"] == "roof_elevation" for e in ents)

    # 2. OCR-tolerant parapet height & material extraction on roof plan
    plan_lines = [
        {"text": "42HEYGHT PARAPEI-TYP.", "box": [30, 30, 200, 48]},
        {"text": "LOWROOF MAIN ROOF EL. 38.00'", "box": [40, 70, 220, 90]},
        {"text": "TYPE-B ROOF DECK WITH WOOD NAILER", "box": [40, 110, 260, 130]},
    ]
    p_ents, _ = roof_ai.extract_roofing_entities_and_refs(plan_lines, source_type="pdf_text", page_category="Roof Plan")
    parapets = [e for e in p_ents if e["entity_type"] == "parapet_height"]
    assert len(parapets) == 1
    assert parapets[0]["details"]["height_ft"] == pytest.approx(3.5)
    terms = {e["label"] for e in p_ents if e["entity_type"] == "roofing_term"}
    assert "Wood nailer" in terms and "Roof deck" in terms

    # 3. Cross-sheet discipline linking & conflicting_elevation + unlinked_detail issues
    with sessions() as db:
        db.add_all([
            RoofingSheetMeta(sheet_id="s1", project_id="p1", detected_page_type="Roof Plan", drawing_number="A-107.01", roof_system="flat"),
            RoofingSheetMeta(sheet_id="s2", project_id="p1", detected_page_type="Building Elevation", drawing_number="A-201.01", roof_system="flat"),
            RoofingSheetMeta(sheet_id="s3", project_id="p1", detected_page_type="Roof Detail", drawing_number="M-302.00", roof_system="flat"),
            RoofingExtractedEntity(
                project_id="p1", file_id="f1", sheet_id="s1", page_number=1,
                category="geometry", entity_type="roof_level", label="MAIN ROOF EL. 38.0'",
                normalized_value="MAIN ROOF", raw_text="MAIN ROOF EL. 38.0'",
                source_type="pdf_text", confidence=0.9, details={"elevation_ft": 38.0},
            ),
            RoofingExtractedEntity(
                project_id="p1", file_id="f1", sheet_id="s2", page_number=2,
                category="geometry", entity_type="roof_level", label="MAIN ROOF EL. 44.5'",
                normalized_value="MAIN ROOF", raw_text="MAIN ROOF EL. 44.5'",
                source_type="pdf_text", confidence=0.9, details={"elevation_ft": 44.5},
            ),
        ])
        db.commit()
        resolved = roof_ai.resolve_project_references(db, "p1")
        assert resolved >= 1  # A-107.01 -> A-201.01 inferred link created
        roof_ai.sync_project_intelligence_issues(db, "p1")
        db.commit()

        refs = db.query(RoofingSheetReference).filter_by(project_id="p1").all()
        assert any(r.target_sheet_id == "s2" and r.status == "resolved" for r in refs)
        issues = {i.issue_type for i in db.query(RoofingReviewIssue).filter_by(project_id="p1", status="open").all()}
        assert "conflicting_elevation" in issues
        assert "unlinked_detail" in issues  # s3 had 0 roofing entities or callouts


def test_boq_grouping_and_9sheet_excel(phase5_world):
    http, _ = phase5_world
    cond = http.post(
        "/projects/p1/classifications",
        json={"name": "Parapet Wall", "kind": "linear", "trade": "roofing", "tag": "parapet", "color": "#8b5cf6"},
    ).json()
    item = http.post(
        "/sheets/s1/items?trade=roofing",
        json={"classification_id": cond["id"], "kind": "linear", "points": [[0, 0], [1875.0, 0]]},
    ).json()
    http.patch(
        f"/trades/roofing/items/{item['id']}/config",
        json={"parapet_height_ft": 3.5, "waste_pct_override": 5.0, "waste_confirmed": True},
    ).raise_for_status()

    boq = http.get("/trades/roofing/projects/p1/boq").json()
    assert "by_plane" in boq["groups"] and "by_assembly" in boq["groups"]
    assert len(boq["groups"]["by_plane"]) >= 1

    xlsx = http.get("/trades/roofing/projects/p1/export.xlsx").content
    wb = load_workbook(io.BytesIO(xlsx), data_only=False)
    assert len(wb.sheetnames) == 9
    assert wb["Executive Summary"]["A1"].value is not None
