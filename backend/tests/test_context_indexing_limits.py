"""Document context indexing: a page that needs OCR is queued and never read by the indexing task, the soft time limit keeps
the pages it saved and marks the rest pending, a run past its hard limit is reported failed (and a retry clears it), the
time limits come from settings, and every run logs its start, each page and its finish. OCR and embedding are stubbed."""

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import fitz
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import worker
from app.core import context_db
from app.core.config import settings
from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet, WallPage
from app.services.context import extract, indexing, semantic, store
from app.services.context.store import PAGE_FINAL, PAGE_NEEDS_OCR, PAGE_PENDING
from app.services.documents import ocr_fallback
from app.services.documents import pdf_processing as pp


@pytest.fixture
def world(monkeypatch, tmp_path):
    main_engine = create_engine("sqlite://")
    Base.metadata.create_all(main_engine)
    primary = sessionmaker(bind=main_engine, expire_on_commit=False)
    secondary = sessionmaker(expire_on_commit=False)
    monkeypatch.setattr(settings, "context_database_url", f"sqlite:///{(tmp_path / 'context.db').as_posix()}")
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(context_db, "_engine", None)
    monkeypatch.setattr(context_db, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "SessionLocal", primary)

    queued = []

    class FakeOcrTask:
        def delay(self, sheet_id, time_limit_s):
            queued.append((sheet_id, time_limit_s))

    monkeypatch.setattr(worker, "retry_page_ocr_task", FakeOcrTask())
    ocr_runs = []  # the `run` flag of every OCR call the indexing made: True would be an inline OCR
    monkeypatch.setattr(extract, "sheet_ocr",
                        lambda image_path, run=True, **kwargs: ocr_runs.append(run) or None)
    return SimpleNamespace(primary=primary, secondary=secondary, queued=queued, ocr_runs=ocr_runs,
                           path=tmp_path / "sheets.pdf")


def _make_pdf(path, texts):
    with fitz.open() as pdf:
        for text in texts:
            pdf.new_page().insert_text((50, 100), text)
        pdf.save(path)


def _add_project(primary, path, numbers):
    with primary.begin() as db:
        db.add_all([Organization(id="org", name="Example"), Project(id="project", org_id="org", name="Example"),
                    PlanFile(id="pdf", project_id="project", filename="sheets.pdf", path=str(path), status="ready",
                             page_count=len(numbers), pages_done=len(numbers))])
        for i, number in enumerate(numbers):
            db.add(Sheet(id=f"page-{i + 1}", project_id="project", file_id="pdf", page_index=i, number=number,
                         image_path=f"{i}.png", thumb_path=f"{i}-thumb.png", width=595, height=842, dpi=72))


def test_a_page_that_needs_ocr_is_queued_and_never_read_by_the_indexing(world, monkeypatch):
    _make_pdf(world.path, ["FLOOR PLAN - SEE SHEET A-102", "WALL SCHEDULE - GYPSUM BOARD"])
    _add_project(world.primary, world.path, ["A-101", "A-102"])
    monkeypatch.setattr(extract, "_needs_ocr", lambda read, lines, sheet: sheet.id == "page-1")

    indexing.index_saved_pdf("pdf")

    assert world.queued == [("page-1", settings.ocr_page_timeout_s)]  # queued on the OCR queue, with its own limit
    assert True not in world.ocr_runs  # the indexing only read the cache; it never ran OCR
    with world.secondary() as db:
        statuses = store.page_statuses(db, "pdf")
    assert statuses["page-1"] == PAGE_NEEDS_OCR
    assert "page-2" in statuses and statuses["page-2"] != PAGE_NEEDS_OCR  # the run went on with the other page
    with world.primary() as db:
        page = db.get(WallPage, "page-1")
        assert page.ocr["status"] == ocr_fallback.SCANNED_PENDING
        assert page.ocr["pending_until"]


def test_a_page_already_queued_or_tried_is_not_queued_again(world, monkeypatch):
    _make_pdf(world.path, ["FLOOR PLAN"])
    _add_project(world.primary, world.path, ["A-101"])
    with world.primary.begin() as db:
        db.add(WallPage(sheet_id="page-1", ocr=ocr_fallback.read_state(ocr_fallback.TIMED_OUT, "tried before")))
    monkeypatch.setattr(extract, "_needs_ocr", lambda read, lines, sheet: True)

    indexing.index_saved_pdf("pdf")
    indexing.index_saved_pdf("pdf")

    assert world.queued == []
    assert True not in world.ocr_runs


