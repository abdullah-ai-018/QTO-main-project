"""PDF processing: the table search never touches a closed page, every page's context is saved with a final status, OCR
runs only where a page has no text layer, and the sheets of a PDF open only once its processing is done."""

import logging
import time
from types import SimpleNamespace

import fitz
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core import context_db
from app.core.config import settings
from app.core.db import Base
from app.models import Organization, PlanFile, Project, Sheet, WallPage
from app.services.context import extract, indexing, store
from app.services.documents import pdf_processing as pp
from app.services.documents.ocr_fallback import CORNER_REASON, SCANNED_PENDING, SCANNED_REASON


def _tick():
    return None


class ClosedDocumentPage:
    """A page as PyMuPDF behaves once its document is closed: searching it raises. The search must never reach it then."""

    def __init__(self, doc):
        self.doc = doc

    def find_tables(self):
        if self.doc.closed:
            raise AssertionError("page is None")
        return SimpleNamespace(tables=[])


class SpinningPage:
    """A table search that keeps calling functions and never finishes (the time budget must stop it)."""

    def find_tables(self):
        while True:
            _tick()


def _sheet(**overrides):
    values = dict(id="page", project_id="project", file_id="pdf", page_index=0, number="A-101", title="Plan",
                  width=600, height=800, dpi=72, image_path="missing.png", thumb_path="missing-thumb.png",
                  scale_source="none", scale_verified=False)
    values.update(overrides)
    return Sheet(**values)


# ---------- the table search and the closed page ----------

def test_a_table_search_on_a_closed_page_is_a_note_never_an_exception(caplog):
    page = ClosedDocumentPage(SimpleNamespace(closed=True))
    with caplog.at_level(logging.WARNING):
        tables, note = extract.page_tables(page, fitz.Matrix(1, 1), 5)
    assert tables is None and note == pp.TABLE_FAILED_NOTE
    assert "page is None" in caplog.text


def test_the_search_runs_inside_the_document_lifetime_and_has_finished_when_it_returns():
    doc = SimpleNamespace(closed=False)
    seen_open = []

    class Page:
        def find_tables(self):
            seen_open.append(not doc.closed)
            return SimpleNamespace(tables=[])

    assert extract.page_tables(Page(), fitz.Matrix(1, 1), 5) == ([], extract.NO_TABLES_NOTE)
    doc.closed = True  # the caller closes its document only now
    assert seen_open == [True]


def test_a_real_page_whose_document_closed_gives_a_note_and_no_crash():
    with fitz.open() as doc:
        doc.new_page()
        read = pp.PageRead.from_page(doc[0])
    # The document is closed here, as process_file closes it before a page's read is used again.
    tables, note = extract._page_tables(read, fitz.Matrix(1, 1))  # must not raise
    assert note in (pp.TABLE_FAILED_NOTE, extract.NO_TABLES_NOTE)


def test_a_table_search_past_its_budget_says_so_and_returns():
    started = time.monotonic()
    assert extract.page_tables(SpinningPage(), fitz.Matrix(1, 1), 0.2) == (None, pp.TABLE_BUDGET_NOTE)
    assert time.monotonic() - started < 3


def test_a_page_with_no_tables_saves_a_no_tables_note_at_once():
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((40, 40), "FIRST FLOOR PLAN")
        payload = extract.extract_page_context(page, _sheet())
    assert payload["metadata"]["tables"] == {"count": 0, "note": "no tables", "budget_s": settings.table_time_budget_s}


# ---------- statuses and OCR ----------

def _pdf_pages(tmp_path):
    path = tmp_path / "sheets.pdf"
    with fitz.open() as pdf:
        text = pdf.new_page(width=600, height=800)
        text.insert_text((40, 40), "FLOOR PLAN WALL TYPE 2A")
        pdf.new_page(width=600, height=800)  # blank: no text, no drawing
        drawing = pdf.new_page(width=600, height=800)
        drawing.draw_rect(fitz.Rect(50, 50, 550, 750), color=(0, 0, 0), width=2)  # a drawing with no text layer
        pdf.save(path)
    return path


