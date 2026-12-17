"""PaddleOCR first, OCRia-nano-1 when it fails: the order, both failing, the note that survives a crashed worker
process, the engine saved with the cache and the page, and the task time limits. Both engines are stubbed."""

import glob
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import worker
from app.core import db as core_db
from app.core.config import Settings, ocr_task_limits, settings
from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet, WallPage
from app.services.documents import ocr, ocr_attempts, ocr_fallback as fb, ocria

PADDLE = [{"text": "PADDLE", "score": 0.9, "box": [1.0, 1.0, 9.0, 9.0]}]
OCRIA = [{"text": "OCRIA", "score": 0.9, "box": [2.0, 2.0, 8.0, 8.0]}]
IMG = np.full((20, 20, 3), 255, np.uint8)
BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def engines(monkeypatch):
    """Both engines as stubs: `paddle` and `ocria` are a word list, an exception, or a function. `calls` records them."""
    stub = SimpleNamespace(calls=[], paddle=PADDLE, ocria=OCRIA)

    def run(name):
        def call(img):
            stub.calls.append(name)
            answer = getattr(stub, name)
            if isinstance(answer, BaseException):
                raise answer
            return answer() if callable(answer) else list(answer)
        return call

    monkeypatch.setattr(ocr, "paddle_image", run("paddle"))
    monkeypatch.setattr(ocria, "ocr_image", run("ocria"))
    monkeypatch.setattr(settings, "ocr_engine", "paddle_then_ocria")
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_page_timeout_s", 600)
    monkeypatch.setattr(settings, "ocr_retry_timeout_s", 900)
    monkeypatch.setattr(settings, "ocr_ocria_timeout_s", 300)
    return stub


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "sheet.png"
    Image.new("RGB", (300, 200), "white").save(path)
    return str(path)


def sheet_at(image, sheet_id="sheet"):
    return SimpleNamespace(id=sheet_id, image_path=image)


def notes(image):
    return glob.glob(glob.escape(os.path.splitext(image)[0]) + "_ocr_try_*.json")


def leave_note(image, running, kind="page", deaths=0, crashed=()):
    """What a process that died inside an engine leaves behind: a note nobody holds."""
    path = f"{os.path.splitext(image)[0]}_ocr_try_{kind}_dead{deaths}.json"
    with open(path, "w") as fh:
        json.dump({"deaths": deaths, "crashed": list(crashed), "running": running}, fh)


# ------------------------------------------------------------------ the order

def test_paddle_then_ocria_is_the_default():
    assert Settings.model_fields["ocr_engine"].default == "paddle_then_ocria"


def test_the_order_can_be_written_with_spaces(engines, monkeypatch):
    monkeypatch.setattr(settings, "ocr_engine", "Paddle then OCRia")
    assert ocr.ocr_engine_name() == "paddle_then_ocria" and ocr.first_engine() == "paddle"


def test_paddle_success_does_not_call_ocria(engines):
    assert ocr.ocr_image(IMG) == PADDLE
    assert engines.calls == ["paddle"] and ocr.last_engine() == "paddle"


@pytest.mark.parametrize("failure", [RuntimeError("boom"), MemoryError(), ImportError("no paddle"),
                                     ocr.OcrTimeout("slow"), []], ids=["error", "memory", "missing", "timeout", "empty"])
def test_ocria_reads_the_page_when_paddle_fails(engines, failure):
    engines.paddle = failure
    assert ocr.ocr_image(IMG) == OCRIA
    assert engines.calls == ["paddle", "ocria"] and ocr.last_engine() == "ocria"


def test_a_paddle_timeout_leaves_ocria_its_own_time(engines, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ocr.time, "monotonic", lambda: now[0])

    def slow_paddle():
        now[0] += 700  # past the page's 600 seconds
        ocr._check_time()

    left = []

    def second():
        left.append(ocr._limit.deadline - now[0])
        ocr._check_time()
        return OCRIA

    engines.paddle, engines.ocria = slow_paddle, second
    with ocr.time_limit(600):
        assert ocr.ocr_image(IMG) == OCRIA
    assert left == [300]


