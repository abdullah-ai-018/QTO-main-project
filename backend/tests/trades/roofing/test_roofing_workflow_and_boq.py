"""End-to-end Roofing workflow, multi-trade isolation, PDF processing, AI fallback honesty, BOQ & 9-sheet Excel tests."""

from __future__ import annotations

import io
from pathlib import Path

import fitz
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import (
    Classification,
    OpenQuestion,
    Organization,
    PlanFile,
    Project,
    ProjectFact,
    Sheet,
    TakeoffItem,
    User,
)
from app.routers import classifications, items, reports, sheets
from app.services.ai.llm import AIError
from app.trades.roofing import MODULE as ROOFING_MODULE
from app.trades.roofing import processing as roof_proc
from app.trades.roofing import router as roofing_router
from app.trades.roofing.models import RoofingReviewIssue


def _make_sample_roof_pdf(path: Path) -> None:
    doc = fitz.open()
    # Page 1: REV 1 Roof Plan
    p1 = doc.new_page(width=1200, height=900)
    p1.insert_text((80, 100), "A-101 MAIN ROOF PLAN  SCALE: 1/8\" = 1'-0\"  REV 1")
    p1.insert_text((120, 220), "60 MIL TPO MEMBRANE OVER R-30 POLYISO INSULATION  SLOPE 1/4\" / 1'-0\"")
    p1.insert_text((120, 260), "ROOF DRAIN RD-1  SECTION A/A-301  PARAPET WALL COPING")
    # Page 2: REV 2 superseding A-101
    p2 = doc.new_page(width=1200, height=900)
    p2.insert_text((80, 100), "A-101 MAIN ROOF PLAN  SCALE: 1/8\" = 1'-0\"  REV 2")
    p2.insert_text((120, 220), "60 MIL TPO MEMBRANE OVER R-30 POLYISO  SEE SECTION A/A-301")
    # Page 3: Building Section A-301 with parapet datums
    p3 = doc.new_page(width=1200, height=900)
    p3.insert_text((80, 100), "A-301 BUILDING SECTION A")
    p3.insert_text((200, 200), "PARAPET")
    p3.insert_text((320, 200), "EL. 55.50'")
    p3.insert_text((200, 300), "ROOF")
    p3.insert_text((320, 300), "EL. 52.00'")
    doc.save(str(path))
    doc.close()


@pytest.fixture
def multi_world(tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)

    pdf_path = tmp_path / "sample_roof.pdf"
    _make_sample_roof_pdf(pdf_path)

    user = User(id="u1", org_id="org1", email="est@roof.test", password_hash="x", role="editor")
    with sessions() as db:
        db.add_all([
            Organization(id="org1", name="MultiTrade Org"),
            user,
            Project(id="p1", org_id="org1", name="Tri-Trade Complex", trades=["drywall", "flooring", "roofing"]),
            PlanFile(id="f1", project_id="p1", filename="sample_roof.pdf", path=str(pdf_path), status="ready", page_count=3),
            Sheet(
                id="s1", project_id="p1", file_id="f1", page_index=0, number="A-101", title="MAIN ROOF PLAN",
                image_path=str(tmp_path / "p1.png"), thumb_path=str(tmp_path / "t1.png"),
                width=2500, height=1875, dpi=150.0, scale_text='1/8" = 1\'-0"', pixels_per_foot=18.75, scale_verified=True,
            ),
            Sheet(
                id="s2", project_id="p1", file_id="f1", page_index=1, number="A-101", title="MAIN ROOF PLAN REV 2",
                image_path=str(tmp_path / "p2.png"), thumb_path=str(tmp_path / "t2.png"),
                width=2500, height=1875, dpi=150.0, scale_text='1/8" = 1\'-0"', pixels_per_foot=18.75, scale_verified=True,
            ),
            Sheet(
                id="s3", project_id="p1", file_id="f1", page_index=2, number="A-301", title="BUILDING SECTION A",
                image_path=str(tmp_path / "p3.png"), thumb_path=str(tmp_path / "t3.png"),
                width=2500, height=1875, dpi=150.0,
            ),
            # Seed Drywall and Flooring rows to verify zero cross-trade contamination
            Classification(id="cd1", project_id="p1", name="Wall Type A", kind="linear", trade="drywall", color="#111111"),
            Classification(id="cf1", project_id="p1", name="LVT Floor", kind="area", trade="flooring", color="#222222"),
            TakeoffItem(id="id1", sheet_id="s2", classification_id="cd1", kind="linear", points=[[0, 0], [187.5, 0]], quantity=10.0),
            TakeoffItem(id="if1", sheet_id="s2", classification_id="cf1", kind="area", points=[[0, 0], [187.5, 0], [187.5, 187.5]], quantity=50.0),
        ])
        db.commit()

    app = FastAPI()
    for mod in (classifications, items, sheets, reports, roofing_router):
        app.include_router(mod.router)

    def _db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _db
    return TestClient(app), sessions