def test_every_page_gets_a_final_status(monkeypatch, tmp_path):
    main_engine = create_engine("sqlite://")
    Base.metadata.create_all(main_engine)
    primary = sessionmaker(bind=main_engine, expire_on_commit=False)
    secondary = sessionmaker(expire_on_commit=False)
    monkeypatch.setattr(settings, "context_database_url", f"sqlite:///{(tmp_path / 'context.db').as_posix()}")
    monkeypatch.setattr(context_db, "_engine", None)
    monkeypatch.setattr(context_db, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "ContextSessionLocal", secondary)
    monkeypatch.setattr(indexing, "SessionLocal", primary)
    path = _pdf_pages(tmp_path)
    with primary.begin() as db:
        db.add_all([Organization(id="org", name="Example"), Project(id="project", org_id="org", name="Example"),
                    PlanFile(id="pdf", project_id="project", filename="sheets.pdf", path=str(path), status="ready",
                             page_count=3, pages_done=3)])
        for i in range(3):
            db.add(Sheet(id=f"page-{i + 1}", project_id="project", file_id="pdf", page_index=i, number=f"A-10{i + 1}",
                         image_path=f"{i}.png", thumb_path=f"{i}-thumb.png", width=600, height=800, dpi=72))
    indexing.index_saved_pdf("pdf")
    with secondary() as db:
        statuses = store.page_statuses(db, "pdf")
    assert sorted(statuses) == ["page-1", "page-2", "page-3"]
    assert statuses["page-1"] == store.PAGE_OK
    assert statuses["page-2"] == store.PAGE_NO_TEXT
    assert statuses["page-3"] == store.PAGE_NEEDS_OCR
    assert set(statuses.values()) <= set(store.PAGE_FINAL)


def test_ocr_is_not_run_on_a_page_that_has_a_text_layer(monkeypatch):
    calls = []
    monkeypatch.setattr(extract, "sheet_ocr", lambda *args, **kwargs: calls.append(args) or [])
    monkeypatch.setattr(extract, "ocr_enabled", lambda: True)
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((40, 40), "FLOOR PLAN WALL TYPE 2A")
        payload = extract.extract_page_context(page, _sheet())
    assert payload["status"] == store.PAGE_OK
    assert calls == []


# ---------- the processing gate ----------

@pytest.fixture()
def gate(monkeypatch, tmp_path):
    main_engine = create_engine("sqlite://")
    Base.metadata.create_all(main_engine)
    primary = sessionmaker(bind=main_engine, expire_on_commit=False)
    secondary = sessionmaker(expire_on_commit=False)
    monkeypatch.setattr(settings, "context_database_url", f"sqlite:///{(tmp_path / 'context.db').as_posix()}")
    monkeypatch.setattr(context_db, "_engine", None)
    monkeypatch.setattr(context_db, "ContextSessionLocal", secondary)
    assert context_db.init_context_database()  # binds the context sessions to their database
    with primary.begin() as db:
        db.add_all([Organization(id="org", name="Example"), Project(id="project", org_id="org", name="Example")])
    return primary, secondary


def _add_pdf(db, status="ready", pages=2):
    db.add(PlanFile(id="pdf", project_id="project", filename="plans.pdf", path="plans.pdf", status=status,
                    page_count=pages, pages_done=pages))
    for i in range(pages):
        db.add(Sheet(id=f"page-{i + 1}", project_id="project", file_id="pdf", page_index=i, number=f"A-10{i + 1}",
                     image_path=f"{i}.png", thumb_path=f"{i}-thumb.png", width=600, height=800, dpi=72))
        db.add(WallPage(sheet_id=f"page-{i + 1}", classification={"kind": "floor_plan"}))


