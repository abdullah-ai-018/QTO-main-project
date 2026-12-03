"""The OCR state of each page in the wall workflow, the retry endpoint (202, queued, never run in the request), the
worker task that does the read, auth and 404 for another company's sheet. No real OCR runs: ocr_image is stubbed."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from kombu.exceptions import OperationalError as BrokerError
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import worker
from app.core import db as core_db
from app.core.auth import get_current_user
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import Organization, PlanFile, Project, Sheet, User, WallPage
from app.routers import ocr as ocr_router
from app.services.ai import wall_workflow as workflow
from app.services.documents import ocr, ocr_fallback as fb


def word(text):
    return {"text": text, "score": 0.9, "box": [10.0, 10.0, 90.0, 40.0]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    image = tmp_path / "sheet.png"
    Image.new("RGB", (300, 200), "white").save(image)
    with session() as db:
        db.add_all([Organization(id="org", name="Org"), Organization(id="other", name="Other"),
                    Project(id="project", org_id="org", name="Plans")])
        db.add(PlanFile(id="file", project_id="project", filename="plans.pdf", path="/p.pdf", status="ready",
                        page_count=1))
        db.add(Sheet(id="sheet", project_id="project", file_id="file", page_index=0, number="A-101", title="PLAN",
                     image_path=str(image), thumb_path="t.png", width=300, height=200, dpi=150))
        db.commit()
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_engine", "paddle")
    monkeypatch.setattr(settings, "ocr_retry_timeout_s", 900)
    monkeypatch.setattr(ocr, "ocr_image", lambda img: [word("READ")])
    monkeypatch.setattr(core_db, "SessionLocal", session)
    return SimpleNamespace(engine=engine, session=session, image=str(image))


class FakeTask:
    """Stands in for the Celery task: records what would be queued and never runs it."""

    def __init__(self, error=None):
        self.calls, self.error = [], error

    def delay(self, sheet_id):
        if self.error:
            raise self.error
        self.calls.append(sheet_id)
        return SimpleNamespace(id="task-1")


def owner(org="org", role="owner"):
    return User(id=f"u-{org}-{role}", org_id=org, email=f"{org}-{role}@example.test", password_hash="x", role=role)


@pytest.fixture
def api(world, monkeypatch):
    task = FakeTask()
    monkeypatch.setattr(ocr_router, "retry_page_ocr_task", task)
    app = FastAPI()
    app.include_router(ocr_router.router)

    def app_db():
        with world.session() as db:
            yield db

    state = {"user": owner()}
    app.dependency_overrides[get_db] = app_db
    app.dependency_overrides[get_current_user] = lambda: state["user"]
    return SimpleNamespace(client=TestClient(app), task=task, state=state, world=world)


# ---------------------------------------------------------------- the read model and the pending flag

def test_the_wall_workflow_shows_each_page_its_ocr_state(world):
    with world.session() as db:
        db.add(WallPage(sheet_id="sheet", ocr=fb.read_state("timed out", "ran past its limit", 12.5, "paddle")))
        db.commit()
        plan = db.get(PlanFile, "file")
        page = workflow.file_state(db, plan)["pages"][0]
    assert page["ocr"]["status"] == "timed out" and page["ocr"]["reason"] == "ran past its limit"
    assert page["ocr"]["seconds"] == 12.5 and page["ocr"]["engine"] == "paddle"
    assert page["ocr"]["pending"] is False and page["ocr"]["at"]


def test_a_page_without_ocr_shows_none(world):
    with world.session() as db:
        assert workflow.file_state(db, db.get(PlanFile, "file"))["pages"][0]["ocr"] is None


def test_a_pending_retry_lapses_if_the_worker_never_finishes():
    page = SimpleNamespace(ocr=None)
    fb.mark_pending(page, 900)
    assert fb.page_state(page)["pending"] is True and fb.page_state(page)["status"] is None
    page.ocr = {**fb.read_state("read"), "pending_until": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()}
    assert fb.page_state(page)["pending"] is False and fb.page_state(page)["status"] == "read"
    fb.clear_pending(page)
    assert "pending_until" not in (page.ocr or {})


# ---------------------------------------------------------------- the endpoints

def test_get_returns_the_page_state_and_none_before_any_ocr(api):
    url = "/sheets/sheet/ocr"
    assert api.client.get(url).json() == {"sheet_id": "sheet", "ocr": None}
    with api.world.session() as db:
        db.add(WallPage(sheet_id="sheet", ocr=fb.read_state("could not read", "no text was found on it", 3.0, "paddle")))
        db.commit()
    body = api.client.get(url).json()["ocr"]
    assert body["status"] == "could not read" and body["reason"] == "no text was found on it" and body["pending"] is False


def test_retry_returns_202_queues_one_task_and_does_not_read_in_the_request(api, monkeypatch):
    def no_reading(*args, **kwargs):
        raise AssertionError("OCR must not run inside the web request")
    monkeypatch.setattr(ocr, "ocr_image", no_reading)
    response = api.client.post("/sheets/sheet/ocr/retry")
    assert response.status_code == 202
    body = response.json()
    assert body["task_id"] == "task-1" and body["state"] == "queued" and body["ocr"]["pending"] is True
    assert api.task.calls == ["sheet"]
    with api.world.session() as db:
        page = db.get(WallPage, "sheet")
        assert fb.page_state(page)["pending"] is True and "pending_until" in page.ocr


def test_a_second_retry_while_one_is_queued_is_refused(api):
    assert api.client.post("/sheets/sheet/ocr/retry").status_code == 202
    response = api.client.post("/sheets/sheet/ocr/retry")
    assert response.status_code == 409 and "already reading" in response.json()["detail"]
    assert api.task.calls == ["sheet"]


def test_a_retry_the_worker_could_not_be_given_is_not_left_pending(api):
    api.task.error = BrokerError("broker is down")
    response = api.client.post("/sheets/sheet/ocr/retry")
    assert response.status_code == 503
    with api.world.session() as db:
        state = fb.page_state(db.get(WallPage, "sheet"))
    assert state is None or state["pending"] is False


def test_a_retry_is_refused_when_ocr_is_turned_off(api, monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", False)
    assert api.client.post("/sheets/sheet/ocr/retry").status_code == 409
    assert api.task.calls == []


def test_auth_viewer_and_another_company(api):
    api.client.app.dependency_overrides.pop(get_current_user)  # no signed-in user at all
    assert api.client.get("/sheets/sheet/ocr").status_code == 401
    assert api.client.post("/sheets/sheet/ocr/retry").status_code == 401
    api.client.app.dependency_overrides[get_current_user] = lambda: owner(role="viewer")
    assert api.client.get("/sheets/sheet/ocr").status_code == 200       # a viewer may read the state
    assert api.client.post("/sheets/sheet/ocr/retry").status_code == 403
    api.client.app.dependency_overrides[get_current_user] = lambda: owner(org="other")
    assert api.client.get("/sheets/sheet/ocr").status_code == 404
    assert api.client.post("/sheets/sheet/ocr/retry").status_code == 404
    assert api.task.calls == []
    assert api.client.get("/sheets/missing/ocr").status_code == 404


# ---------------------------------------------------------------- the worker task

def test_the_worker_task_replaces_the_cache_and_saves_the_state(world, monkeypatch):
    ocr.save_cache(world.image, [word("OLD")])
    worker.retry_page_ocr_task("sheet")
    assert ocr.sheet_ocr(world.image, run=False)[0]["text"] == "READ"
    with world.session() as db:
        state = fb.page_state(db.get(WallPage, "sheet"))
    assert state["status"] == "read" and state["engine"] == "paddle" and state["pending"] is False


def test_the_worker_task_keeps_the_cache_when_the_read_finds_nothing(world, monkeypatch):
    ocr.save_cache(world.image, [word("OLD")])
    monkeypatch.setattr(ocr, "ocr_image", lambda img: [])
    worker.retry_page_ocr_task("sheet")
    assert ocr.sheet_ocr(world.image, run=False)[0]["text"] == "OLD"
    with world.session() as db:
        assert fb.page_state(db.get(WallPage, "sheet"))["status"] == "could not read"


def test_the_retry_task_goes_to_the_indexing_queue():
    assert worker.celery_app.conf.task_routes["retry_page_ocr"] == {"queue": worker.INDEXING_QUEUE}
    assert "retry_page_ocr" in worker.celery_app.tasks
