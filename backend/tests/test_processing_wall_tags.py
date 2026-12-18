"""Unscaled plans wait for Run Takeoff; a failed or stuck wall search is reported without locking the plans."""

from datetime import timedelta

import fitz
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import context_db
from app.core.config import settings
from app.core.db import Base
from app.models import AiRun, Organization, PlanFile, Project, Sheet, User, WallInstance, WallPage
from app.routers import sheets, walls
from app.schemas import SheetPatch
from app.services.ai import ai_tasks, llm, tag_locator, wall_workflow
from app.services.context import store
from app.services.documents import pdf_processing as pp

TYPE_A = {"tag": "A2", "file_id": "pdf", "sheet_id": "legend", "confidence": 1}


@pytest.fixture()
def env(monkeypatch, tmp_path):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    secondary = sessionmaker(expire_on_commit=False)
    monkeypatch.setattr(settings, "context_database_url", f"sqlite:///{(tmp_path / 'context.db').as_posix()}")
    monkeypatch.setattr(context_db, "_engine", None)
    monkeypatch.setattr(context_db, "ContextSessionLocal", secondary)
    assert context_db.init_context_database()
    for name, value in (("typesafe_api_key", "test-only"), ("ai_mock", False), ("ai_daily_budget_usd", 0),
                        ("ocr_enabled", False)):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(ai_tasks, "SessionLocal", session)
    calls, broken = [], set()

    def locate(image, lines, types, source=None, regions=None):
        calls.append(image.size[0])
        if image.size[0] in broken:
            raise llm.AIError("Jev is temporarily unavailable.")
        return [{"tag": "A2", "detection_box": [10, 10, 30, 20], "confidence": .9, "requires_review": False,
                 "evidence": {"source": "text"}}], {"model": "jev-test"}

    monkeypatch.setattr(tag_locator, "locate_tags", locate)
    with session.begin() as db:
        db.add_all([Organization(id="org", name="Org"), Project(id="project", org_id="org", name="Plans"),
                    User(id="editor", org_id="org", email="e@example.com", password_hash="unused")])
    return session, secondary, tmp_path, calls, broken


def _pdf(env, plans=2, types=(TYPE_A,), file_id="pdf", legend=True):
    """A rendered, classified PDF: a legend page (optional) and unverified floor plans, plan n being 100 + n wide."""
    session, secondary, tmp_path, _, _ = env
    path = tmp_path / f"{file_id}.pdf"
    kinds = (["wall_schedule"] if legend else []) + ["floor_plan"] * plans
    with fitz.open() as document:
        for _ in kinds:
            document.new_page(width=200, height=200).insert_text((20, 20), "A2")
        document.save(path)
    with session.begin() as db:
        db.add(PlanFile(id=file_id, project_id="project", filename=f"{file_id}.pdf", path=str(path), status="ready",
                        page_count=len(kinds), pages_done=len(kinds)))
        for i, kind in enumerate(kinds):
            sheet_id = f"{file_id}-{i}"
            image = tmp_path / f"{sheet_id}.png"
            Image.new("RGB", (100 + i, 100), "white").save(image)
            db.add(Sheet(id=sheet_id, project_id="project", file_id=file_id, page_index=i, number=f"A-10{i}",
                         image_path=str(image), thumb_path=str(image), width=100 + i, height=100, dpi=72))
            db.add(WallPage(sheet_id=sheet_id, classification={"kind": kind},
                            wall_types=list(types) if kind == "wall_schedule" else []))
    with secondary() as context:
        store.ensure_document(context, document_id=file_id, project_id="project", filename=f"{file_id}.pdf",
                              page_count=len(kinds), original_path=str(path), metadata={})
        for i in range(len(kinds)):
            store.save_page_context(context, document_id=file_id, page_id=f"{file_id}-{i}", page_number=i + 1,
                                    sheet_number=f"A-10{i}", title="", width=100, height=100, dpi=72,
                                    status=store.PAGE_OK, error=None)
        context.commit()


def _run(env, run_id="run", file_id="pdf"):
    with env[0].begin() as db:
        db.add(AiRun(id=run_id, project_id="project", file_id=file_id, kind=wall_workflow.CATALOG, status="queued",
                     created_at=wall_workflow.now()))
    ai_tasks.run_ai_job(run_id)


def _verify_plan_scales(env, file_id="pdf"):
    with env[0].begin() as db:
        for sheet, page in wall_workflow._floor_plans(wall_workflow._sheet_rows(db, project_id="project", file_id=file_id).all()):
            sheet.pixels_per_foot, sheet.scale_verified, sheet.scale_source = 10, True, "calibrated"


def _gate(db, file_id="pdf"):
    state = pp.processing_state(db, db.get(PlanFile, file_id))
    return state, next(step for step in state["steps"] if step["key"] == "wall_tags")


@pytest.mark.parametrize("patch", [{"pixels_per_foot": 9, "scale_source": "calibrated"},
                                   {"pixels_per_foot": 12, "scale_source": "preset"}])
def test_unscaled_plans_wait_for_run_takeoff_and_are_not_marked(env, patch):
    session, _, _, calls, _ = env
    _pdf(env)
    _run(env)
    assert calls == []
    with session() as db:
        state, step = _gate(db)
        assert state["processing_done"] and step["state"] == "done" and "verified scale" in step["message"]
        hidden = wall_workflow.sheet_state(db, db.get(Sheet, "pdf-1"))
        assert not hidden["scale_verified"] and not hidden["red_ready"] and hidden["walls"] == []
        assert db.query(WallInstance).count() == 0
        sheets.update_sheet("pdf-1", SheetPatch(**patch), db=db, user=db.get(User, "editor"))
        shown = wall_workflow.sheet_state(db, db.get(Sheet, "pdf-1"))
        assert shown["scale_verified"] and not shown["red_ready"] and shown["walls"] == []
        assert db.query(AiRun).count() == 1  # scale changes alone do not run takeoff
    assert calls == []


