"""A valid PDF uploads whatever its file name is, and the status a client sees while its pages are read is accurate."""

import io

import fitz
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet, User
from app.routers import files, walls
from app.services.ai import vision_providers, wall_workflow
from app.services.ai.llm import AIError
from app.services.documents.pdf_processing import check_pdf


def _db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    org = Organization(id="org", name="o")
    db.add(org)
    db.flush()
    db.add(User(id="u", org_id="org", email="a@example.com", password_hash="x", name="A"))
    db.add(Project(id="p", org_id="org", name="P"))
    db.commit()
    return db


def _pdf_bytes(pages=2):
    doc = fitz.open()
    for n in range(pages):
        doc.new_page(width=600, height=400).insert_text((50, 50), f"A-10{n}")
    return doc.tobytes()


@pytest.mark.parametrize("raw, expected", [
    ("616 Hartman Lane, Approved NB-GC Plans Q01112944.I1 8.26.26.pdf", "616 Hartman Lane, Approved NB-GC Plans Q01112944.I1 8.26.26.pdf"),
    ("2026-09-10 Spark Lake Grove - Permit Set.pdf", "2026-09-10 Spark Lake Grove - Permit Set.pdf"),
    (r"C:\Users\m.abdullah\Downloads\plans, rev 2.PDF", "plans, rev 2.PDF"),
    ("C:/Users/x/My Plans.pdf", "My Plans.pdf"),
    ("Permit Set", "Permit Set.pdf"),                 # no extension: the content decides, the name gets .pdf
    ("", "plans.pdf"),
    (None, "plans.pdf"),
    ("...pdf", "pdf.pdf"),
    ("x" * 400 + ".pdf", "x" * 196 + ".pdf"),        # kept within the stored column (300) and its ending
    ("drawing\x00\x07 set.pdf", "drawing set.pdf"),
    ("sheets.dwg", "sheets.dwg"),                    # another type is refused by the caller
])
def test_file_names_are_cleaned_not_refused(raw, expected):
    name = files.pdf_file_name(raw)
    assert name == expected
    assert len(name) <= files.NAME_CHARS + 4


def _upload(db, data: bytes, filename: str, monkeypatch):
    monkeypatch.setattr(files, "get_project", lambda *a, **k: None)
    monkeypatch.setattr(files.process_file_task, "delay", lambda *a, **k: None)
    user = db.get(User, "u")
    upload = files.UploadFile(file=io.BytesIO(data), filename=filename)
    return files.upload_file("p", upload, None, db, user)


def test_upload_reports_dispatch_failure_and_can_be_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(files.settings, "storage_dir", str(tmp_path))
    db = _db()
    data = _pdf_bytes()

    def unavailable(*_):
        raise files.BrokerError("broker unavailable")

    monkeypatch.setattr(files.process_file_task, "delay", unavailable)
    with pytest.raises(files.HTTPException) as error:
        files.upload_file("p", files.UploadFile(file=io.BytesIO(data), filename="plans.pdf"), None, db, db.get(User, "u"))
    assert error.value.status_code == 503
    failed = db.query(PlanFile).one()
    assert failed.status == "failed" and failed.error == error.value.detail
    retried = _upload(db, data, "plans.pdf", monkeypatch)
    assert retried.status == "uploaded" and retried.id != failed.id


def test_upload_from_a_windows_path_with_commas_and_dots_is_stored_by_its_name(tmp_path, monkeypatch):
    monkeypatch.setattr(files.settings, "storage_dir", str(tmp_path))
    db = _db()
    name = r"C:\Users\m.abdullah\Downloads\616 Hartman Lane, Approved NB-GC Plans Q01112944.I1 8.26.26.pdf"
    plan = _upload(db, _pdf_bytes(), name, monkeypatch)
    assert plan.filename == "616 Hartman Lane, Approved NB-GC Plans Q01112944.I1 8.26.26.pdf"
    assert plan.status == "uploaded" and plan.page_count == 2


def test_a_pdf_with_junk_before_its_header_is_accepted(tmp_path, monkeypatch):
    monkeypatch.setattr(files.settings, "storage_dir", str(tmp_path))
    db = _db()
    plan = _upload(db, b"\r\nsome leading bytes\r\n" + _pdf_bytes(), "junk.pdf", monkeypatch)
    assert plan.page_count == 2


