"""A failed or stuck processing step is settled: it is a warning, never a locked project. Only a running step locks."""

from datetime import datetime, timedelta, timezone

import fitz
import pytest

from app.core.config import settings
from app.models import AiRun, PlanFile, Sheet, User, WallPage
from app.routers import walls
from app.services.ai import ai_tasks, llm, page_analysis, wall_workflow
from app.services.ai import wall_pipeline_providers as wp
from app.services.context import store
from app.services.documents import pdf_processing as pp
from app.services.documents.ocr_fallback import SCANNED_PENDING, SCANNED_REASON
from tests.test_processing_wall_tags import env  # noqa: F401 - the fixture


def _pdf(env, pages=3, saved=None, classified=0, status="ready", age=0, context=True):
    """A PDF of `pages` pages with `saved` of them as sheets (all by default), the first `classified` classified."""
    session, secondary, tmp_path = env[:3]
    saved = pages if saved is None else saved
    path = tmp_path / "plans.pdf"
    with fitz.open() as document:
        for i in range(pages):
            document.new_page(width=200, height=200).insert_text((20, 20), f"PAGE {i}")
        document.save(path)
    created = datetime.now(timezone.utc) - timedelta(seconds=age)
    with session.begin() as db:
        db.add(PlanFile(id="pdf", project_id="project", filename="plans.pdf", path=str(path), status=status,
                        page_count=pages, pages_done=saved, created_at=created,
                        error="1 page(s) could not be read and were left out: 3." if saved < pages else None))
        for i in range(saved):
            db.add(Sheet(id=f"s{i}", project_id="project", file_id="pdf", page_index=i, number=f"A-10{i}",
                         image_path=str(tmp_path / f"{i}.png"), thumb_path=str(tmp_path / f"{i}t.png"), width=100,
                         height=100, dpi=72, created_at=created))
            if i < classified:
                db.add(WallPage(sheet_id=f"s{i}", classification={"kind": "other"}, wall_types=[]))
    if context:
        _context(secondary, {f"s{i}": store.PAGE_OK for i in range(saved)}, str(path), pages)


def _context(secondary, statuses, path, pages):
    with secondary() as context:
        store.ensure_document(context, document_id="pdf", project_id="project", filename="plans.pdf", page_count=pages,
                              original_path=path, metadata={})
        for number, (sheet_id, status) in enumerate(statuses.items(), 1):
            store.save_page_context(context, document_id="pdf", page_id=sheet_id, page_number=number,
                                    sheet_number=f"A-{number}", title="", width=100, height=100, dpi=72, status=status,
                                    error=None if status == store.PAGE_OK else "reason")
        context.commit()


def _state(env):
    with env[0]() as db:
        state = pp.processing_state(db, db.get(PlanFile, "pdf"))
    return state, {step["key"]: step for step in state["steps"]}


def _catalog_run(env, **values):
    with env[0].begin() as db:
        db.add(AiRun(**{"id": "run", "project_id": "project", "file_id": "pdf", "kind": wall_workflow.CATALOG,
                        "created_at": wall_workflow.now(), **values}))


@pytest.mark.parametrize("run", [
    {"status": "failed", "error": "The daily AI budget is used up."},
    {"status": "running", "updated_at": datetime.now(timezone.utc) - timedelta(hours=1)},
])
def test_an_analysis_that_failed_while_classifying_opens_the_pages_as_other(env, run):
    _pdf(env, classified=1)
    _catalog_run(env, **run)
    state, steps = _state(env)
    assert state["processing_done"] and state["blocking"] == ""
    assert steps["classify"]["state"] == "failed" and "2 of 3 pages were not classified" in steps["classify"]["message"]
    with env[0]() as db:
        pp.require_processed(db, db.get(Sheet, "s2"))
        listed = wall_workflow.file_state(db, db.get(PlanFile, "pdf"))
        assert [page["kind"] for page in listed["pages"]] == ["other"] * 3
        assert wall_workflow.sheet_state(db, db.get(Sheet, "s2"))["page_kind"] == "other"
        assert db.get(WallPage, "s2") is None  # nothing is saved: a retry still classifies it


def test_an_analysis_that_is_going_or_just_queued_still_locks(env):
    _pdf(env)
    _catalog_run(env, status="running")
    state, steps = _state(env)
    assert not state["processing_done"] and steps["classify"]["state"] == "running"


