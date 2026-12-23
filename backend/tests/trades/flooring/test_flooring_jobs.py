"""Run Takeoff is a job: started once, done once, and the screen is never left waiting on a job that has stopped."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.models import AiRun
from app.trades.flooring import analyze, jobs
from tests.trades.flooring.test_flooring_analyze import _sheet, db  # noqa: F401 - the fixture


@pytest.fixture()
def worker(db, monkeypatch):  # noqa: F811
    """The queue only notes what it was given, and the worker uses the test's database."""
    queued = []
    monkeypatch.setattr("app.worker.trade_job_task.delay", lambda trade, run_id: queued.append(run_id))

    @contextmanager
    def session():
        yield db

    monkeypatch.setattr("app.core.db.SessionLocal", session)
    return queued


def test_an_unverified_sheet_is_refused_before_anything_is_queued(db, tmp_path, worker):  # noqa: F811
    with pytest.raises(HTTPException) as refused:
        jobs.start(db, _sheet(db, tmp_path, verified=False), "u", False, False)
    assert refused.value.status_code == 409 and not worker


def test_a_takeoff_is_queued_once_and_its_rooms_come_back(db, tmp_path, worker, monkeypatch):  # noqa: F811
    sheet = _sheet(db, tmp_path, verified=True)
    first = jobs.start(db, sheet, "u", False, False)
    assert jobs.start(db, sheet, "u", False, False) == first and worker == [first]
    assert jobs.view(db.get(AiRun, first))["status"] == "running"

    calls = []

    def fake(*args, progress):
        progress(1, 3, "Reading the drawing text")
        calls.append(jobs.view(db.get(AiRun, first))["step"])
        return {"rooms": []}

    monkeypatch.setattr(analyze, "analyze", fake)
    jobs.run_takeoff(first)
    jobs.run_takeoff(first)  # delivered twice: done once
    db.expire_all()
    told = jobs.view(db.get(AiRun, first))
    assert calls == ["Reading the drawing text"]
    assert told["status"] == "done" and told["result"] == {"rooms": []} and told["error"] == ""


def test_a_failed_or_lost_takeoff_says_so(db, tmp_path, worker, monkeypatch):  # noqa: F811
    sheet = _sheet(db, tmp_path, verified=True)
    job = jobs.start(db, sheet, "u", False, False)

    def fake(*args, progress):
        raise HTTPException(409, "The PDF page of this sheet could not be read.")

    monkeypatch.setattr(analyze, "analyze", fake)
    jobs.run_takeoff(job)
    db.expire_all()
    told = jobs.view(db.get(AiRun, job))
    assert told["status"] == "failed" and told["error"] == "The PDF page of this sheet could not be read."

    lost = db.get(AiRun, jobs.start(db, sheet, "u", False, False))
    lost.updated_at = datetime.now(timezone.utc) - timedelta(hours=1)
    assert jobs.view(lost)["status"] == "failed"
