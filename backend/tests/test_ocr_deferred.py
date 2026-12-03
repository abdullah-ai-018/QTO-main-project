"""Scanned pages are not read while their PDF renders: each is saved as "ocr pending", and one OCR task per page is queued
after the render (in page order, within ocr_max_pages_per_pdf, each with ocr_page_timeout_s). A failed read never fails
the file, and a page's context is saved again from its OCR words without rendering the PDF again. No real OCR runs: the
engine (ocr.ocr_image) is stubbed."""

import io
from types import SimpleNamespace

import fitz
import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import worker
from app.core import db as core_db
from app.core.config import settings
from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet, WallPage
from app.services.documents import ocr, ocr_fallback as fb
from app.services.documents import pdf_processing as pp

SIZE = (600, 400)


def word(text, box):
    return {"text": text, "score": 0.9, "box": box}


def build_pdf(path, kinds):
    """One page per kind: "scan" is a picture only (no text layer), "text" has text lines."""
    buf = io.BytesIO()
    Image.new("RGB", SIZE, "white").save(buf, "PNG")
    doc = fitz.open()
    for kind in kinds:
        page = doc.new_page(width=SIZE[0], height=SIZE[1])
        if kind == "scan":
            page.insert_image(page.rect, stream=buf.getvalue())
        else:
            for n in range(12):
                page.insert_text((40, 40 + n * 20), f"NOTE {n} GYPSUM BOARD")
    doc.save(str(path))
    doc.close()
    return str(path)


def sheet_png(path):
    Image.new("RGB", SIZE, "white").save(path, "PNG")
    return str(path)


@pytest.fixture
def world(tmp_path, monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    with session() as db:
        db.add_all([Organization(id="org", name="Org"), Project(id="project", org_id="org", name="Plans")])
        db.commit()
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 12)
    monkeypatch.setattr(settings, "ocr_page_timeout_s", 600)
    monkeypatch.setattr(settings, "ocr_retry_timeout_s", 900)
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path / "storage"))
    monkeypatch.setattr(core_db, "SessionLocal", session)
    monkeypatch.setattr(pp, "SessionLocal", session)
    engine_calls = []
    monkeypatch.setattr(ocr, "ocr_image", lambda img: engine_calls.append(img.shape) or [])
    return SimpleNamespace(session=session, tmp=tmp_path, ocr_calls=engine_calls, monkeypatch=monkeypatch)


def add_file(world, file_id, path, page_count, status="ready"):
    with world.session() as db:
        db.add(PlanFile(id=file_id, project_id="project", filename=f"{file_id}.pdf", path=path, size_bytes=1,
                        status=status, page_count=page_count))
        db.commit()


def add_sheet(world, sheet_id, file_id, index, image, state=None):
    with world.session() as db:
        db.add(Sheet(id=sheet_id, project_id="project", file_id=file_id, page_index=index, number=f"Page {index + 1}",
                     title="", image_path=image, thumb_path=image, width=SIZE[0], height=SIZE[1], dpi=150))
        if state is not None:
            db.add(WallPage(sheet_id=sheet_id, ocr=state))
        db.commit()


class NoRender:
    """Stands in for the render process: every page is rendered in this process instead."""

    def take(self, index):
        return None

    def close(self):
        pass


def pending_state():
    return fb.read_state(fb.SCANNED_PENDING, fb.SCANNED_REASON)


# ---------------------------------------------------------------- upload: no OCR while the PDF renders

def test_upload_never_runs_ocr_and_saves_scanned_pages_as_pending(world):
    path = build_pdf(world.tmp / "plans.pdf", ["scan", "text", "scan", "scan"])
    add_file(world, "file", path, 4, status="processing")
    saved = []
    world.monkeypatch.setattr(pp, "PageRenderer", lambda path, jobs: NoRender())
    world.monkeypatch.setattr(pp, "_start_context_capture", lambda db, plan, document: True)
    world.monkeypatch.setattr(pp, "_save_rendered_context",
                              lambda db, read, sheet, words, ocr_pending=False: saved.append((sheet.id, ocr_pending)) or True)

    pp.process_file("file")

    assert world.ocr_calls == []  # the OCR engine is never reached by the upload
    with world.session() as db:
        plan = db.get(PlanFile, "file")
        sheets = db.query(Sheet).filter_by(file_id="file").order_by(Sheet.page_index).all()
        states = {row.sheet_id: row.ocr for row in db.query(WallPage).all()}
    assert plan.status == "ready" and plan.error is None
    scanned = [sheet.id for sheet in sheets if sheet.page_index != 1]
    assert [sheet_id for sheet_id, _ in saved] == [sheet.id for sheet in sheets]
    assert dict(saved) == {sheet.id: sheet.page_index != 1 for sheet in sheets}  # the context rows say waiting for OCR
    assert set(states) == set(scanned)
    for sheet_id in scanned:
        assert states[sheet_id]["status"] == "ocr pending"
        assert states[sheet_id]["reason"] == "scanned page, OCR queued"


# ---------------------------------------------------------------- queueing: order, cap, timeout

def make_scanned_sheets(world, count, file_id="file"):
    add_file(world, file_id, str(world.tmp / "none.pdf"), count)
    for index in range(count):
        add_sheet(world, f"s{index:02d}", file_id, index, sheet_png(world.tmp / f"s{index:02d}.png"), pending_state())


