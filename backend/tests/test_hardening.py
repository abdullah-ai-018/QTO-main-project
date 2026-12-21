"""Limits, spend cap, lost-work reaper, disk tidy and the open-question fixes."""

import os
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core import limits
from app.core.config import settings
from app.core.db import Base
from app.models import AiRun, Organization, PlanFile, Project, Sheet
from app.services.ai import llm, spend_guard
from app.services.documents import housekeeping
from app.services.facts import questions


class FakeRedis:
    def __init__(self):
        self.data, self.expiry = {}, {}

    def incr(self, key):
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    def decr(self, key):
        self.data[key] = int(self.data.get(key, 0)) - 1
        return self.data[key]

    def expire(self, key, seconds):
        self.expiry[key] = seconds

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = value if isinstance(value, bytes) else str(value).encode()
        return True

    def get(self, key):
        value = self.data.get(key)
        return value if value is None or isinstance(value, bytes) else str(value).encode()

    def delete(self, key):
        self.data.pop(key, None)

    def exists(self, key):
        return int(key in self.data)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(limits, "_client", fake)
    return fake


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add(Organization(id="o", name="Company"))
        session.add(Project(id="p", org_id="o", name="p"))
        session.commit()
        yield session
    engine.dispose()


# ------------------------------------------------------------------ request limits

def test_a_client_over_its_per_minute_limit_gets_429_and_others_do_not(redis, monkeypatch):
    monkeypatch.setattr(settings, "rate_chat_per_min", 3)
    app = FastAPI()

    @app.post("/chat", dependencies=[Depends(limits.rate_limit("chat", "rate_chat_per_min"))])
    def chat():
        return {"ok": True}

    http = TestClient(app)
    assert [http.post("/chat").status_code for _ in range(5)] == [200, 200, 200, 429, 429]
    assert "Retry-After" in http.post("/chat").headers
    monkeypatch.setattr(settings, "rate_chat_per_min", 0)
    assert http.post("/chat").status_code == 200  # 0 turns the limit off


def test_a_broken_redis_never_blocks_a_request(monkeypatch):
    from redis.exceptions import ConnectionError

    class Down:
        def __getattr__(self, name):
            def fail(*a, **k):
                raise ConnectionError("down")
            return fail

    monkeypatch.setattr(limits, "_client", Down())
    monkeypatch.setattr(settings, "rate_chat_per_min", 1)
    monkeypatch.setattr(settings, "chat_max_concurrent", 1)
    app = FastAPI()

    @app.post("/chat", dependencies=[Depends(limits.rate_limit("chat", "rate_chat_per_min")),
                                     Depends(limits.concurrency_slot("chat", "chat_max_concurrent", 60))])
    def chat():
        return {"ok": True}

    http = TestClient(app)
    assert [http.post("/chat").status_code for _ in range(3)] == [200, 200, 200]
    assert limits.task_lock("x", 10) == "no-redis" and limits.task_lock_held("x") is True


def test_concurrency_slots_are_given_back_when_a_request_ends(redis, monkeypatch):
    monkeypatch.setattr(settings, "chat_max_concurrent", 1)
    app = FastAPI()
    inner = []

    @app.post("/chat", dependencies=[Depends(limits.concurrency_slot("chat", "chat_max_concurrent", 60))])
    def chat():
        inner.append(redis.data["cc:chat"])
        return {"ok": True}

    http = TestClient(app)
    assert http.post("/chat").status_code == 200 and http.post("/chat").status_code == 200
    assert inner == [1, 1] and redis.data["cc:chat"] == 0
    redis.data["cc:chat"] = 1  # another request holds the only slot
    assert http.post("/chat").status_code == 429 and redis.data["cc:chat"] == 1


def test_a_task_lock_has_one_holder_until_it_is_released(redis):
    first = limits.task_lock("process_file:f", 100)
    assert first and limits.task_lock("process_file:f", 100) is None and limits.task_lock_held("process_file:f")
    limits.release_task_lock("process_file:f", "someone-else")  # only the holder may release it
    assert limits.task_lock_held("process_file:f")
    limits.release_task_lock("process_file:f", first)
    assert not limits.task_lock_held("process_file:f") and limits.task_lock("process_file:f", 100)


# ------------------------------------------------------------------ soft AI cap

def _run(db, cost, tokens=(0, 0), when=None):
    db.add(AiRun(project_id="p", kind="k", status="done", cost_usd=cost, input_tokens=tokens[0], output_tokens=tokens[1],
                 created_at=when or datetime.now(timezone.utc)))
    db.commit()


def test_the_soft_cap_counts_priced_and_unpriced_runs_of_today_only(db, monkeypatch):
    monkeypatch.setattr(settings, "ai_soft_daily_budget_usd", 10.0)
    assert spend_guard.reached(db, "o") is None
    _run(db, 4.0)
    _run(db, None, tokens=(500_000, 100_000))  # 0.5M x $4 + 0.1M x $20 = $4
    _run(db, 50.0, when=datetime.now(timezone.utc) - timedelta(days=2))  # yesterday does not count
    assert round(spend_guard.estimated_spend_today(db, "o"), 2) == 8.0 and spend_guard.reached(db, "o") is None
    _run(db, 2.5)
    assert "AI limit" in spend_guard.reached(db, "o") and "10.00" in spend_guard.reached(db, "o")
    with pytest.raises(llm.AIError):
        spend_guard.check_job(db, "o")
    assert spend_guard.reached(db, "another-company") is None
    monkeypatch.setattr(settings, "ai_soft_daily_budget_usd", 0.0)
    assert spend_guard.reached(db, "o") is None  # 0 turns it off