def test_two_empty_reads_mean_the_page_has_no_text(engines):
    engines.paddle = engines.ocria = []
    assert ocr.ocr_image(IMG) == []


def test_an_empty_paddle_read_stands_when_ocria_is_not_set_up(engines):
    engines.paddle, engines.ocria = [], ocria.OcriaUnavailable("weights not pulled")
    assert ocr.ocr_image(IMG) == [] and ocr.last_engine() == "paddle"


@pytest.mark.parametrize("paddle, second, timed_out, reason", [
    (RuntimeError("x"), RuntimeError("y"), False,
     "PaddleOCR stopped with an error; OCRia-nano-1 stopped with an error"),
    (ocr.OcrTimeout("x"), ocria.OcriaUnavailable("no weights"), True,
     "PaddleOCR ran out of time; OCRia-nano-1 is not set up on this server"),
    (MemoryError(), [], False, "PaddleOCR ran out of memory; OCRia-nano-1 found no text"),
    ([], ocr.OcrTimeout("y"), True, "PaddleOCR found no text; OCRia-nano-1 ran out of time"),
])
def test_both_engines_failing_gives_a_plain_reason(engines, paddle, second, timed_out, reason):
    engines.paddle, engines.ocria = paddle, second
    with pytest.raises(ocr.OcrFailed) as error:
        ocr.ocr_image(IMG)
    assert error.value.reason == reason and error.value.timed_out is timed_out


@pytest.mark.parametrize("which", ["paddle", "ocria"])
def test_the_task_soft_limit_is_not_swallowed(engines, which):
    engines.paddle = RuntimeError("x")
    setattr(engines, which, SoftTimeLimitExceeded())
    with pytest.raises(SoftTimeLimitExceeded):
        ocr.ocr_image(IMG)
    assert engines.calls[-1] == which


# ------------------------------------------------------------------ the page's state and the cache

def test_a_page_ocria_read_says_so_in_the_state_and_the_cache(engines, image):
    engines.paddle = RuntimeError("boom")
    first = fb.read_pages([sheet_at(image)], fb.OcrBudget())
    assert first.states["sheet"]["status"] == "read" and first.states["sheet"]["engine"] == "ocria"
    assert ocr.cached_engine(image) == "ocria" and ocr.sheet_ocr(image, run=False) == OCRIA
    again = fb.read_pages([sheet_at(image)], fb.OcrBudget())
    assert again.states["sheet"]["status"] == "read from cache" and again.states["sheet"]["engine"] == "ocria"
    assert notes(image) == []


@pytest.mark.parametrize("paddle, status", [(RuntimeError("x"), "could not read"), (ocr.OcrTimeout("x"), "timed out")])
def test_a_page_neither_engine_reads_is_skipped_with_its_reason(engines, image, tmp_path, paddle, status):
    other = tmp_path / "next.png"
    Image.new("RGB", (300, 200), "white").save(other)
    engines.paddle, engines.ocria = paddle, RuntimeError("y")
    outcome = fb.read_pages([sheet_at(image), sheet_at(str(other), "next")], fb.OcrBudget())
    state = outcome.states["sheet"]
    assert state["status"] == status and "OCRia-nano-1 stopped with an error" in state["reason"]
    assert "Retry OCR" in fb.warning_for(outcome, "sheet")
    assert set(outcome.failed) == {"sheet", "next"} and engines.calls == ["paddle", "ocria"] * 2  # the queue goes on
    assert ocr.sheet_ocr(image, run=False) is None and notes(image) == []
    engines.paddle = PADDLE  # the estimator retries: PaddleOCR gets the page first again
    assert fb.read_pages([sheet_at(image)], fb.OcrBudget()).states["sheet"]["engine"] == "paddle"


# ------------------------------------------------------------------ a worker process that dies

def test_the_engine_is_noted_before_it_is_called_and_the_note_is_removed_after(engines, image):
    seen = []

    def look():
        with open(notes(image)[0]) as fh:
            seen.append(json.load(fh)["running"])
        return []

    engines.paddle = engines.ocria = look
    ocr.sheet_ocr(image)
    assert seen == ["paddle", "ocria"] and notes(image) == []


