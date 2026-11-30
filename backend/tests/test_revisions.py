"""A PDF read before comes back with its work; a revised PDF takes over the work done on the earlier one."""

import fitz
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import Classification, Organization, PlanFile, Project, Sheet, TakeoffItem, User
from app.routers import files
from app.services.documents.pdf_processing import archive_replaced


def _sessions():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        db.add_all([Organization(id="org", name="o"), Project(id="p", org_id="org", name="P"),
                    Classification(id="c", project_id="p", name="2A", kind="linear", tag="2A")])
        db.commit()
    return sessions


def _plan(db, fid, name, digest, size=(1000, 800), **sheet):
    db.add(PlanFile(id=fid, project_id="p", filename=name, path=f"/x/{fid}.pdf", sha256=digest, page_count=1,
                    status="ready"))
    db.add(Sheet(id=f"{fid}-0", project_id="p", file_id=fid, page_index=0, number="A-101", image_path="i",
                 thumb_path="t", width=size[0], height=size[1], dpi=150, **sheet))
    db.commit()


def test_a_revised_pdf_takes_over_heights_scale_and_traced_walls_by_sheet_number():
    sessions = _sessions()
    with sessions() as db:
        _plan(db, "old", "plans.pdf", "h1", wall_height_ft=10.0, pixels_per_foot=20.0, scale_verified=True,
              scale_text='1/8" = 1\'-0"', scale_source="detected")
        db.add_all([TakeoffItem(id="w1", sheet_id="old-0", classification_id="c", kind="linear",
                                points=[[0, 0], [200, 0]], quantity=10.0, evidence={"kind": "wall_run", "face": "A"}),
                    TakeoffItem(id="w2", sheet_id="old-0", classification_id="c", kind="linear",
                                points=[[0, 12], [200, 12]], quantity=10.0,
                                evidence={"kind": "wall_run", "face": "B", "twin_of": "w1"})])
        db.commit()
        _plan(db, "new", "plans-rev2.pdf", "h2")
        new = db.get(PlanFile, "new")
        new.replaces_id = "old"
        assert archive_replaced(db, new) == 1
        db.commit()

        sheet = db.get(Sheet, "new-0")
        assert sheet.wall_height_ft == 10.0 and sheet.scale_verified and sheet.pixels_per_foot == 20.0
        walls = db.query(TakeoffItem).filter(TakeoffItem.sheet_id == "new-0").all()
        assert len(walls) == 2 and all(w.quantity == pytest.approx(10.0) for w in walls)
        face_a = next(w for w in walls if w.evidence["face"] == "A")
        face_b = next(w for w in walls if w.evidence["face"] == "B")
        assert face_b.evidence["twin_of"] == face_a.id                     # the double trace stays paired
        assert face_a.evidence["carried_from"] == "w1" and "check it" in face_a.evidence["carried_note"]
        assert db.get(PlanFile, "old").archived_at is not None             # the earlier copy is kept, hidden
        assert db.query(TakeoffItem).filter(TakeoffItem.sheet_id == "old-0").count() == 2


def test_a_sheet_of_another_size_keeps_the_height_but_not_walls_that_would_land_in_the_wrong_place():
    sessions = _sessions()
    with sessions() as db:
        _plan(db, "old", "plans.pdf", "h1", wall_height_ft=9.0, pixels_per_foot=20.0, scale_verified=True)
        db.add(TakeoffItem(id="w1", sheet_id="old-0", classification_id="c", kind="linear",
                           points=[[0, 0], [200, 0]], quantity=10.0, evidence={"kind": "wall_run"}))
        db.commit()
        _plan(db, "new", "plans.pdf", "h2", size=(1200, 900))
        archive_replaced(db, db.get(PlanFile, "new"))
        db.commit()
        sheet = db.get(Sheet, "new-0")
        assert sheet.wall_height_ft == 9.0 and not sheet.scale_verified
        assert db.query(TakeoffItem).filter(TakeoffItem.sheet_id == "new-0").count() == 0


@pytest.fixture
def api(monkeypatch, tmp_path):
    sessions = _sessions()
    user = User(id="u", org_id="org", email="e@example.com", password_hash="x", role="owner")
    with sessions() as db:
        db.add(user)
        db.commit()
    queued = []
    monkeypatch.setattr(files.process_file_task, "delay", lambda *args: queued.append(args))
    monkeypatch.setattr(files.settings, "storage_dir", str(tmp_path))
    app = FastAPI()
    app.include_router(files.router)

    def session():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = session
    return TestClient(app), sessions, queued


def _pdf_bytes(text="A-101 FLOOR PLAN") -> bytes:
    with fitz.open() as document:
        document.new_page().insert_text((50, 50), text)
        return document.tobytes()


def test_the_same_pdf_uploaded_again_after_a_delete_comes_back_with_its_work_and_is_not_read_again(api):
    client, sessions, queued = api
    pdf = _pdf_bytes()
    first = client.post("/projects/p/files", files={"file": ("plans.pdf", pdf, "application/pdf")}).json()
    assert len(queued) == 1 and first["restored"] is None
    with sessions() as db:                                                 # the worker read it; a wall was traced
        db.get(PlanFile, first["id"]).status = "ready"
        db.add(Sheet(id="s", project_id="p", file_id=first["id"], page_index=0, number="A-101", image_path="i",
                     thumb_path="t", width=10, height=10, dpi=72, wall_height_ft=10.0))
        db.add(TakeoffItem(sheet_id="s", classification_id="c", kind="linear", points=[[0, 0], [5, 0]], quantity=1.0))
        db.commit()

    again = client.post("/projects/p/files", files={"file": ("copy.pdf", pdf, "application/pdf")}).json()
    assert again["id"] == first["id"] and again["restored"] == "already_here" and len(queued) == 1

    assert client.delete(f"/files/{first['id']}").status_code == 204       # removed by mistake
    assert client.get("/projects/p/files").json() == []
    back = client.post("/projects/p/files", files={"file": ("plans.pdf", pdf, "application/pdf")}).json()
    assert back["id"] == first["id"] and back["restored"] == "restored" and back["restored_walls"] == 1
    assert len(queued) == 1                                                # nothing rendered or analysed again
    with sessions() as db:
        assert db.get(Sheet, "s").archived_at is None and db.get(Sheet, "s").wall_height_ft == 10.0

    changed = client.post("/projects/p/files", files={"file": ("plans.pdf", _pdf_bytes("REVISED"), "application/pdf")})
    assert changed.json()["restored"] is None and len(queued) == 2         # a different PDF is read as usual
