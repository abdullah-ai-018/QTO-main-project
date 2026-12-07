"""Scanned pages are not read while their PDF renders: each is saved as "ocr pending", and one OCR task per page is queued
after the render (in page order, within ocr_max_pages_per_pdf, each with ocr_page_timeout_s). A failed read never fails
the file, and a page's context is saved again from its OCR words without rendering the PDF again. No real OCR runs: the
engine (ocr.ocr_image) is stubbed."""

import io
from types import SimpleNamespace

import fitz
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import worker
from app.core import db as core_db
from app.core.config import Settings, settings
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
        elif kind == "outline":  # drawn lines only: the text is outlined, there is no text layer and no picture
            for n in range(40):
                page.draw_line((20 + n * 12, 20), (20 + n * 12, 380))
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
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 0)  # no cap: every page that needs OCR is queued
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


def test_with_no_cap_all_forty_scanned_pages_are_queued_in_page_order(world):
    make_scanned_sheets(world, 40)
    with world.session() as db:
        queued, skipped = fb.queue_scanned_pages(db, "file")
    assert [sheet_id for sheet_id, _, _ in queued] == [f"s{i:02d}" for i in range(40)]
    assert skipped == []
    with world.session() as db:
        assert all(fb.page_state(db.get(WallPage, f"s{i:02d}"))["pending"] for i in range(40))
        assert fb.waiting_counts(db, ["file"]) == {"file": 40}


def test_a_cap_above_zero_takes_pages_in_order_and_skips_the_rest(world, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 12)
    make_scanned_sheets(world, 15)
    with world.session() as db:
        queued, skipped = fb.queue_scanned_pages(db, "file")
    assert [sheet_id for sheet_id, _, _ in queued] == [f"s{i:02d}" for i in range(12)]
    assert {limit for _, limit, _ in queued} == {600}
    assert {kind for _, _, kind in queued} == {"scanned"}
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


@pytest.mark.parametrize("error", [OSError("broker down"), RuntimeError("unexpected")])
def test_a_page_that_cannot_be_queued_is_marked_could_not_read(world, monkeypatch, error):
    make_scanned_sheets(world, 2)

    class Down:
        def delay(self, sheet_id, time_limit_s):
            raise error

    monkeypatch.setattr(worker, "retry_page_ocr_task", Down())
    worker._queue_scanned_ocr("file")
    with world.session() as db:
        for sheet_id in ("s00", "s01"):  # both pages, not only the first
            state = fb.page_state(db.get(WallPage, sheet_id))
            assert state["status"] == "could not read"
            assert state["reason"] == "could not reach the worker to read this page"
            assert state["pending"] is False


def test_ocr_tasks_have_a_hard_and_a_soft_time_limit_from_settings():
    assert worker.retry_page_ocr_task.time_limit == settings.ocr_task_hard_limit_s == 1560
    assert worker.retry_page_ocr_task.soft_time_limit == settings.ocr_task_soft_limit_s == 1440
    assert worker.read_title_corner_task.time_limit == 1560
    assert worker.read_title_corner_task.soft_time_limit == 1440


def test_the_default_cap_is_zero_which_means_no_limit(monkeypatch):
    monkeypatch.delenv("OCR_MAX_PAGES_PER_PDF", raising=False)
    assert Settings().ocr_max_pages_per_pdf == 0
    assert fb.OcrBudget().left() is None  # no limit for a PDF


def test_a_stuck_page_times_out_and_the_next_page_still_runs(world, monkeypatch):
    make_scanned_sheets(world, 2)
    calls = []

    def stuck_then_fine(img, side, timeout_s=None):
        calls.append(timeout_s)
        if len(calls) == 1:
            raise SoftTimeLimitExceeded()  # the worker's soft time limit reached while this page is read
        return [word("A-101", [420, 300, 480, 320])]

    monkeypatch.setattr(ocr, "ocr_scaled", stuck_then_fine)
    monkeypatch.setattr(pp, "_save_rendered_context", lambda *a, **k: True)
    worker.retry_page_ocr_task("s00", 600)
    worker.retry_page_ocr_task("s01", 600)

    assert len(calls) == 2  # the second page was read after the first one timed out
    with world.session() as db:
        first = fb.page_state(db.get(WallPage, "s00"))
        second = fb.page_state(db.get(WallPage, "s01"))
    assert first["status"] == "timed out"
    assert first["reason"] == "OCR took longer than 24 minutes, skipped; you can retry it from the page list"
    assert first["pending"] is False
    assert second["status"] == "read"