def test_after_a_real_process_death_in_paddle_ocria_reads_the_page(engines, image):
    script = ("import os, sys\n"
              "from app.services.documents import ocr_attempts\n"
              "with ocr_attempts.page_attempt(sys.argv[1]) as attempt:\n"
              "    with attempt.running('paddle'):\n"
              "        os._exit(139)\n")  # no finally runs: as after a segfault or the out-of-memory killer
    env = {**os.environ, "PYTHONPATH": BACKEND}
    assert subprocess.run([sys.executable, "-c", script, image], env=env, cwd=BACKEND).returncode == 139
    assert len(notes(image)) == 1
    assert ocr.sheet_ocr(image) == OCRIA
    assert engines.calls == ["ocria"] and ocr.cached_engine(image) == "ocria" and notes(image) == []


def test_both_engines_having_crashed_marks_the_page_and_calls_neither(engines, image):
    leave_note(image, "ocria", deaths=1, crashed=["paddle"])
    state = fb.read_pages([sheet_at(image)], fb.OcrBudget()).states["sheet"]
    assert engines.calls == [] and state["status"] == "could not read"
    assert "PaddleOCR stopped the worker" in state["reason"] and "OCRia-nano-1 stopped the worker" in state["reason"]
    assert notes(image) == []  # a later retry starts afresh


def test_a_process_that_keeps_dying_is_given_up(engines, image):
    leave_note(image, None, deaths=ocr_attempts.MAX_DEATHS - 1)
    with pytest.raises(ocr.OcrFailed, match="several times"):
        ocr.sheet_ocr(image)
    assert engines.calls == []


def test_a_note_held_by_a_live_reader_is_not_a_crash(engines, image):
    inside, release = threading.Event(), threading.Event()

    def other_worker():
        with ocr_attempts.page_attempt(image) as attempt, attempt.running("paddle"):
            inside.set()
            release.wait(10)

    thread = threading.Thread(target=other_worker)
    thread.start()
    try:
        assert inside.wait(10)
        assert ocr.sheet_ocr(image) == PADDLE and engines.calls == ["paddle"]
        assert len(notes(image)) == 1  # the other reader's note is left alone
    finally:
        release.set()
        thread.join()
    assert notes(image) == []


def test_a_corner_read_crash_does_not_change_the_full_page_read(engines, image):
    leave_note(image, "paddle", kind="corner")
    assert ocr.sheet_ocr(image) == PADDLE
    assert fb.read_title_corner(image)[0]["text"] == "OCRIA"