def test_a_file_that_is_not_a_pdf_is_still_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(files.settings, "storage_dir", str(tmp_path))
    db = _db()
    with pytest.raises(files.HTTPException) as refused:
        _upload(db, b"PK\x03\x04 a zip file", "plans.pdf", monkeypatch)
    assert refused.value.status_code == 400
    with pytest.raises(files.HTTPException) as other_type:
        _upload(db, _pdf_bytes(), "plans.dwg", monkeypatch)
    assert other_type.value.status_code == 400
    assert not any(tmp_path.rglob("*.pdf"))  # nothing is kept for a refused upload


def test_a_pdf_that_opens_without_a_password_is_not_called_protected(tmp_path):
    doc = fitz.open()
    doc.new_page()
    restricted = tmp_path / "restricted.pdf"
    doc.save(restricted, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="", owner_pw="owner")
    assert check_pdf(str(restricted)) == (1, "")


def test_a_pdf_with_a_user_password_is_still_refused(tmp_path):
    doc = fitz.open()
    doc.new_page()
    locked = tmp_path / "locked.pdf"
    doc.save(locked, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="secret")
    assert "password" in check_pdf(str(locked))[1]


def _plan(db, status, pages_done=0, page_count=39, error=None):
    plan = PlanFile(id="f", project_id="p", filename="plans.pdf", path="/x.pdf", status=status, pages_done=pages_done,
                    page_count=page_count, error=error)
    db.add(plan)
    db.commit()
    return plan


@pytest.mark.parametrize("status", ["uploaded", "processing"])
def test_a_pdf_still_being_read_shows_rendering_not_analysis(status):
    db = _db()
    plan = _plan(db, status, pages_done=17)
    state = wall_workflow.file_state(db, plan)
    assert state["status"] == "rendering"
    assert state["stage"] == "pdf_upload"
    assert state["pages_done"] == 17 and state["page_count"] == 39
    assert state["message"].startswith("Rendering pages: 17 of 39")


def test_a_failed_pdf_says_it_failed_with_its_error():
    db = _db()
    state = wall_workflow.file_state(db, _plan(db, "failed", error="The PDF is damaged"))
    assert state["status"] == "failed" and state["error"] == "The PDF is damaged"
    assert state["message"] is None


def test_an_analysis_request_during_rendering_is_accepted_and_waits(monkeypatch):
    db = _db()
    plan = _plan(db, "processing", pages_done=5)
    monkeypatch.setattr(wall_workflow, "configured", lambda name: True)
    user = db.get(User, "u")
    state = walls.start_catalog(db, plan, user)  # no refusal: the analysis starts when the PDF is ready
    assert state["status"] == "rendering"
    assert db.query(Sheet).count() == 0
    from app.models import AiRun
    assert db.query(AiRun).count() == 0  # nothing is queued before the pages exist


def test_an_analysis_request_for_a_failed_pdf_says_why(monkeypatch):
    db = _db()
    plan = _plan(db, "failed", error="The PDF is damaged")
    monkeypatch.setattr(wall_workflow, "configured", lambda name: True)
    with pytest.raises(walls.HTTPException) as refused:
        walls.start_catalog(db, plan, db.get(User, "u"))
    assert refused.value.status_code == 409 and "damaged" in refused.value.detail


def test_a_dropped_connection_to_jev_is_tried_again(monkeypatch):
    calls = []

    def flaky(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ReadError("connection reset")
        return httpx.Response(200, json={"ok": True}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", flaky)
    monkeypatch.setattr(vision_providers, "sleep", lambda seconds: None)
    assert vision_providers._post("Jev", "https://jev.example/x", {}, {}) == {"ok": True}
    assert len(calls) == 2


def test_a_connection_that_keeps_dropping_is_reported_after_three_tries(monkeypatch):
    calls = []

    def always(url, **kwargs):
        calls.append(url)
        raise httpx.ReadError("connection reset")

    monkeypatch.setattr(httpx, "post", always)
    monkeypatch.setattr(vision_providers, "sleep", lambda seconds: None)
    with pytest.raises(AIError) as failed:
        vision_providers._post("Jev", "https://jev.example/x", {}, {})
    assert str(failed.value) == "Could not reach Jev: ReadError."
    assert len(calls) == 3