def test_a_timed_out_page_can_be_retried_and_is_read(world, monkeypatch):
    add_file(world, "file", str(world.tmp / "none.pdf"), 1)
    add_sheet(world, "s00", "file", 0, sheet_png(world.tmp / "s00.png"),
              fb.read_state(fb.TIMED_OUT, "OCR took longer than 24 minutes, skipped; you can retry it from the page list"))
    monkeypatch.setattr(ocr, "ocr_image", lambda img: [word("A-101", [420, 300, 480, 320])])
    monkeypatch.setattr(pp, "_save_rendered_context", lambda *a, **k: True)
    worker.retry_page_ocr_task("s00")  # the estimator's retry: no time given, so the retry limit applies
    with world.session() as db:
        state = fb.page_state(db.get(WallPage, "s00"))
    assert state["status"] == "read" and state["pending"] is False


def test_a_title_corner_task_that_hits_the_soft_limit_is_saved_as_timed_out(world, monkeypatch):
    add_outlined_page(world, monkeypatch)

    def soft(img, side, timeout_s=None):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(ocr, "ocr_scaled", soft)
    worker.read_title_corner_task("s00", 600)
    with world.session() as db:
        state = fb.page_state(db.get(WallPage, "s00"))
    assert state["status"] == "timed out" and state["pending"] is False
    assert "OCR took longer than 24 minutes" in state["reason"]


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


# ---------------------------------------------------------------- outlined drawings: the title block corner

def test_upload_defers_the_title_corner_of_an_outlined_drawing(world):
    path = build_pdf(world.tmp / "outline.pdf", ["outline", "text"])
    add_file(world, "file", path, 2, status="processing")
    world.monkeypatch.setattr(pp, "PageRenderer", lambda path, jobs: NoRender())
    world.monkeypatch.setattr(pp, "_start_context_capture", lambda db, plan, document: False)

    pp.process_file("file")

    assert world.ocr_calls == []  # the title block is not read while the PDF renders
    with world.session() as db:
        plan = db.get(PlanFile, "file")
        outlined = db.query(Sheet).filter_by(file_id="file", page_index=0).one()
        states = {row.sheet_id: row.ocr for row in db.query(WallPage).all()}
    assert plan.status == "ready" and plan.error is None
    assert outlined.number == "Page 1"
    assert list(states) == [outlined.id]  # the text page has no OCR state
    assert states[outlined.id]["status"] == "ocr pending"
    assert states[outlined.id]["reason"] == "title corner, OCR queued"


def test_only_an_outlined_drawing_waits_for_its_title_block(world):
    text = fitz.open(build_pdf(world.tmp / "text.pdf", ["text"]))
    outline = fitz.open(build_pdf(world.tmp / "outline2.pdf", ["outline"]))
    text_read = pp.PageRead.from_page(text[0])
    outline_read = pp.PageRead.from_page(outline[0])
    assert not pp.corner_waits(text_read, pp.page_text(text_read))
    assert pp.corner_waits(outline_read, pp.page_text(outline_read))
    text.close()
    outline.close()


def test_scanned_and_outlined_pages_share_the_cap_in_page_order(world, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 12)
    add_file(world, "file", str(world.tmp / "none.pdf"), 15)
    for index in range(15):
        reason = fb.CORNER_REASON if index % 3 == 0 else fb.SCANNED_REASON
        add_sheet(world, f"s{index:02d}", "file", index, sheet_png(world.tmp / f"s{index:02d}.png"),
                  fb.read_state(fb.SCANNED_PENDING, reason))
    with world.session() as db:
        queued, skipped = fb.queue_scanned_pages(db, "file")
    assert [sheet_id for sheet_id, _, _ in queued] == [f"s{i:02d}" for i in range(12)]
    assert [kind for _, _, kind in queued] == ["corner" if i % 3 == 0 else "scanned" for i in range(12)]
    assert skipped == ["s12", "s13", "s14"]


