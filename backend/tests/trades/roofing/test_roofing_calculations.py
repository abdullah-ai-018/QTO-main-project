"""Deterministic tests for all 8 critical Roofing calculation fixes and newly implemented features."""

from __future__ import annotations

import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import Classification, Organization, PlanFile, Project, Sheet, TakeoffItem, User
from app.routers import classifications, items, sheets
from app.trades.roofing import router as roofing_router
from app.trades.roofing.calculations import compute_pixels_per_foot, recalculate_project
from app.trades.roofing.models import RoofingCalculation, RoofingItemConfig, RoofingReviewIssue
from app.trades.roofing.rules import CONFIRM_RULE_KEYS, ROOF_PITCH_OPTIONS, create_new_rule_version


@pytest.fixture
def calc_world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    user = User(id="u1", org_id="org1", email="estimator@roof.test", password_hash="x", role="editor")
    with sessions() as db:
        db.add_all([
            Organization(id="org1", name="Roof Org"),
            user,
            Project(id="p1", org_id="org1", name="Roof Calc Project", trades=["drywall", "roofing"]),
            PlanFile(id="f1", project_id="p1", filename="roof.pdf", path="roof.pdf", status="ready", page_count=1),
            Sheet(
                id="s1", project_id="p1", file_id="f1", page_index=0, number="A-102", title="ROOF PLAN",
                image_path="i.png", thumb_path="t.png", width=4000, height=3000,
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


def _create_roof_cond_and_item(http: TestClient, *, name: str, tag: str, kind: str, points: list[list[float]]):
    cond = http.post(
        "/projects/p1/classifications",
        json={"name": name, "kind": kind, "trade": "roofing", "tag": tag, "color": "#d97706"},
    ).json()
    item = http.post(
        "/sheets/s1/items?trade=roofing",
        json={"classification_id": cond["id"], "kind": kind, "points": points},
    ).json()
    return cond, item


def test_issue1_automatic_scale_and_100x66_7_area(calc_world):
    http, _ = calc_world
    assert compute_pixels_per_foot(0.125, 150.0) == pytest.approx(18.75)

    # 100 ft x 66.67 ft rectangle at 18.75 px/ft
    w = 100.0 * 18.75
    h = 66.67 * 18.75
    _, item = _create_roof_cond_and_item(
        http, name="Flat Field", tag="roof_field", kind="area",
        points=[[0.0, 0.0], [w, 0.0], [w, h], [0.0, h]],
    )
    assert item["quantity"] == pytest.approx(6667.0, rel=1e-3)
    assert item["quantity"] < 10_000.0  # Never 158M SF


def test_issue2_scale_change_invalidates_approvals_and_recalculates(calc_world):
    http, sessions = calc_world
    _, item = _create_roof_cond_and_item(
        http, name="Low Slope", tag="roof_field", kind="area",
        points=[[0.0, 0.0], [187.5, 0.0], [187.5, 187.5], [0.0, 187.5]],
    )
    # Confirm waste 0% so item is confirmed and approvable
    r = http.patch(f"/trades/roofing/items/{item['id']}/config", json={"waste_pct_override": 0.0, "waste_confirmed": True})
    assert r.status_code == 200
    assert r.json()["calculations"][0]["calc_status"] == "confirmed"
    assert r.json()["calculations"][0]["total_quantity"] == pytest.approx(100.0, rel=1e-3)

    app_resp = http.post(f"/trades/roofing/items/{item['id']}/approve")
    assert app_resp.status_code == 200
    assert app_resp.json()["config"]["approval_status"] == "approved"

    # Change shared sheet scale via PATCH /sheets/{id}
    scale_resp = http.patch("/sheets/s1", json={"pixels_per_foot": 9.375, "scale_text": '1/16" = 1\'-0"'})
    assert scale_resp.status_code == 200

    with sessions() as db:
        cfg = db.get(RoofingItemConfig, item["id"])
        assert cfg.approval_status != "approved"  # invalidated!
        calcs = db.query(RoofingCalculation).filter(RoofingCalculation.item_id == item["id"]).all()
        assert any(c.calc_status == "invalidated" for c in calcs)
        active = [c for c in calcs if c.calc_status not in ("stale", "invalidated")]
        assert len(active) == 1
        assert active[0].total_quantity == pytest.approx(400.0, rel=1e-3)
        issues = db.query(RoofingReviewIssue).filter(RoofingReviewIssue.issue_type == "scale_invalidated", RoofingReviewIssue.status == "open").all()
        assert len(issues) == 1


def test_issue3_pitch_6_12_vs_missing_pitch_pending_and_new_pitch_options(calc_world):
    http, _ = calc_world
    assert all(p in ROOF_PITCH_OPTIONS for p in ("1:12", "7:12", "9:12", "11:12"))

    # 1,000 SF horizontal plan at 18.75 px/ft (e.g. 50ft x 20ft)
    w = 50.0 * 18.75
    h = 20.0 * 18.75
    _, item = _create_roof_cond_and_item(
        http, name="Main Sloped Plane", tag="pitched_roof_plane", kind="area",
        points=[[0.0, 0.0], [w, 0.0], [w, h], [0.0, h]],
    )
    # Without explicit pitch -> MUST be pending (never default 4:12)
    ws = http.get("/trades/roofing/projects/p1/workspace").json()
    calc_pending = [c for c in ws["calculations"] if c["item_id"] == item["id"]][0]
    assert calc_pending["calc_status"] == "pending"
    assert "missing_pitch" in calc_pending["pending_reasons"]
    assert calc_pending["total_quantity"] is None

    # Assign 6:12 + confirmed 0% waste -> 1,000 * sqrt(1 + 0.5^2) = 1,118.034 SF
    res = http.patch(
        f"/trades/roofing/items/{item['id']}/config",
        json={"pitch": "6:12", "waste_pct_override": 0.0, "waste_confirmed": True},
    ).json()
    calc_done = res["calculations"][0]
    assert calc_done["calc_status"] == "confirmed"
    assert calc_done["unit"] == "SF"
    assert calc_done["slope_factor"] == pytest.approx(math.sqrt(1.25), rel=1e-4)
    assert "1.11803" in calc_done["formula"]
    assert calc_done["surface_quantity"] == pytest.approx(1000.0 * math.sqrt(1.25), rel=1e-3)
    assert calc_done["total_quantity"] == pytest.approx(1118.034, rel=1e-3)


def test_issue4_ice_and_water_shield_width_x_length(calc_world):
    http, _ = calc_world
    # 100 LF linear item at 18.75 px/ft -> 1875 px
    _, item = _create_roof_cond_and_item(
        http, name="Eave Ice & Water", tag="ice_water_shield", kind="linear",
        points=[[0.0, 0.0], [1875.0, 0.0]],
    )
    # Without confirmed width -> pending
    ws = http.get("/trades/roofing/projects/p1/workspace").json()
    c0 = [c for c in ws["calculations"] if c["item_id"] == item["id"]][0]
    assert c0["calc_status"] == "pending"

    # With 6-inch width and 0% confirmed waste -> 6" * 100 LF = 50.0 SF
    res = http.patch(
        f"/trades/roofing/items/{item['id']}/config",
        json={"ice_water_width_in": 6.0, "waste_pct_override": 0.0, "waste_confirmed": True},
    ).json()
    c1 = res["calculations"][0]
    assert c1["calc_status"] == "confirmed"
    assert c1["unit"] == "SF"
    assert '6.0" / 12' in c1["formula"]
    assert c1["total_quantity"] == pytest.approx(50.0, rel=1e-3)


def test_issue5_flat_roof_field_plus_separate_parapet_membrane(calc_world):
    http, sessions = calc_world
    with sessions() as db:
        _confirm_rule(db, "parapet_membrane_upturn_return", 0.5, "FT")  # 6" return wrap
        db.commit()

    # Create parapet 100 LF with parapet_height_ft = 3.0 FT + confirmed 0% waste
    _, p_item = _create_roof_cond_and_item(
        http, name="North Parapet", tag="parapet", kind="linear",
        points=[[0.0, 0.0], [1875.0, 0.0]],
    )
    res = http.patch(
        f"/trades/roofing/items/{p_item['id']}/config",
        json={"parapet_height_ft": 3.0, "waste_pct_override": 0.0, "waste_confirmed": True},
    ).json()
    calcs = {c["component_key"]: c for c in res["calculations"]}
    assert "base" in calcs and "parapet_membrane" in calcs
    assert calcs["base"]["unit"] == "LF"
    assert calcs["base"]["total_quantity"] == pytest.approx(100.0, rel=1e-3)
    # 100 LF * (3.0 + 0.5 return) = 350.0 SF traceable parapet membrane!
    assert calcs["parapet_membrane"]["unit"] == "SF"
    assert calcs["parapet_membrane"]["total_quantity"] == pytest.approx(350.0, rel=1e-3)
    assert calcs["parapet_membrane"]["category"] == "Flat / Low-Slope Roof"


def test_issue6_ridge_eave_hip_rake_and_shared_edge_dedup(calc_world):
    http, _ = calc_world
    # 100 LF Ridge, Eave, Hip, Rake all at 6:12 with 0% waste
    results = {}
    for tag in ("ridge", "eave", "hip", "rake"):
        _, item = _create_roof_cond_and_item(
            http, name=f"Test {tag}", tag=tag, kind="linear",
            points=[[0.0, 100.0], [1875.0, 100.0]],
        )
        res = http.patch(
            f"/trades/roofing/items/{item['id']}/config",
            json={"pitch": "6:12", "waste_pct_override": 0.0, "waste_confirmed": True},
        ).json()
        results[tag] = res["calculations"][0]["total_quantity"]
        assert res["calculations"][0]["unit"] == "LF"

    assert results["ridge"] == pytest.approx(100.0, rel=1e-3)
    assert results["eave"] == pytest.approx(100.0, rel=1e-3)
    assert results["hip"] == pytest.approx(106.066, rel=1e-3)
    assert results["rake"] == pytest.approx(111.803, rel=1e-3)

    # Second overlapping 100 LF ridge right on top of the first ridge must NOT double count!
    cond_r = http.post("/projects/p1/classifications", json={"name": "Shared Ridge", "kind": "linear", "trade": "roofing", "tag": "ridge"}).json()
    item_r2 = http.post("/sheets/s1/items?trade=roofing", json={"classification_id": cond_r["id"], "kind": "linear", "points": [[0.0, 100.0], [1875.0, 100.0]]}).json()
    res2 = http.patch(
        f"/trades/roofing/items/{item_r2['id']}/config",
        json={"pitch": "6:12", "waste_pct_override": 0.0, "waste_confirmed": True},
    ).json()
    assert res2["calculations"][0]["total_quantity"] == pytest.approx(0.0, abs=1e-2)


def test_issue7_issue8_zero_default_waste_and_pending_excluded_from_boq(calc_world):
    http, _ = calc_world
    _, item = _create_roof_cond_and_item(
        http, name="Field Roof", tag="roof_field", kind="area",
        points=[[0.0, 0.0], [187.5, 0.0], [187.5, 187.5], [0.0, 187.5]],
    )
    boq = http.get("/trades/roofing/projects/p1/boq").json()
    ln = boq["lines"][0]
    assert ln["calc_status"] == "pending"
    assert "unconfirmed_waste" in ln["pending_reasons"]
    assert ln["waste_pct"] is None  # Issue 8: NO silent 10% or 5% default
    assert ln["order_quantity"] is None
    assert boq["summary"]["final_approved_totals"] == {}  # Issue 7: pending never in final totals


def test_downspout_soffit_etr_and_crush_under_ac(calc_world):
    http, sessions = calc_world
    # 1. Downspout: height 20 FT x count 4 EA = 80 LF
    _, ds = _create_roof_cond_and_item(
        http, name="Downspouts", tag="downspout", kind="count",
        points=[[50, 50], [100, 50], [150, 50], [200, 50]],
    )
    res_ds = http.patch(
        f"/trades/roofing/items/{ds['id']}/config",
        json={"downspout_height_ft": 20.0, "waste_pct_override": 0.0, "waste_confirmed": True},
    ).json()
    calcs_ds = {c["component_key"]: c for c in res_ds["calculations"]}
    assert calcs_ds["base"]["gross_quantity"] == pytest.approx(4.0)
    assert calcs_ds["base"]["unit"] == "LF" and calcs_ds["base"]["total_quantity"] == pytest.approx(80.0)

    # 2. Soffit: 100 LF x overhang 2.0 FT = 200 SF (after confirming soffit_unit)
    with sessions() as db:
        _confirm_rule(db, "soffit_unit", "SF", "SF")
        db.commit()
    _, sf = _create_roof_cond_and_item(
        http, name="Front Soffit", tag="soffit", kind="linear",
        points=[[0.0, 200.0], [1875.0, 200.0]],
    )
    res_sf = http.patch(
        f"/trades/roofing/items/{sf['id']}/config",
        json={"overhang_width_ft": 2.0, "waste_pct_override": 0.0, "waste_confirmed": True},
    ).json()
    assert res_sf["calculations"][0]["unit"] == "SF"
    assert res_sf["calculations"][0]["total_quantity"] == pytest.approx(200.0, rel=1e-3)

    # 3. Crush under AC -> must stay pending until crush_under_ac_product_unit is confirmed
    _, ac = _create_roof_cond_and_item(
        http, name="Crush Under AC", tag="crush_under_ac", kind="count",
        points=[[300, 300], [320, 320]],
    )
    res_ac = http.patch(
        f"/trades/roofing/items/{ac['id']}/config",
        json={"waste_pct_override": 0.0, "waste_confirmed": True},
    ).json()
    assert res_ac["calculations"][0]["calc_status"] == "pending"
    assert "unconfirmed_rule:crush_under_ac_product_unit" in res_ac["calculations"][0]["pending_reasons"]

    # 4. Existing-to-remain scope excluded from final_approved_totals & order quantities
    _, etr = _create_roof_cond_and_item(
        http, name="Existing Roof", tag="roof_field", kind="area",
        points=[[0.0, 0.0], [187.5, 0.0], [187.5, 187.5], [0.0, 187.5]],
    )
    http.patch(
        f"/trades/roofing/items/{etr['id']}/config",
        json={"scope": "existing_to_remain", "waste_pct_override": 0.0, "waste_confirmed": True},
    )
    boq = http.get("/trades/roofing/projects/p1/boq").json()
    etr_line = [ln for ln in boq["lines"] if ln["item_id"] == etr["id"]][0]
    assert etr_line["is_existing_to_remain"] is True
    assert etr_line["include_in_approved_totals"] is False
    assert etr_line["order_quantity"] is None
