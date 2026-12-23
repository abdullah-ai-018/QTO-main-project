"""Backend tests for Trade-Aware Plan Processing (Drywall, Flooring, Roofing):

- Shared PDF work runs once; only selected trades run.
- Drywall (6 stages), Flooring (6 stages), Roofing (8 stages) persist real stage states & identified sheets.
- Failure in one trade isolates failure to that trade only; working trades remain accessible (`ready_to_open=True`).
- Retry retries only the failed trade without duplicating shared work or resetting completed trades.
- Irrelevant PDF yields explicit `warning` status instead of fabricating sheets or takeoff items.
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import context_db
from app.core.auth import get_current_user
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import (
    OpenQuestion,
    Organization,
    PlanFile,
    Project,
    ProjectFact,
    Sheet,
    TradeProcessingJob,
    User,
    WallPage,
)
from app.routers import files as files_router
from app.routers import projects as projects_router
from app.services.context import store
from app.services.documents import trade_processing as tp
from app.trades.roofing.models import RoofingSheetMeta


@pytest.fixture
def proc_env(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    secondary = sessionmaker(expire_on_commit=False)
    monkeypatch.setattr(settings, "context_database_url", f"sqlite:///{(tmp_path / 'context.db').as_posix()}")
    monkeypatch.setattr(context_db, "_engine", None)
    monkeypatch.setattr(context_db, "ContextSessionLocal", secondary)
    assert context_db.init_context_database()

    monkeypatch.setattr(tp, "SessionLocal", sessions)
    monkeypatch.setattr(tp, "task_lock", lambda *a, **kw: "lock-tok")
    monkeypatch.setattr(tp, "release_task_lock", lambda *a, **kw: None)

    user = User(id="u1", org_id="org1", email="est@trade.test", password_hash="x", role="editor")
    with sessions.begin() as db:
        db.add_all([Organization(id="org1", name="Test Org"), user])

    app = FastAPI()
    app.include_router(projects_router.router)
    app.include_router(files_router.router)

    def _db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = _db
    return TestClient(app), sessions, secondary, tmp_path


def _seed_rendered_pdf(
    sessions,
    secondary,
    tmp_path: Path,
    *,
    project_id: str,
    file_id: str,
    trades: list[str],
    pages: list[tuple[str, str, str]],
) -> None:
    pdf_path = tmp_path / f"{file_id}.pdf"
    doc = fitz.open()
    for _num, _title, body in pages:
        p = doc.new_page(width=1200, height=900)
        p.insert_text((80, 100), body)
    doc.save(str(pdf_path))
    doc.close()

    with sessions.begin() as db:
        db.add(Project(id=project_id, org_id="org1", name=f"Proj {project_id}", trades=trades))
        db.add(PlanFile(id=file_id, project_id=project_id, filename=f"{file_id}.pdf", path=str(pdf_path), status="ready", page_count=len(pages), pages_done=len(pages)))
        for idx, (num, title, _body) in enumerate(pages):
            sid = f"{file_id}-s{idx}"
            db.add(Sheet(id=sid, project_id=project_id, file_id=file_id, page_index=idx, number=num, title=title,
                         image_path=str(tmp_path / f"{sid}.png"), thumb_path=str(tmp_path / f"{sid}t.png"),
                         width=1200, height=900, dpi=150.0))
            db.add(WallPage(sheet_id=sid, classification={"kind": "floor_plan"} if "FLOOR PLAN" in title else {"kind": "other"}))

    with secondary() as ctx:
        store.ensure_document(ctx, document_id=file_id, project_id=project_id, filename=f"{file_id}.pdf",
                              page_count=len(pages), original_path=str(pdf_path), metadata={})
        for idx, (num, title, _body) in enumerate(pages):
            store.save_page_context(ctx, document_id=file_id, page_id=f"{file_id}-s{idx}", page_number=idx + 1,
                                    sheet_number=num, title=title, width=1200, height=900, dpi=150, status=store.PAGE_OK, error=None)
        ctx.commit()


@pytest.mark.parametrize("trade, expected_stages", [
    ("drywall", 6),
    ("flooring", 6),
    ("roofing", 10),
])
def test_single_trade_executes_only_its_own_stages(proc_env, monkeypatch, trade, expected_stages):
    http, sessions, secondary, tmp_path = proc_env
    pid, fid = f"p-{trade}", f"f-{trade}"
    _seed_rendered_pdf(
        sessions, secondary, tmp_path,
        project_id=pid, file_id=fid, trades=[trade],
        pages=[
            ("A-101", "FIRST FLOOR PLAN", 'FIRST FLOOR PLAN  SCALE: 1/8" = 1\'-0"  WALL HT: 9\'-0"  LVT-1 CARPET CPT-2  DOOR SCHEDULE'),
            ("A-103", "MAIN ROOF PLAN", 'A-103 MAIN ROOF PLAN  SCALE: 1/8" = 1\'-0"  SLOPE 6:12  60 MIL TPO  RIDGE  PARAPET  ROOF DRAIN'),
        ],
    )

    queued: list[tuple[str, str, bool]] = []
    monkeypatch.setattr("app.worker.process_trade_file_task.delay", lambda f, t, u=None, r=False: queued.append((f, t, r)))
    dispatched = tp.dispatch_trade_processing(fid, "u1")
    assert dispatched == [trade]
    assert queued == [(fid, trade, False)]

    res = tp.execute_trade_job(fid, trade, "u1")
    assert res["status"] == "completed"

    # Re-running without retry must be idempotent (duplicate protection)
    dup = tp.execute_trade_job(fid, trade, "u1")
    assert dup.get("already_done") is True

    gate = http.get(f"/projects/{pid}/processing").json()
    assert gate["selected_trades"] == [trade]
    assert len(gate["trades"]) == 1
    assert gate["trades"][0]["trade"] == trade
    assert gate["trades"][0]["status"] == "completed"
    assert gate["trades"][0]["ready_to_open"] is True
    assert len(gate["trades"][0]["stages"]) == expected_stages
    assert all(s["state"] == "completed" for s in gate["trades"][0]["stages"])
    assert len(gate["trades"][0]["identified_sheets"]) >= 1


def test_tri_trade_isolation_failure_and_retry(proc_env, monkeypatch):
    http, sessions, secondary, tmp_path = proc_env
    pid, fid = "p-tri", "f-tri"
    _seed_rendered_pdf(
        sessions, secondary, tmp_path,
        project_id=pid, file_id=fid, trades=["drywall", "flooring", "roofing"],
        pages=[
            ("A-101", "FIRST FLOOR PLAN", 'FIRST FLOOR PLAN  SCALE: 1/8" = 1\'-0"  LVT-1 LOBBY 400 SF  WALL TRANSITION'),
            ("A-103", "MAIN ROOF PLAN", 'MAIN ROOF PLAN  SCALE: 1/8" = 1\'-0"  SLOPE 6:12  60 MIL TPO  PARAPET  SCUPPER'),
        ],
    )

    queued: list[tuple[str, str, bool]] = []
    monkeypatch.setattr("app.worker.process_trade_file_task.delay", lambda f, t, u=None, r=False: queued.append((f, t, r)))
    dispatched = tp.dispatch_trade_processing(fid, "u1")
    assert dispatched == ["drywall", "flooring", "roofing"]
    # Exactly 1 job row per selected trade (no duplicate jobs)
    with sessions() as db:
        assert db.query(TradeProcessingJob).filter(TradeProcessingJob.file_id == fid).count() == 3

    # Simulate Drywall failure while Flooring & Roofing succeed
    from app.trades.drywall import processing as dw_proc

    orig_run = dw_proc.run_pipeline
    monkeypatch.setattr(
        dw_proc,
        "run_pipeline",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Simulated Drywall stage failure")),
    )

    r_dw = tp.execute_trade_job(fid, "drywall", "u1")
    r_fl = tp.execute_trade_job(fid, "flooring", "u1")
    r_rf = tp.execute_trade_job(fid, "roofing", "u1")

    assert r_dw["status"] == "failed"
    assert r_fl["status"] == "completed"
    assert r_rf["status"] == "completed"

    gate = http.get(f"/projects/{pid}/processing").json()
    by_t = {t["trade"]: t for t in gate["trades"]}
    assert gate["shared_done"] is True
    assert by_t["drywall"]["status"] == "failed"
    assert by_t["drywall"]["ready_to_open"] is False
    assert "Simulated Drywall stage failure" in (by_t["drywall"]["error"] or "")
    assert by_t["flooring"]["status"] == "completed" and by_t["flooring"]["ready_to_open"] is True
    assert by_t["roofing"]["status"] == "completed" and by_t["roofing"]["ready_to_open"] is True

    # Each trade persists strictly its own facts / metadata
    with sessions() as db:
        fl_facts = db.query(ProjectFact).filter(ProjectFact.project_id == pid, ProjectFact.trade == "flooring").all()
        rf_facts = db.query(ProjectFact).filter(ProjectFact.project_id == pid, ProjectFact.trade == "roofing").all()
        assert all(f.key.startswith("flooring.") for f in fl_facts)
        assert all(f.key.startswith("roofing.") for f in rf_facts)
        assert db.query(RoofingSheetMeta).filter(RoofingSheetMeta.project_id == pid).count() == 2

    # Fix Drywall and retry ONLY Drywall
    queued.clear()
    monkeypatch.setattr(dw_proc, "run_pipeline", orig_run)
    retry_resp = http.post(f"/files/{fid}/trades/drywall/retry")
    assert retry_resp.status_code == 202
    assert queued == [(fid, "drywall", True)]

    r_dw_retry = tp.execute_trade_job(fid, "drywall", "u1", retry_failed_only=True)
    assert r_dw_retry["status"] == "completed"

    gate2 = http.get(f"/projects/{pid}/processing").json()
    by_t2 = {t["trade"]: t for t in gate2["trades"]}
    assert by_t2["drywall"]["status"] == "completed" and by_t2["drywall"]["ready_to_open"] is True
    assert by_t2["flooring"]["status"] == "completed"
    assert by_t2["roofing"]["status"] == "completed"


def test_irrelevant_pdf_produces_warning_not_fabricated_sheets(proc_env, monkeypatch):
    http, sessions, secondary, tmp_path = proc_env
    pid, fid = "p-warn", "f-warn"
    _seed_rendered_pdf(
        sessions, secondary, tmp_path,
        project_id=pid, file_id=fid, trades=["flooring", "roofing"],
        pages=[("G-001", "COVER SHEET", "PROJECT DIRECTORY AND VICINITY MAP — NO PLANS")],
    )
    monkeypatch.setattr("app.worker.process_trade_file_task.delay", lambda *a, **kw: None)
    tp.dispatch_trade_processing(fid, "u1")
    r_fl = tp.execute_trade_job(fid, "flooring", "u1")
    r_rf = tp.execute_trade_job(fid, "roofing", "u1")

    assert r_fl["status"] == "warning"
    assert r_rf["status"] == "warning"

    gate = http.get(f"/projects/{pid}/processing").json()
    by_t = {t["trade"]: t for t in gate["trades"]}
    assert by_t["flooring"]["identified_sheets"] == []
    assert by_t["roofing"]["identified_sheets"] == []
    assert len(by_t["flooring"]["warnings"]) >= 1
    assert len(by_t["roofing"]["warnings"]) >= 1