def test_a_second_analysis_searches_no_page_again(env):
    _pdf(env)
    _run(env)
    _run(env, "again")
    assert env[3] == []  # no scale, so neither analysis searches the drawings


def test_the_step_counts_the_searched_plans_while_the_run_is_going(env):
    session = env[0]
    _pdf(env, plans=3)
    with session.begin() as db:
        db.add(AiRun(id="run", project_id="project", file_id="pdf", kind=wall_workflow.CATALOG, status="running"))
        db.get(WallPage, "pdf-1").detected_at = wall_workflow.now()
    with session() as db:
        state, step = _gate(db)
    assert step["state"] == "running" and "verified scale" in step["message"]
    assert not state["processing_done"] and state["blocking"] == step["message"]


def test_run_takeoff_stays_visible_in_processing_until_the_sheet_job_finishes(env):
    _pdf(env)
    _verify_plan_scales(env)
    _run(env)
    with env[0].begin() as db:
        db.add(AiRun(id="sheet-run", project_id="project", file_id="pdf", sheet_id="pdf-1",
                     kind=wall_workflow.WORKFLOW, status="running", created_at=wall_workflow.now()))
    with env[0]() as db:
        state, step = _gate(db)
        assert step["state"] == "running" and "floor plan page 2" in step["message"]
        assert not state["processing_done"] and state["blocking"] == step["message"]


def test_no_wall_types_or_no_floor_plans_is_done_with_a_reason(env):
    session, _, _, calls, _ = env
    _pdf(env, types=())
    _pdf(env, plans=0, types=(), file_id="other")
    _run(env)
    _run(env, "run-other", "other")
    with session() as db:
        assert "No wall types" in _gate(db)[1]["message"] and _gate(db)[0]["processing_done"]
        assert "No floor plans" in _gate(db, "other")[1]["message"]
        assert db.get(WallPage, "pdf-1").detected_at is None  # never searched, so a later legend can search it
    assert calls == []


def test_a_wall_schedule_that_could_not_be_read_is_reported_as_failed_and_retryable(env):
    session, _, _, _, _ = env
    _pdf(env, types=())
    _run(env)
    with session.begin() as db:
        page = db.get(WallPage, "pdf-0")
        page.catalog_warning = "No wall tag rows could be read from this information page."
    with session() as db:
        state, step = _gate(db)
        assert step["state"] == "failed" and "could not be read" in step["message"]
        assert state["processing_done"]  # a warning never blocks opening the plan
        assert wall_workflow.catalog_retry_pages(db, db.get(PlanFile, "pdf")) == 1


def test_a_legend_in_a_later_pdf_searches_the_waiting_plans_once(env):
    session, _, _, calls, _ = env
    _pdf(env, types=(), legend=False)
    _run(env)
    assert calls == []
    with env[0].begin() as db:
        for index in range(2):
            sheet = db.get(Sheet, f"pdf-{index}")
            sheet.pixels_per_foot, sheet.scale_verified, sheet.scale_source = 10, True, "calibrated"
    _pdf(env, plans=0, types=({**TYPE_A, "file_id": "other"},), file_id="other")
    _run(env, "run-other", "other")
    assert sorted(calls) == [100, 101]
    with session() as db:
        assert _gate(db)[1]["state"] == "done" and _gate(db, "other")[1]["state"] == "done"


def test_a_failed_search_does_not_lock_and_a_retry_searches_only_the_missed_plan(env, monkeypatch):
    session, _, _, calls, broken = env
    _pdf(env)
    _verify_plan_scales(env)
    broken.add(102)
    _run(env)
    queued = []
    monkeypatch.setattr("app.routers.ai.run_ai_job_task.delay", queued.append)
    with session() as db:
        state, step = _gate(db)
        assert step["state"] == "failed" and "page(s) 3" in step["message"] and "temporarily" in step["message"]
        assert state["processing_done"] and state["blocking"] == ""
        pp.require_processed(db, db.get(Sheet, "pdf-2"))
        assert wall_workflow.file_state(db, db.get(PlanFile, "pdf"))["unsearched_plans"] == 1
        walls.start_catalog(db, db.get(PlanFile, "pdf"), db.get(User, "editor"))
    broken.clear()
    ai_tasks.run_ai_job(queued[0])
    assert sorted(calls) == [101, 102, 102]
    with session() as db:
        assert _gate(db)[1]["state"] == "done"
        assert db.get(WallPage, "pdf-2").catalog_warning is None


def test_a_failed_or_stuck_run_is_failed_but_open(env):
    session = env[0]
    _pdf(env)
    _verify_plan_scales(env)
    with session.begin() as db:
        db.add(AiRun(id="run", project_id="project", file_id="pdf", kind=wall_workflow.CATALOG, status="running",
                     updated_at=wall_workflow.now() - timedelta(hours=1)))
    with session() as db:
        state, step = _gate(db)
        assert step["state"] == "failed" and "did not finish" in step["message"] and state["processing_done"]
        run = db.get(AiRun, "run")
        run.status, run.error, run.updated_at = "failed", "The daily AI budget is used up.", wall_workflow.now()
        db.commit()
        state, step = _gate(db)
        assert step["state"] == "failed" and "budget" in step["message"] and state["processing_done"]


def test_a_job_past_its_time_limit_continues_in_a_new_task(env, monkeypatch):
    def slow(run, db):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(wall_workflow, "execute", slow)
    _pdf(env)
    _run(env)
    with env[0]() as db:
        run = db.get(AiRun, "run")
        assert run.status == "queued" and run.result["resumes"] == 1