@pytest.fixture
def world(engines, image, monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    with session() as db:
        db.add_all([Organization(id="org", name="Org"), Project(id="project", org_id="org", name="Plans"),
                    PlanFile(id="file", project_id="project", filename="p.pdf", path="/p.pdf", status="ready",
                             page_count=1),
                    Sheet(id="sheet", project_id="project", file_id="file", page_index=0, number="A-101", title="PLAN",
                          image_path=image, thumb_path="t.png", width=300, height=200, dpi=150)])
        db.commit()
    monkeypatch.setattr(core_db, "SessionLocal", session)
    return session


def saved_state(session):
    with session() as db:
        return fb.page_state(db.get(WallPage, "sheet"))


def test_the_redelivered_task_reads_with_ocria_after_a_crash(world, engines, image):
    leave_note(image, "paddle")
    worker.retry_page_ocr_task("sheet", 600)
    state = saved_state(world)
    assert engines.calls == ["ocria"] and state["status"] == "read" and state["engine"] == "ocria"
    assert notes(image) == []


def test_the_task_saves_both_reasons_and_can_be_retried(world, engines):
    engines.paddle, engines.ocria = RuntimeError("x"), RuntimeError("y")
    worker.retry_page_ocr_task("sheet", 600)
    state = saved_state(world)
    assert state["status"] == "could not read" and state["pending"] is False
    assert state["reason"] == "PaddleOCR stopped with an error; OCRia-nano-1 stopped with an error"
    engines.paddle = PADDLE
    worker.retry_page_ocr_task("sheet")
    assert saved_state(world)["engine"] == "paddle"


def test_ocr_tasks_are_redelivered_when_the_worker_process_is_lost():
    for task in (worker.retry_page_ocr_task, worker.read_title_corner_task):
        assert task.reject_on_worker_lost is True and task.acks_late is True


# ------------------------------------------------------------------ time limits

def test_the_task_limits_cover_both_engines():
    defaults = {name: field.default for name, field in Settings.model_fields.items()}
    longest = max(defaults["ocr_page_timeout_s"], defaults["ocr_retry_timeout_s"]) + defaults["ocr_ocria_timeout_s"]
    assert longest < defaults["ocr_task_soft_limit_s"] < defaults["ocr_task_hard_limit_s"]
    soft, hard = ocr_task_limits(settings)
    assert worker.retry_page_ocr_task.soft_time_limit == soft and worker.retry_page_ocr_task.time_limit == hard
    assert worker.read_title_corner_task.soft_time_limit == soft and worker.read_title_corner_task.time_limit == hard


def test_limits_set_too_low_are_raised():
    low = SimpleNamespace(ocr_page_timeout_s=600, ocr_retry_timeout_s=900, ocr_ocria_timeout_s=300,
                          ocr_task_soft_limit_s=840, ocr_task_hard_limit_s=900)
    assert ocr_task_limits(low) == (1320, 1440)
    low.ocr_page_timeout_s, low.ocr_task_soft_limit_s, low.ocr_task_hard_limit_s = 2000, 3000, 3001
    assert ocr_task_limits(low) == (3000, 3120)  # the hard limit keeps its margin above the soft one


def test_the_pending_flag_allows_for_the_second_engine(engines, monkeypatch):
    def seconds_pending():
        page = SimpleNamespace(ocr=None)
        before = datetime.now(timezone.utc)
        fb.mark_pending(page, 600)
        return round((datetime.fromisoformat(page.ocr["pending_until"]) - before).total_seconds())

    assert seconds_pending() == 600 + 300 + fb.PENDING_GRACE_S
    monkeypatch.setattr(settings, "ocr_engine", "paddle")
    assert seconds_pending() == 600 + fb.PENDING_GRACE_S


# ---------- PaddleOCR's own budget: a page it gets stuck on goes to OCRia ----------

def test_a_page_paddle_cannot_finish_in_its_budget_goes_to_ocria(engines, monkeypatch):
    import time as clock

    monkeypatch.setattr(settings, "ocr_paddle_budget_s", 0.05)

    def stuck():
        clock.sleep(0.1)
        ocr._check_time()  # what Paddle does between two tiles
        return PADDLE

    engines.paddle = stuck
    with ocr.time_limit(600):
        assert ocr.ocr_image(IMG) == OCRIA
    assert engines.calls == ["paddle", "ocria"] and ocr.last_engine() == "ocria"


def test_paddle_stops_after_one_tile_when_its_pace_cannot_finish_the_page(monkeypatch):
    calls = []
    now = 0.0
    monkeypatch.setattr(ocr, "time", SimpleNamespace(monotonic=lambda: now))

    class Slow:
        def predict(self, tile):
            nonlocal now
            calls.append(tile.shape)
            now += 5
            return [{"rec_texts": [], "rec_scores": [], "rec_boxes": []}]

    monkeypatch.setattr(ocr, "_get_engine", lambda: Slow())
    sheet = np.zeros((1500, 5000, 3), np.uint8)  # three tiles of drawing, no blank paper
    with ocr.time_limit(7), pytest.raises(ocr.OcrTimeout, match="would not finish"):
        ocr.paddle_image(sheet)
    assert len(calls) == 1  # it did not wait for the other two tiles


def test_the_paddle_budget_leaves_the_page_limit_for_ocria(engines, monkeypatch):
    monkeypatch.setattr(settings, "ocr_paddle_budget_s", 180)
    seen = {}

    def paddle():
        seen["paddle"] = ocr._seconds_left()
        raise ocr.OcrTimeout("stuck")

    def second():
        seen["ocria"] = ocr._seconds_left()
        return OCRIA

    engines.paddle, engines.ocria = paddle, second
    with ocr.time_limit(600):
        assert ocr.ocr_image(IMG) == OCRIA
    assert seen["paddle"] <= 180 and seen["ocria"] > 290  # OCRia still gets its own budget