def add_outlined_page(world, monkeypatch):
    path = build_pdf(world.tmp / "outline.pdf", ["outline"])
    add_file(world, "file", path, 1)
    add_sheet(world, "s00", "file", 0, sheet_png(world.tmp / "s00.png"),
              fb.read_state(fb.SCANNED_PENDING, fb.CORNER_REASON))


def test_the_corner_task_reads_the_title_block_and_saves_the_context_again(world, monkeypatch):
    add_outlined_page(world, monkeypatch)
    # The corner is read as its own image: boxes come back offset by the corner origin (360, 240) to sheet pixels.
    crop_words = [word("A-101", [60, 60, 120, 80]), word("FLOOR PLAN", [60, 100, 200, 120])]
    monkeypatch.setattr(ocr, "ocr_image", lambda img: list(crop_words))
    monkeypatch.setattr(pp, "_render", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no render after the read")))
    saved = []
    monkeypatch.setattr(pp, "_save_rendered_context",
                        lambda db, read, sheet, ocr_words, ocr_pending=False: saved.append(
                            (sheet.number, sheet.title, ocr_words, ocr_pending)) or True)

    worker.read_title_corner_task("s00", 600)

    assert saved == [("A-101", "FLOOR PLAN", [], False)]  # the full text is still unread: the context says so
    with world.session() as db:
        sheet = db.get(Sheet, "s00")
        assert (sheet.number, sheet.title) == ("A-101", "FLOOR PLAN")
        assert fb.page_state(db.get(WallPage, "s00"))["status"] == "read"


def test_a_failed_title_block_read_keeps_the_page_and_the_upload_ready(world, monkeypatch):
    add_outlined_page(world, monkeypatch)

    def crashed(img):
        raise RuntimeError("PaddleOCR crashed")

    monkeypatch.setattr(ocr, "ocr_image", crashed)
    worker.read_title_corner_task("s00", 600)
    with world.session() as db:
        assert fb.page_state(db.get(WallPage, "s00"))["status"] == "could not read"
        assert db.get(Sheet, "s00").number == "Page 1"
        assert db.get(PlanFile, "file").status == "ready"


def test_a_title_block_read_that_runs_out_of_time_is_saved_as_timed_out(world, monkeypatch):
    add_outlined_page(world, monkeypatch)

    def slow(img):
        raise ocr.OcrTimeout("slow")

    monkeypatch.setattr(ocr, "ocr_image", slow)
    worker.read_title_corner_task("s00", 600)
    with world.session() as db:
        assert fb.page_state(db.get(WallPage, "s00"))["status"] == "timed out"
        assert db.get(PlanFile, "file").status == "ready"


@pytest.mark.parametrize("read", ["retry_page", "read_corner_page"])
def test_no_transaction_is_open_while_ocr_reads_a_page(monkeypatch, read):
    """OCR takes minutes: a transaction left open across it holds table locks that block the startup migration."""
    from types import SimpleNamespace

    from app.services.documents import ocr, ocr_fallback as fb

    events = []

    class Db:
        def get(self, model, key):
            return SimpleNamespace(ocr=None)

        def add(self, row):
            pass

        def commit(self):
            events.append("commit")

        def rollback(self):
            pass

    monkeypatch.setattr(fb, "ocr_enabled", lambda: True)
    monkeypatch.setattr(ocr, "reread_sheet", lambda *a: events.append("read") or [])
    monkeypatch.setattr(fb, "read_title_corner", lambda *a: events.append("read") or [])
    getattr(fb, read)(Db(), SimpleNamespace(id="s1", image_path="x.png"))
    assert events[:2] == ["commit", "read"]