def test_shared_pdf_processing_cross_sheet_refs_and_revision_precedence(multi_world):
    http, sessions = multi_world
    assert ROOFING_MODULE.processing_steps is None

    with sessions() as db:
        metas = roof_proc.process_project_sheets(db, "p1", file_id="f1", actor_email="est@roof.test")
        db.commit()
        assert len(metas) == 3

    ws = http.get("/trades/roofing/projects/p1/workspace").json()
    meta_by_sid = {m["sheet_id"]: m for m in ws["sheets_meta"]}
    assert meta_by_sid["s1"]["is_superseded"] is True
    assert meta_by_sid["s1"]["superseded_by_sheet_id"] == "s2"
    assert meta_by_sid["s2"]["is_superseded"] is False
    assert meta_by_sid["s3"]["detected_page_type"] == "Building Section"

    # Cross-sheet ref A/A-301 from s2 -> s3 resolved, and parapet height 3.5 ft derived from EL 55.50 - EL 52.00
    assert any(r["target_sheet_id"] == "s3" and r["status"] == "resolved" for r in ws["references"])
    assert any(e["entity_type"] == "parapet_height" and e["details"].get("height_ft") == pytest.approx(3.5) for e in ws["entities"])

    # Facts & open questions strictly namespaced under roofing.* and trade="roofing"
    with sessions() as db:
        facts = db.query(ProjectFact).filter(ProjectFact.project_id == "p1").all()
        assert all(f.key.startswith("roofing.") for f in facts)
        qs = db.query(OpenQuestion).filter(OpenQuestion.project_id == "p1").all()
        assert all(q.trade == "roofing" for q in qs)