def test_an_analysis_never_started_is_failed_only_after_the_grace_time(env):
    _pdf(env)
    assert _state(env)[1]["classify"]["state"] == "running"
    with env[0].begin() as db:
        for sheet in db.query(Sheet):
            sheet.created_at = datetime.now(timezone.utc) - timedelta(seconds=pp.STUCK_GRACE_S + 60)
    state, steps = _state(env)
    assert state["processing_done"] and "never started" in steps["classify"]["message"]
    with env[0]() as db:
        listed = wall_workflow.file_state(db, db.get(PlanFile, "pdf"))
    assert listed["status"] == "failed"  # so the project page offers "Retry analysis"


def test_retry_classifies_only_the_missed_pages(env, monkeypatch):
    _pdf(env)
    monkeypatch.setattr(settings, "gemini_api_key", "test-only")
    asked, broken = [], {2}

    def classify(lines, number, title, page_number, size):
        asked.append(page_number)
        if page_number in broken:
            raise llm.AIError("Gemini is unavailable.")
        return {"kind": "other", "has_wall_types": False, "evidence": {}}, {"model": "test"}

    def jev(*args, **kwargs):
        raise llm.AIError("Jev is unavailable.")

    monkeypatch.setattr(page_analysis, "classify_page_text", classify)
    monkeypatch.setattr(wp, "classify_page", jev)
    monkeypatch.setattr(wall_workflow, "_text", lambda sheet, document: [
        {"text": f"note {i}", "box": [0, i * 10, 40, i * 10 + 8]} for i in range(6)])
    monkeypatch.setattr(wall_workflow, "verify_sheet_from_pdf", lambda *args: None)
    _catalog_run(env, status="queued")
    ai_tasks.run_ai_job("run")
    with env[0]() as db:
        assert db.get(AiRun, "run").status == "failed"
        assert db.get(WallPage, "s0").classification and db.get(WallPage, "s2").classification  # the others are kept
        assert db.get(WallPage, "s1").classification is None
    broken.clear()
    asked.clear()
    queued = []
    monkeypatch.setattr("app.routers.ai.run_ai_job_task.delay", queued.append)
    with env[0]() as db:
        walls.start_catalog(db, db.get(PlanFile, "pdf"), db.get(User, "editor"))
    ai_tasks.run_ai_job(queued[0])
    assert asked == [2]
    assert _state(env)[1]["classify"]["state"] == "done"


def test_a_page_that_could_not_be_rendered_does_not_lock_the_others(env):
    _pdf(env, saved=2, classified=2)
    state, steps = _state(env)
    assert state["processing_done"]
    assert steps["render"]["state"] == "failed" and "left out: 3" in steps["render"]["message"]
    assert steps["classify"]["message"] == "2 pages classified"


def test_a_pdf_whose_render_failed_entirely_stays_refused(env):
    _pdf(env, saved=0, status="failed", context=False)
    state, steps = _state(env)
    assert not state["processing_done"] and state["blocking"] == steps["render"]["message"]


@pytest.mark.parametrize("saved,done", [(0, False), (2, True)])
def test_a_render_killed_half_way(env, saved, done):
    _pdf(env, saved=saved, status="processing", age=settings.render_task_hard_limit_s + pp.STUCK_GRACE_S + 60,
         context=False)
    state, steps = _state(env)
    assert steps["render"]["state"] == "failed" and state["processing_done"] is done


def test_a_failed_context_page_does_not_block_the_pdf(env):
    _pdf(env, classified=3, context=False)
    _context(env[1], {"s0": store.PAGE_OK, "s1": store.PAGE_FAILED, "s2": store.PAGE_OK}, "plans.pdf", 3)
    state, steps = _state(env)
    assert state["processing_done"] and steps["page_text"]["state"] == "failed"


def test_page_text_that_was_never_indexed_is_failed_after_the_grace_time(env):
    _pdf(env, classified=3, context=False, age=pp.STUCK_GRACE_S + 60)
    state, steps = _state(env)
    assert state["processing_done"] and "never ran" in steps["page_text"]["message"]


@pytest.mark.parametrize("until,age,lost", [
    (-60, 0, True),  # the queued task's pending time lapsed
    (600, 0, False),
    (None, 0, False),  # saved as waiting, not queued yet
    (None, 3600, True),  # never queued
])
def test_a_lost_ocr_task_is_failed_and_open(env, until, age, lost):
    _pdf(env, classified=3, age=age)
    ocr = {"status": SCANNED_PENDING, "reason": SCANNED_REASON}
    if until is not None:
        ocr["pending_until"] = (datetime.now(timezone.utc) + timedelta(seconds=until)).isoformat()
    with env[0].begin() as db:
        db.get(WallPage, "s1").ocr = ocr
    state, steps = _state(env)
    assert steps["ocr"]["state"] == ("failed" if lost else "running")
    assert state["processing_done"] is lost
