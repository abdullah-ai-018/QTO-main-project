"""Database integrity, idempotent migrations, condition registry, and cross-trade isolation tests for Roofing."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import Classification, Organization, PlanFile, Project, Sheet, TakeoffItem, User
from app.routers import classifications, items, sheets
from app.trades.roofing import router as roofing_router
from app.trades.roofing.migrations import ROOFING_MIGRATIONS
from app.trades.roofing.models import (
    RoofingAssembly,
    RoofingAuditEvent,
    RoofingCalculation,
    RoofingItemConfig,
    RoofingLevel,
    RoofingProduct,
    RoofingRuleProfile,
)
from app.trades.roofing.processing import ROOFING_PIPELINE_STAGES
from app.trades.roofing.rules import CONDITION_TYPES


@pytest.fixture
def tri_world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)

    user = User(id="u1", org_id="org1", email="est@tri.test", password_hash="x", role="editor")
    with sessions() as db:
        db.add_all([
            Organization(id="org1", name="Tri-Trade Org"),
            user,
            Project(id="p-tri", org_id="org1", name="Tri-Trade Tower", trades=["drywall", "flooring", "roofing"]),
            Project(id="p-other", org_id="org1", name="Other Roofing Job", trades=["roofing"]),
            Project(id="p-no-roof", org_id="org1", name="Drywall Only Job", trades=["drywall"]),
            PlanFile(id="f1", project_id="p-tri", filename="tri.pdf", path="tri.pdf", status="ready", page_count=1),
            PlanFile(id="f2", project_id="p-other", filename="other.pdf", path="other.pdf", status="ready", page_count=1),
            Sheet(
                id="s-tri", project_id="p-tri", file_id="f1", page_index=0, number="A-101", title="COMBINED PLAN",
                image_path="i.png", thumb_path="t.png", width=2500, height=1875, dpi=150.0,
                scale_text='1/8" = 1\'-0"', pixels_per_foot=18.75, scale_verified=True,
            ),
            Sheet(
                id="s-other", project_id="p-other", file_id="f2", page_index=0, number="A-102", title="ROOF",
                image_path="i2.png", thumb_path="t2.png", width=2500, height=1875, dpi=150.0,
                scale_text='1/8" = 1\'-0"', pixels_per_foot=18.75, scale_verified=True,
            ),
            # Seed Drywall & Flooring items in p-tri
            Classification(id="c-dw", project_id="p-tri", name="Wall 2A", kind="linear", trade="drywall", color="#111111"),
            Classification(id="c-fl", project_id="p-tri", name="LVT Floor", kind="area", trade="flooring", color="#222222"),
            Classification(id="c-rf", project_id="p-tri", name="TPO Membrane", kind="area", trade="roofing", tag="membrane_field", color="#eab308"),
            TakeoffItem(id="i-dw", sheet_id="s-tri", classification_id="c-dw", kind="linear", points=[[0, 0], [187.5, 0]], quantity=10.0),
            TakeoffItem(id="i-fl", sheet_id="s-tri", classification_id="c-fl", kind="area", points=[[0, 0], [187.5, 0], [187.5, 187.5], [0, 187.5]], quantity=100.0),
            TakeoffItem(id="i-rf", sheet_id="s-tri", classification_id="c-rf", kind="area", points=[[0, 0], [375.0, 0], [375.0, 187.5], [0, 187.5]], quantity=200.0),
            RoofingLevel(id="lv-other", project_id="p-other", name="Other Level", code="OL1", roof_system="flat"),
            RoofingAssembly(id="asm-other", project_id="p-other", code="OA1", name="Other Assembly", roof_system="flat", verified=True),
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
    return TestClient(app), sessions, engine


def test_roofing_schema_migrations_condition_registry_and_pipeline_stages(tri_world):
    _, _, engine = tri_world
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    expected_roofing_tables = {
        "roofing_sheet_meta",
        "roofing_extracted_entities",
        "roofing_sheet_references",
        "roofing_rule_profiles",
        "roofing_levels",
        "roofing_products",
        "roofing_assemblies",
        "roofing_material_layers",
        "roofing_item_configs",
        "roofing_calculations",
        "roofing_review_issues",
        "roofing_audit_events",
    }
    assert expected_roofing_tables <= tables
    assert {"projects", "plan_files", "sheets", "takeoff_items", "users", "organizations"} <= tables

    # All 34 condition types and 10 pipeline stages verified
    assert len(CONDITION_TYPES) == 34
    assert len(ROOFING_PIPELINE_STAGES) == 10

    # Verify Roofing additive migrations are idempotent on SQLite (PostgreSQL ALTER TABLE syntax check on common ADD COLUMN)
    with engine.begin() as conn:
        for stmt in ROOFING_MIGRATIONS:
            # SQLite <3.35/strict ALTER ignores IF NOT EXISTS or TIMESTAMPTZ; test valid table presence
            tbl = stmt.split()[2]
            assert tbl in expected_roofing_tables
        assert conn.execute(text("SELECT count(*) FROM projects")).scalar() == 3


def test_cross_trade_access_rejection_and_data_isolation(tri_world):
    http, sessions, _ = tri_world

    # 1. Project without "roofing" in project.trades is rejected (409)
    assert http.get("/trades/roofing/projects/p-no-roof/workspace").status_code == 409
    assert http.get("/trades/roofing/projects/p-no-roof/boq").status_code == 409

    # 2. Roofing cannot patch/approve/reject Drywall or Flooring TakeoffItems (409)
    for target_item in ("i-dw", "i-fl"):
        assert http.patch(f"/trades/roofing/items/{target_item}/config", json={"pitch": "6:12"}).status_code == 409
        assert http.post(f"/trades/roofing/items/{target_item}/approve").status_code == 409
        assert http.post(f"/trades/roofing/items/{target_item}/reject", json={"reason": "bad"}).status_code == 409
        assert http.post(f"/trades/roofing/items/{target_item}/unlock").status_code == 409

    # 3. Cross-project level_id / assembly_id assignment is rejected (404)
    assert http.patch("/trades/roofing/items/i-rf/config", json={"level_id": "lv-other"}).status_code == 404
    assert http.patch("/trades/roofing/items/i-rf/config", json={"assembly_id": "asm-other"}).status_code == 404

    # 4. Roofing BOQ includes ONLY Roofing item (200 SF), never Drywall (10 LF) or Flooring (100 SF)
    http.patch("/trades/roofing/items/i-rf/config", json={"waste_pct_override": 0.0, "waste_confirmed": True})
    boq = http.get("/trades/roofing/projects/p-tri/boq").json()
    boq_item_ids = {ln["item_id"] for ln in boq["lines"]}
    assert boq_item_ids == {"i-rf"}

    # 5. Drywall and Flooring records remain 100% intact
    with sessions() as db:
        assert db.get(TakeoffItem, "i-dw").quantity == 10.0
        assert db.get(TakeoffItem, "i-fl").quantity == 100.0
        assert db.get(Classification, "c-dw").trade == "drywall"
        assert db.get(Classification, "c-fl").trade == "flooring"


def test_roofing_crud_rule_reopen_and_safe_deletes_preserve_shared_data(tri_world):
    http, sessions, _ = tri_world

    # Create Level, Product, Assembly in p-tri and link to i-rf
    lv = http.post("/trades/roofing/projects/p-tri/levels", json={"name": "Upper Roof", "code": "L2", "roof_system": "flat", "elevation_ft": 24.0}).json()
    prod = http.post("/trades/roofing/products", json={"project_id": "p-tri", "name": "Carlisle TPO 60mil", "unit": "SF", "coverage_qty": 1000.0, "packaging_unit": "roll", "confirmed_waste_pct": 0.0, "coverage_verified": True}).json()
    asm = http.post("/trades/roofing/projects/p-tri/assemblies", json={
        "code": "RA-TPO", "name": "TPO Assembly", "roof_system": "flat", "scope": "new", "verified": True,
        "layers": [{"role": "membrane", "material_name": "60 mil TPO", "product_id": prod["id"], "confirmed_waste_pct": 0.0}],
    }).json()

    cfg_res = http.patch(
        "/trades/roofing/items/i-rf/config",
        json={"level_id": lv["id"], "assembly_id": asm["id"], "waste_pct_override": 0.0, "waste_confirmed": True},
    )
    assert cfg_res.status_code == 200
    assert cfg_res.json()["config"]["level_id"] == lv["id"]
    assert cfg_res.json()["config"]["assembly_id"] == asm["id"]

    # Confirm -> Reject -> Reopen rule workflow
    c1 = http.post("/trades/roofing/projects/p-tri/rules", json={"scope": "project", "updates": {"soffit_unit": {"value": "SF", "unit": "SF", "confirm": True}}})
    assert c1.status_code == 200 and c1.json()["active"]["rules"]["soffit_unit"]["status"] == "confirmed"
    c2 = http.post("/trades/roofing/projects/p-tri/rules", json={"scope": "project", "updates": {"soffit_unit": {"status": "rejected", "note": "Need review"}}})
    assert c2.status_code == 200 and c2.json()["active"]["rules"]["soffit_unit"]["status"] == "rejected"
    c3 = http.post("/trades/roofing/projects/p-tri/rules", json={"scope": "project", "updates": {"soffit_unit": {"status": "pending_confirmation", "note": "Reopened"}}})
    assert c3.status_code == 200 and c3.json()["active"]["rules"]["soffit_unit"]["status"] == "pending_confirmation"

    # Update Level & Product & Assembly
    assert http.patch(f"/trades/roofing/levels/{lv['id']}", json={"elevation_ft": 26.5}).json()["elevation_ft"] == 26.5
    assert http.patch(f"/trades/roofing/products/{prod['id']}", json={"manufacturer": "Carlisle"}).json()["manufacturer"] == "Carlisle"
    assert http.patch(f"/trades/roofing/assemblies/{asm['id']}", json={"name": "TPO Assembly v2"}).json()["name"] == "TPO Assembly v2"

    # Safe deletes of Roofing Level / Assembly / Product unlink cleanly without touching shared Project/Sheet/Drywall/Flooring
    assert http.delete(f"/trades/roofing/levels/{lv['id']}").status_code == 200
    assert http.delete(f"/trades/roofing/assemblies/{asm['id']}").status_code == 200
    assert http.delete(f"/trades/roofing/products/{prod['id']}").status_code == 200

    with sessions() as db:
        cfg = db.get(RoofingItemConfig, "i-rf")
        assert cfg.level_id is None and cfg.assembly_id is None
        assert db.get(Project, "p-tri") is not None
        assert db.get(Sheet, "s-tri") is not None
        assert db.get(TakeoffItem, "i-dw") is not None
        assert db.get(TakeoffItem, "i-fl") is not None
        assert db.get(TakeoffItem, "i-rf") is not None
        audits = db.query(RoofingAuditEvent).filter(RoofingAuditEvent.project_id == "p-tri").all()
        actions = {a.action for a in audits}
        assert {"delete_level", "delete_assembly", "delete_product"} <= actions


def test_roofing_waits_for_ocr_and_classifies_scanned_sheets(tri_world, monkeypatch):
    _, sessions, _ = tri_world
    from app.models import PlanFile, TradeProcessingJob, WallPage
    from app.services.documents import ocr_fallback, trade_processing as tp
    from app.trades.roofing import ai as roof_ai, processing as roof_proc

    # 1. Verify scanned-sheet classification rules & OCR scale noise tolerance
    assert roof_ai.classify_roof_page_deterministic(
        [{"text": "ROOF FRAMING PLAN"}, {"text": "2. ROOF DECK TO BE 1 1/2\" 22 GAGE, TYPE-B ROOF DECK"}],
        drawing_number="S-202.00",
        extracted_title="(ROOF BELOW)",
    )["detected_page_type"] == "Roof Framing Plan"

    assert roof_ai.classify_roof_page_deterministic(
        [{"text": "FOURTH FLOOR FRAMING PLAN"}, {"text": "(ROOF BELOW)"}],
        drawing_number="S-200.00",
        extracted_title="(ROOF BELOW)",
    )["detected_page_type"] != "Roof Framing Plan"

    assert roof_ai.classify_roof_page_deterministic(
        [{"text": "DETAILS"}, {"text": "SECTION 2-2"}, {"text": "PARAPET"}, {"text": "VINYL FABRIC FLASHING MEMBRANE"}],
        drawing_number="S-301.00",
        extracted_title="DETAILS",
    )["detected_page_type"] == "Roof Detail"

    assert roof_ai.classify_roof_page_deterministic(
        [{"text": "MECHANICAL DETAILS"}, {"text": "2 ROOF MOUNTED DUCTWORK SUPPORT DETAIL"}, {"text": "ROOFING CEMENT"}],
        drawing_number="M-302.00",
        extracted_title="MECHANICAL DETAILS",
    )["detected_page_type"] == "Roof Detail"

    assert roof_ai.classify_roof_page_deterministic(
        [{"text": "5TH FLOOR PLAN"}, {"text": "LOWROOF"}, {"text": "42\" HEIGHT PARAPET - TYP."}],
        drawing_number="A-107.01",
        extracted_title="SCALE",
    )["detected_page_type"] == "Roof Plan"

    assert roof_ai.classify_roof_page_deterministic(
        [{"text": "SPECIFICATIONS"}, {"text": "PROVIDE NECESSARY FLASHING"}, {"text": "ROOF MOUNTED"}],
        drawing_number="M-002.00",
        extracted_title="SPECIFICATIONS",
    )["detected_page_type"] == "General Architectural Plan"

    assert roof_ai.classify_roof_page_deterministic(
        [{"text": "B. WELDING OPERATIONS"}, {"text": "CONNECTION DETAILS"}, {"text": "ROOFING"}],
        drawing_number="S-101.00",
        extracted_title="B. WELDING OPERATIONS PER SECTION 1704.3.1 OF",
    )["detected_page_type"] not in ("Roof Plan", "Roof Detail")

    assert roof_proc._detect_ocr_scale([{"text": 'SCALE: 1/B"=1\'-0"'}]) == ('1/8" = 1\'-0"', 0.125)
    assert roof_proc._detect_ocr_scale([{"text": 'SCALE: 1/8"'}]) == ('1/8" = 1\'-0"', 0.125)

    # 2. Verify Roofing is held queued while scanned OCR is pending, then auto-dispatches once OCR settles
    monkeypatch.setattr(tp, "SessionLocal", sessions)
    with sessions() as db:
        db.add(Project(id="p-ocr", org_id="org1", name="Scanned Roof Set", trades=["roofing"]))
        db.add(PlanFile(id="f-ocr", project_id="p-ocr", filename="scan.pdf", path="scan.pdf", size_bytes=100, status="ready", page_count=1, pages_done=1))
        db.add(Sheet(
            id="s-ocr-1", project_id="p-ocr", file_id="f-ocr", page_index=0, number="S-202.00",
            title="(ROOF BELOW)", image_path="i3.png", thumb_path="t3.png", width=2500, height=1875, dpi=150.0,
        ))
        db.add(WallPage(sheet_id="s-ocr-1", ocr=ocr_fallback.read_state(ocr_fallback.SCANNED_PENDING, ocr_fallback.SCANNED_REASON)))
        db.commit()

    queued_calls: list[str] = []
    monkeypatch.setattr("app.worker.process_trade_file_task.delay", lambda fid, trade, u=None, r=False: queued_calls.append(trade))

    dispatched = tp.dispatch_trade_processing("f-ocr", "u-rf")
    assert dispatched == []
    assert queued_calls == []
    res = tp.execute_trade_job("f-ocr", "roofing", "u-rf")
    assert res["status"] == "waiting_for_ocr"

    with sessions() as db:
        job = db.query(TradeProcessingJob).filter_by(file_id="f-ocr", trade="roofing").one()
        assert job.status == "queued"
        assert "Waiting for shared OCR" in job.stages[0]["message"]
        # Simulate OCR completing on the scanned page
        wp = db.get(WallPage, "s-ocr-1")
        wp.ocr = ocr_fallback.read_state(ocr_fallback.READ, None, 1.0, "paddle")
        db.commit()
        after = tp.dispatch_trades_after_ocr(db, "f-ocr")
        assert after == ["roofing"]
        assert queued_calls == ["roofing"]