def _save_context(secondary, pages):
    """pages: {sheet id: status}. Saves each page's context row as the upload does."""
    with secondary() as context:
        store.ensure_document(context, document_id="pdf", project_id="project", filename="plans.pdf", page_count=len(pages),
                              original_path="plans.pdf", metadata={})
        for number, (page_id, status) in enumerate(pages.items(), 1):
            store.save_page_context(context, document_id="pdf", page_id=page_id, page_number=number,
                                    sheet_number=f"A-10{number}", title="", width=600, height=800, dpi=72,
                                    status=status, error=None if status == store.PAGE_OK else "reason")
        context.commit()


def test_the_gate_is_closed_while_the_pdf_is_still_rendering(gate):
    primary, _ = gate
    with primary.begin() as db:
        _add_pdf(db, status="processing", pages=3)
    with primary() as db:
        state = pp.processing_state(db, db.get(PlanFile, "pdf"))
    assert state["processing_done"] is False
    assert state["steps"][0]["key"] == "render" and state["steps"][0]["state"] == "running"
    assert state["blocking"].startswith("Rendering pages")


def test_the_gate_opens_once_every_step_is_done(gate):
    primary, secondary = gate
    with primary.begin() as db:
        _add_pdf(db)
    _save_context(secondary, {"page-1": store.PAGE_OK, "page-2": store.PAGE_NO_TEXT})
    with primary() as db:
        state = pp.processing_state(db, db.get(PlanFile, "pdf"))
        assert state["processing_done"] is True
        assert [step["state"] for step in state["steps"]] == ["done"] * 6
        pp.require_processed(db, db.get(Sheet, "page-1"))  # no error: the sheet opens


def test_a_page_without_saved_text_keeps_the_gate_closed(gate):
    primary, secondary = gate
    with primary.begin() as db:
        _add_pdf(db)
    _save_context(secondary, {"page-1": store.PAGE_OK})
    with primary() as db:
        with pytest.raises(HTTPException) as refused:
            pp.require_processed(db, db.get(Sheet, "page-1"))
    assert refused.value.status_code == 409
    assert refused.value.detail == "Processing is not finished yet: Saving page text: 1 of 2"


def test_a_scanned_page_still_waiting_for_ocr_is_shown_but_does_not_lock_the_pdf(gate):
    primary, secondary = gate
    with primary.begin() as db:
        _add_pdf(db)
        db.query(WallPage).filter_by(sheet_id="page-2").update(
            {"ocr": {"status": SCANNED_PENDING, "reason": SCANNED_REASON}})
    _save_context(secondary, {"page-1": store.PAGE_OK, "page-2": store.PAGE_NEEDS_OCR})
    with primary() as db:
        state = pp.processing_state(db, db.get(PlanFile, "pdf"))
    assert state["processing_done"] is True and state["blocking"] == ""
    ocr = next(step for step in state["steps"] if step["key"] == "ocr")
    assert ocr["state"] == "running" and ocr["message"] == "Reading scanned pages with OCR: 1 left"


def test_an_unreadable_title_corner_is_a_step_of_its_own(gate):
    primary, secondary = gate
    with primary.begin() as db:
        _add_pdf(db)
        db.query(WallPage).filter_by(sheet_id="page-1").update(
            {"ocr": {"status": SCANNED_PENDING, "reason": CORNER_REASON}})
    _save_context(secondary, {"page-1": store.PAGE_NEEDS_OCR, "page-2": store.PAGE_OK})
    with primary() as db:
        state = pp.processing_state(db, db.get(PlanFile, "pdf"))
    steps = {step["key"]: step for step in state["steps"]}
    assert steps["title_block"]["state"] == "running"
    assert steps["title_block"]["message"] == "Reading sheet numbers and titles: 1 left"


def test_a_page_whose_context_failed_is_reported_by_number(gate):
    primary, secondary = gate
    with primary.begin() as db:
        _add_pdf(db)
    _save_context(secondary, {"page-1": store.PAGE_OK, "page-2": store.PAGE_FAILED})
    with primary() as db:
        state = pp.processing_state(db, db.get(PlanFile, "pdf"))
    step = next(step for step in state["steps"] if step["key"] == "page_text")
    assert step["state"] == "failed"
    assert step["message"] == "Page text could not be saved for page(s) 2. Retry indexing."