def test_the_soft_limit_keeps_the_saved_pages_and_marks_the_rest_pending(world, monkeypatch, caplog):
    _make_pdf(world.path, ["PAGE ONE TEXT", "PAGE TWO TEXT", "PAGE THREE TEXT"])
    _add_project(world.primary, world.path, ["A-101", "A-102", "A-103"])
    real = extract.extract_page_context

    def stop_at_page_two(page, sheet, **kwargs):
        if sheet.id == "page-2":
            raise SoftTimeLimitExceeded()
        return real(page, sheet, **kwargs)

    monkeypatch.setattr(extract, "extract_page_context", stop_at_page_two)
    with caplog.at_level(logging.INFO):
        indexing.index_saved_pdf("pdf")  # returns normally: a soft limit is not a crash

    with world.secondary() as db:
        statuses = store.page_statuses(db, "pdf")
    assert statuses["page-1"] in PAGE_FINAL  # saved before the limit, kept
    assert statuses["page-2"] == PAGE_PENDING
    assert statuses["page-3"] == PAGE_PENDING
    with world.primary() as db:
        plan = db.get(PlanFile, "pdf")
        assert plan.context_index_started_at is None  # the run has ended
        assert plan.context_index_error == indexing.STOPPED_NOTE
    assert "stopped at its soft time limit" in caplog.text


def test_a_run_past_its_hard_limit_is_reported_failed_and_a_retry_clears_it(world):
    _make_pdf(world.path, ["PAGE ONE TEXT"])
    _add_project(world.primary, world.path, ["A-101"])
    too_old = settings.context_task_hard_limit_s + pp.CONTEXT_STUCK_GRACE_S + 60
    with world.primary.begin() as db:
        db.get(PlanFile, "pdf").context_index_started_at = datetime.now(timezone.utc) - timedelta(seconds=too_old)

    with world.primary() as db:
        state = pp.processing_state(db, db.get(PlanFile, "pdf"))
    step = next(s for s in state["steps"] if s["key"] == "page_text")
    assert step["state"] == pp.FAILED and "did not finish" in step["message"] and "Retry" in step["message"]
    assert "indexing" not in state["blocking"].lower()  # a stuck step is a warning, it never locks

    indexing.index_saved_pdf("pdf")  # the retry: it starts a run, which clears the stuck marker and finishes

    with world.primary() as db:
        plan = db.get(PlanFile, "pdf")
        assert plan.context_index_started_at is None and plan.context_index_error is None
        step = next(s for s in pp.processing_state(db, plan)["steps"] if s["key"] == "page_text")
    assert step["state"] == pp.DONE


def test_a_run_that_is_only_queued_is_not_stuck(world):
    _make_pdf(world.path, ["PAGE ONE TEXT"])
    _add_project(world.primary, world.path, ["A-101"])
    with world.primary() as db:
        assert pp._indexing_stuck(db.get(PlanFile, "pdf")) is False


def test_the_context_tasks_have_hard_and_soft_limits_from_settings():
    assert settings.context_task_soft_limit_s == 600 and settings.context_task_hard_limit_s == 720
    for task in (worker.index_document_context_task, worker.embed_document_task):
        assert task.soft_time_limit == settings.context_task_soft_limit_s
        assert task.time_limit == settings.context_task_hard_limit_s
    assert worker.celery_app.tasks["index_document_context"].time_limit == 720
    assert worker.celery_app.tasks["embed_document_context"].soft_time_limit == 600


def test_an_indexing_run_logs_its_start_each_page_and_its_finish(world, caplog):
    _make_pdf(world.path, ["PAGE ONE TEXT", "PAGE TWO TEXT"])
    _add_project(world.primary, world.path, ["A-101", "A-102"])

    with caplog.at_level(logging.INFO):
        indexing.index_saved_pdf("pdf")

    assert "Context indexing started for PDF pdf (2 pages)" in caplog.text
    assert "Context indexing PDF pdf: page 1 (sheet A-101)" in caplog.text
    assert "Context indexing PDF pdf: page 2 (sheet A-102)" in caplog.text
    assert "Context indexing finished for PDF pdf" in caplog.text


def test_an_embedding_run_logs_its_start_and_its_finish(monkeypatch, caplog):
    monkeypatch.setattr(semantic, "embed_saved_pdf", lambda file_id: None)
    with caplog.at_level(logging.INFO):
        worker.embed_document_task("pdf")
    assert "Meaning search embedding started for PDF pdf" in caplog.text
    assert "Meaning search embedding finished for PDF pdf" in caplog.text