# ------------------------------------------------------------------ lost and abandoned work

def _plan(db, status, age_s, fid="f1"):
    db.add(PlanFile(id=fid, project_id="p", filename="a.pdf", path=f"/nope/{fid}.pdf", size_bytes=1, page_count=1,
                    sha256=fid, status=status, created_at=datetime.now(timezone.utc) - timedelta(seconds=age_s)))
    db.commit()


def test_an_upload_whose_task_was_lost_is_queued_again_once(db, redis):
    _plan(db, "uploaded", settings.stuck_uploaded_after_s + 60, "old")
    _plan(db, "uploaded", 30, "new")
    sent = []
    assert housekeeping.requeue_lost_uploads(db, dispatch=sent.append) == 1 and sent == ["old"]
    assert housekeeping.requeue_lost_uploads(db, dispatch=sent.append) == 0  # not again within the hour
    limits.task_lock("process_file:old2", 100)
    _plan(db, "uploaded", settings.stuck_uploaded_after_s + 60, "old2")
    assert housekeeping.requeue_lost_uploads(db, dispatch=sent.append) == 0  # a worker holds it: leave it


def test_processing_is_failed_only_when_old_and_no_worker_holds_it(db, redis):
    _plan(db, "processing", settings.stuck_processing_after_s + 60, "dead")
    _plan(db, "processing", settings.stuck_processing_after_s + 60, "busy")
    _plan(db, "processing", 600, "fresh")
    limits.task_lock("process_file:busy", 100)
    assert housekeeping.fail_abandoned_processing(db) == 1
    states = {p.id: p.status for p in db.query(PlanFile)}
    assert states == {"dead": "failed", "busy": "processing", "fresh": "processing"}
    assert "Upload it again" in db.get(PlanFile, "dead").error


# ------------------------------------------------------------------ disk

def _touch(path, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))


def test_old_or_outdated_clean_pictures_are_removed_and_current_ones_kept(tmp_path):
    from app.services.documents.clean_view import CLEAN_VERSION

    folder = tmp_path / "projects" / "p" / "sheets"
    keep = [folder / "a.png", folder / "a_thumb.png", folder / "a_ocr.json", folder / f"a_clean{CLEAN_VERSION}.png"]
    drop = [folder / "a_clean.png", folder / "a_clean.json", folder / "b_clean1.png",
            folder / f"c_clean{CLEAN_VERSION}.png"]
    for path in keep:
        _touch(str(path), 0 if "clean" in path.name else 400)  # sheet files are never touched, however old
    for path in drop[:3]:
        _touch(str(path))
    _touch(str(drop[3]), 40)
    assert housekeeping.prune_clean_cache(days=30, root=str(tmp_path)) == 4
    assert all(p.exists() for p in keep) and not any(p.exists() for p in drop)


def test_a_replaced_pdf_is_removed_only_after_the_retention_days(db, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.context.indexing.request_context_cleanup", lambda: None)
    monkeypatch.setattr("app.services.context.indexing.remember_context_deletion", lambda *a: None)
    pdf = tmp_path / "a.pdf"
    image = tmp_path / "sheets" / "s.png"
    for path in (pdf, image, tmp_path / "sheets" / "s_thumb.png"):
        _touch(str(path))
    old = datetime.now(timezone.utc) - timedelta(days=100)
    db.add(PlanFile(id="f", project_id="p", filename="a.pdf", path=str(pdf), size_bytes=1, page_count=1, sha256="x",
                    status="ready", archived_at=old))
    db.add(Sheet(id="s", project_id="p", file_id="f", page_index=0, image_path=str(image),
                 thumb_path=str(tmp_path / "sheets" / "s_thumb.png"), width=1, height=1, dpi=150, archived_at=old))
    db.commit()
    assert housekeeping.purge_archived(db, days=0) == 0 and pdf.exists()  # off
    assert housekeeping.purge_archived(db, days=200) == 0 and pdf.exists()  # not old enough
    assert housekeeping.purge_archived(db, days=90) == 1
    assert not pdf.exists() and not image.exists() and db.query(PlanFile).count() == 0


def test_an_upload_is_refused_when_the_disk_is_nearly_full(monkeypatch):
    from app.routers import files

    monkeypatch.setattr(settings, "min_free_disk_mb", 10_000_000)
    monkeypatch.setattr(files, "disk_state", lambda: {"free_mb": 5})
    app = FastAPI()
    app.include_router(files.router)
    app.dependency_overrides[files.get_db] = lambda: None
    app.dependency_overrides[files.require_editor] = lambda: None
    monkeypatch.setattr(files, "get_project", lambda *a: None)
    response = TestClient(app).post("/projects/p/files", files={"file": ("a.pdf", b"%PDF-1.4")})
    assert response.status_code == 507


# ------------------------------------------------------------------ open questions

def test_not_rated_is_not_a_rated_wall():
    assert questions._RATED.search("1 HR rated partition") and questions._RATED.search("FIRE-RATED")
    assert not questions._RATED.search("non-rated partition") and not questions._RATED.search("not rated")