def test_queue_takes_scanned_pages_in_order_up_to_the_cap_and_skips_the_rest(world):
    make_scanned_sheets(world, 15)
    with world.session() as db:
        queued, skipped = fb.queue_scanned_pages(db, "file")
    assert [sheet_id for sheet_id, _ in queued] == [f"s{i:02d}" for i in range(12)]
    assert {limit for _, limit in queued} == {600}
    assert skipped == ["s12", "s13", "s14"]
    with world.session() as db:
        queued_page = db.get(WallPage, "s00").ocr
        skipped_page = db.get(WallPage, "s14").ocr
        counts = fb.waiting_counts(db, ["file"])
    assert fb.page_state(db.get(WallPage, "s00"))["pending"] is True
    assert fb.page_state(db.get(WallPage, "s14"))["status"] == "skipped: over the per-PDF limit"
    assert fb.page_state(db.get(WallPage, "s14"))["pending"] is False  # the page's own retry button still works
    assert queued_page["status"] == "ocr pending" and skipped_page["status"] == "skipped: over the per-PDF limit"
    assert counts == {"file": 12}  # the file's counter: pages still waiting for their OCR


def test_worker_queues_one_task_per_page_with_the_page_timeout(world, monkeypatch):
    make_scanned_sheets(world, 3)
    sent = []

    class FakeTask:
        def delay(self, sheet_id, time_limit_s):
            sent.append((sheet_id, time_limit_s))
            return SimpleNamespace(id="t")

    monkeypatch.setattr(worker, "retry_page_ocr_task", FakeTask())
    worker._queue_scanned_ocr("file")
    assert sent == [("s00", 600), ("s01", 600), ("s02", 600)]


def test_a_page_that_cannot_be_queued_is_not_left_pending(world, monkeypatch):
    make_scanned_sheets(world, 2)

    class Down:
        def delay(self, sheet_id, time_limit_s):
            raise OSError("broker down")

    monkeypatch.setattr(worker, "retry_page_ocr_task", Down())
    worker._queue_scanned_ocr("file")
    with world.session() as db:
        assert fb.page_state(db.get(WallPage, "s00"))["status"] == "could not read"
        assert fb.page_state(db.get(WallPage, "s00"))["pending"] is False


# ---------------------------------------------------------------- the OCR task: budget, failure, context

def test_the_task_reads_with_the_page_timeout_and_a_failure_leaves_the_file_ready(world, monkeypatch):
    add_file(world, "file", str(world.tmp / "none.pdf"), 1)
    add_sheet(world, "s00", "file", 0, sheet_png(world.tmp / "s00.png"), pending_state())
    limits = []
    monkeypatch.setattr(ocr, "ocr_scaled", lambda img, side, timeout_s=None: limits.append(timeout_s) or [])
    worker.retry_page_ocr_task("s00", 600)
    assert limits == [600]

    def broken(img, side, timeout_s=None):
        raise RuntimeError("PaddleOCR crashed")

    monkeypatch.setattr(ocr, "ocr_scaled", broken)
    worker.retry_page_ocr_task("s00", 600)  # a failure is kept on the page, never raised
    with world.session() as db:
        assert fb.page_state(db.get(WallPage, "s00"))["status"] == "could not read"
        assert db.get(PlanFile, "file").status == "ready"


def test_the_context_is_saved_again_from_the_ocr_words_without_rendering(world, monkeypatch):
    path = build_pdf(world.tmp / "scan.pdf", ["scan"])
    add_file(world, "file", path, 1)
    add_sheet(world, "s00", "file", 0, sheet_png(world.tmp / "s00.png"), pending_state())
    words = [word("A-101", [420, 300, 480, 320]), word("FLOOR PLAN", [420, 340, 560, 360])]
    monkeypatch.setattr(ocr, "ocr_image", lambda img: list(words))
    monkeypatch.setattr(pp, "_render", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no render after OCR")))
    saved = []
    monkeypatch.setattr(pp, "_save_rendered_context",
                        lambda db, read, sheet, ocr_words, ocr_pending=False: saved.append(
                            (sheet.id, sheet.number, sheet.title, [w["text"] for w in ocr_words or []], ocr_pending)) or True)

    worker.retry_page_ocr_task("s00", 600)

    assert saved == [("s00", "A-101", "FLOOR PLAN", ["A-101", "FLOOR PLAN"], False)]
    with world.session() as db:
        sheet = db.get(Sheet, "s00")
        assert (sheet.number, sheet.title) == ("A-101", "FLOOR PLAN")
        assert fb.page_state(db.get(WallPage, "s00"))["status"] == "read"


def test_a_failed_read_saves_the_context_as_needing_ocr_not_as_pending(world, monkeypatch):
    path = build_pdf(world.tmp / "scan.pdf", ["scan"])
    add_file(world, "file", path, 1)
    add_sheet(world, "s00", "file", 0, sheet_png(world.tmp / "s00.png"), pending_state())
    monkeypatch.setattr(ocr, "ocr_image", lambda img: [])
    saved = []
    monkeypatch.setattr(pp, "_save_rendered_context",
                        lambda db, read, sheet, ocr_words, ocr_pending=False: saved.append(ocr_words) or True)

    worker.retry_page_ocr_task("s00", 600)

    assert saved == [[]]  # no words: the page's context row records that no OCR text was found
    with world.session() as db:
        assert fb.page_state(db.get(WallPage, "s00"))["status"] == "could not read"