def test_trade_isolation_and_full_boq_and_9_sheet_excel_export(multi_world):
    http, sessions = multi_world
    with sessions() as db:
        roof_proc.process_project_sheets(db, "p1", file_id="f1")
        db.commit()

    # Create verified roofing product + verified assembly + level + rules + approved roof plane
    prod = http.post(
        "/trades/roofing/products",
        json={
            "project_id": "p1", "name": "60 mil TPO Roll", "category": "membrane", "manufacturer": "Carlisle",
            "unit": "SF", "coverage_qty": 1000.0, "coverage_unit": "SF", "packaging_unit": "roll",
            "confirmed_waste_pct": 5.0, "coverage_verified": True,
        },
    ).json()
    lvl = http.post(
        "/trades/roofing/projects/p1/levels",
        json={"name": "Main Flat Roof", "code": "L1", "roof_system": "flat", "parapet_height_ft": 3.5},
    ).json()
    asm = http.post(
        "/trades/roofing/projects/p1/assemblies",
        json={
            "code": "RA-1", "name": "60 mil TPO System", "roof_system": "flat", "verified": True,
            "layers": [
                {"role": "membrane", "material_name": "60 mil TPO Membrane", "product_id": prod["id"], "confirmed_waste_pct": 5.0},
            ],
        },
    ).json()
    cond_r = http.post(
        "/projects/p1/classifications",
        json={"name": "TPO Field", "kind": "area", "trade": "roofing", "tag": "roof_field", "color": "#d97706"},
    ).json()
    item_r = http.post(
        "/sheets/s2/items?trade=roofing",
        json={"classification_id": cond_r["id"], "kind": "area", "points": [[0, 0], [1875, 0], [1875, 187.5], [0, 187.5]]},  # 100 x 10 = 1000 SF
    ).json()
    http.patch(
        f"/trades/roofing/items/{item_r['id']}/config",
        json={"level_id": lvl["id"], "assembly_id": asm["id"], "waste_pct_override": 5.0, "waste_confirmed": True},
    )
    app_res = http.post(f"/trades/roofing/items/{item_r['id']}/approve")
    assert app_res.status_code == 200

    # Also verify: (a) unverified coverage blocks order_quantity, (b) demo is on Demolition tab, (c) pending is on Pending tab
    unver_prod = http.post(
        "/trades/roofing/products",
        json={
            "project_id": "p1", "name": "Unverified Iso Board", "category": "insulation",
            "unit": "SF", "coverage_qty": 32.0, "packaging_unit": "board",
            "confirmed_waste_pct": 5.0, "coverage_verified": False,
        },
    ).json()
    unver_asm = http.post(
        "/trades/roofing/projects/p1/assemblies",
        json={
            "code": "RA-UNV", "name": "Unverified Coverage Iso", "roof_system": "flat", "verified": True,
            "layers": [{"role": "insulation", "material_name": "Iso Layer", "product_id": unver_prod["id"], "confirmed_waste_pct": 5.0}],
        },
    ).json()
    item_unv = http.post(
        "/sheets/s2/items?trade=roofing",
        json={"classification_id": cond_r["id"], "kind": "area", "points": [[0, 0], [187.5, 0], [187.5, 187.5], [0, 187.5]]},
    ).json()
    http.patch(
        f"/trades/roofing/items/{item_unv['id']}/config",
        json={"assembly_id": unver_asm["id"], "waste_pct_override": 5.0, "waste_confirmed": True},
    )

    cond_demo = http.post(
        "/projects/p1/classifications",
        json={"name": "Tear-off Existing Roof", "kind": "area", "trade": "roofing", "tag": "tear_off", "color": "#dc2626"},
    ).json()
    item_demo = http.post(
        "/sheets/s2/items?trade=roofing",
        json={"classification_id": cond_demo["id"], "kind": "area", "points": [[0, 0], [187.5, 0], [187.5, 187.5], [0, 187.5]]},
    ).json()
    http.patch(
        f"/trades/roofing/items/{item_demo['id']}/config",
        json={"scope": "demo", "waste_pct_override": 0.0, "waste_confirmed": True},
    )

    # Drywall & Flooring queries never leak Roofing items
    assert [c["id"] for c in http.get("/projects/p1/classifications?trade=drywall").json()] == ["cd1"]
    assert [c["id"] for c in http.get("/projects/p1/classifications?trade=flooring").json()] == ["cf1"]
    assert [i["id"] for i in http.get("/sheets/s2/items?trade=drywall").json()] == ["id1"]
    assert set(i["id"] for i in http.get("/sheets/s2/items?trade=roofing").json()) == {item_r["id"], item_unv["id"], item_demo["id"]}

    # Verify BOQ + 9-sheet Excel export (approved 1050 + demo 100 = 1150 SF; unverified coverage stays pending with order_quantity=None)
    boq = http.get("/trades/roofing/projects/p1/boq").json()
    assert boq["summary"]["approved_items"] == 1
    assert boq["summary"]["final_approved_totals"]["SF"] == pytest.approx(1150.0, rel=1e-3)
    unv_lines = [ln for ln in boq["lines"] if ln["item_id"] == item_unv["id"] and ln["component_key"].startswith("layer:")]
    assert unv_lines and unv_lines[0]["is_pending"] is True and unv_lines[0]["order_quantity"] is None
    demo_lines = [ln for ln in boq["lines"] if ln["item_id"] == item_demo["id"]]
    assert demo_lines and demo_lines[0]["category"] == "Demolition and Disposal" and demo_lines[0]["scope"] == "demo"

    xlsx_resp = http.get("/projects/p1/export.xlsx?trade=roofing")
    assert xlsx_resp.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_resp.content))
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
    # Inspect actual Excel cell values across sheets
    flat_vals = "\n".join(str(cell) for row in wb["Flat Roof BOQ"].iter_rows(values_only=True) for cell in row if cell is not None)
    assert "RA-1: 60 mil TPO Membrane" in flat_vals and "1050" in flat_vals
    demo_vals = "\n".join(str(cell) for row in wb["Demolition"].iter_rows(values_only=True) for cell in row if cell is not None)
    assert "Tear-off Existing Roof" in demo_vals
    pend_vals = "\n".join(str(cell) for row in wb["Pending & Unverified"].iter_rows(values_only=True) for cell in row if cell is not None)
    assert "Iso Layer" in pend_vals
    trace_vals = "\n".join(str(cell) for row in wb["Calculation Traceability"].iter_rows(values_only=True) for cell in row if cell is not None)
    assert "ceil(" in trace_vals
    rules_vals = "\n".join(str(cell) for row in wb["Company Rules & Assumptions"].iter_rows(values_only=True) for cell in row if cell is not None)
    assert "PENDING CONFIRMATION" in rules_vals

    all_xlsx = http.get("/projects/p1/export.xlsx?trade=all")
    assert all_xlsx.status_code == 200
    wb_all = load_workbook(io.BytesIO(all_xlsx.content))
    assert "Roofing" in wb_all.sheetnames and "Drywall" in wb_all.sheetnames and "Flooring" in wb_all.sheetnames


def test_ai_402_failure_honesty_never_masked_by_fallback(multi_world, monkeypatch, tmp_path):
    http, sessions = multi_world
    img_path = tmp_path / "p2.png"
    from PIL import Image
    Image.new("RGB", (400, 300), "white").save(img_path)

    with sessions() as db:
        roof_proc.process_project_sheets(db, "p1", file_id="f1")
        db.commit()

    monkeypatch.setattr(settings, "ai_mock", False)
    monkeypatch.setattr(settings, "typesafe_api_key", "fake-jev-key")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    from app.services.ai import vision_providers as vp

    def _boom_402(*args, **kwargs):
        raise AIError("The Jev account is out of credit.")

    monkeypatch.setattr(vp, "ask_jev", _boom_402)

    resp = http.post(
        "/trades/roofing/sheets/s2/interpret-marking",
        json={"points": [[120, 210], [220, 210]], "kind": "linear", "tool": "linear"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ai_status"] == "payment_required"
    assert body["ai_error_code"] == "jev_payment_required"
    assert body["requires_confirmation"] is True

    an_resp = http.post("/trades/roofing/sheets/s2/analyze", json={"use_ai": True})
    assert an_resp.status_code == 200
    assert an_resp.json()["ai_status"] == "payment_required"
    with sessions() as db:
        err_issues = db.query(RoofingReviewIssue).filter(RoofingReviewIssue.issue_type == "ai_provider_error").all()
        assert len(err_issues) >= 1
