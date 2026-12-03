"""Automatic OCR for pages with no usable text: which pages need it, the budget, the cache, the shrunk image, the
title block corner, and a run that goes on when OCR fails. The real OCR is never run here: `ocr_image` is stubbed."""

import time
from types import SimpleNamespace

import fitz
import numpy as np
import pytest
from PIL import Image

from app.core.config import settings
from app.services.ai import wall_workflow as ww
from app.services.documents import ocr, ocr_fallback as fb
from app.services.documents import pdf_processing as pp


def word(text, x0, y0, x1, y1):
    return {"text": text, "score": 0.9, "box": [x0, y0, x1, y1]}


class Stub:
    """A stand-in for ocr_image that records the image sizes it was given."""

    def __init__(self, words=None, error=None):
        self.words, self.error, self.shapes = words or [], error, []

    def __call__(self, img):
        self.shapes.append(img.shape[:2])
        if self.error:
            raise self.error
        return [dict(w) for w in self.words]


@pytest.fixture
def stub(monkeypatch):
    s = Stub([word("A-101", 10, 10, 90, 40)])
    monkeypatch.setattr(ocr, "ocr_image", s)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_max_side_px", 2800)
    monkeypatch.setattr(settings, "ocr_page_timeout_s", 120)
    monkeypatch.setattr(settings, "ocr_parallel", 1)
    return s


def make_sheet(tmp_path, name, size=(300, 200), number="Page 1", title=""):
    path = tmp_path / f"{name}.png"
    Image.new("RGB", size, "white").save(path)
    return SimpleNamespace(id=name, image_path=str(path), number=number, title=title, width=size[0], height=size[1],
                           page_index=0, dpi=150)


# ---------------------------------------------------------------- which pages need OCR

@pytest.mark.parametrize("lines, drawing, classification, identified, expected", [
    (0, True, {"kind": "floor_plan"}, True, "floor_plan"),
    (3, True, {"kind": "other", "has_wall_types": True}, True, "wall_types"),
    (0, True, {"kind": "legend"}, True, "legend"),
    (0, True, {"kind": "wall_schedule"}, True, "wall_schedule"),
    (0, True, None, False, "no_sheet_identity"),      # before the analysis: the title block gave nothing
    (0, True, {"kind": "detail"}, True, None),       # a drawing that does not matter and has an identity
    (0, True, {"kind": "other"}, False, "no_sheet_identity"),
    (8, True, {"kind": "floor_plan"}, False, None),   # enough text lines: no OCR
    (0, False, {"kind": "floor_plan"}, False, None),  # no drawing at all: nothing to read
])
def test_which_pages_need_ocr(lines, drawing, classification, identified, expected):
    assert fb.needs_ocr(lines, drawing, classification=classification, identified=identified) == expected


def pdf_with_pages(tmp_path):
    """0: outlined drawing (no text), 1: blank, 2: lots of text, 3: drawing with no text (another one), 4: detail."""
    doc = fitz.open()
    for i in range(5):
        page = doc.new_page(width=600, height=400)
        if i in (0, 3, 4):
            for k in range(30):
                page.draw_line((20 + k * 10, 20), (20 + k * 10, 300))
        if i == 2:
            for k in range(12):
                page.insert_text((20, 20 + k * 20), f"line {k} of text")
    path = str(tmp_path / "set.pdf")
    doc.save(path)
    return fitz.open(path)


def test_pages_that_need_ocr_before_and_after_the_page_analysis(tmp_path):
    document = pdf_with_pages(tmp_path)
    sheets = [SimpleNamespace(id=f"s{i}", page_index=i, dpi=150, number=f"Page {i + 1}" if i != 4 else "A-501",
                              title="") for i in range(5)]
    planned = [(s, SimpleNamespace(classification=None)) for s in sheets]
    # Before the analysis: only drawings without text and without a sheet number (pages 0 and 3).
    assert [s.id for s in fb.pages_needing_ocr(planned, document, after_classification=False)] == ["s0", "s3"]
    planned[0][1].classification = {"kind": "floor_plan"}
    planned[3][1].classification = {"kind": "other", "has_wall_types": True}
    planned[4][1].classification = {"kind": "detail"}
    planned[1][1].classification = {"kind": "floor_plan"}  # blank: no drawing
    planned[2][1].classification = {"kind": "floor_plan"}  # has text
    # After it: the wall-types page first, then the floor plan; the detail, blank and text pages are left alone.
    assert [s.id for s in fb.pages_needing_ocr(planned, document, after_classification=True)] == ["s3", "s0"]


# ---------------------------------------------------------------- the budget, the cache, the warning

def test_the_cap_stops_ocr_and_the_page_says_so(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 2)
    sheets = [make_sheet(tmp_path, f"p{i}") for i in range(5)]
    outcome = fb.read_pages(sheets, fb.OcrBudget())
    assert outcome.read == ["p0", "p1"] and outcome.capped == ["p2", "p3", "p4"] and len(stub.shapes) == 2
    note = fb.warning_for(outcome, "p3")
    assert "OCR was skipped for this page" in note and "2 OCR pages per PDF" in note
    assert fb.warning_for(outcome, "p0") is None
    assert fb.summary(outcome) == "OCR was skipped for 3 pages with no text layer."


def test_a_page_is_read_once_and_a_cached_page_is_free(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 1)
    first, second = make_sheet(tmp_path, "a"), make_sheet(tmp_path, "b")
    budget = fb.OcrBudget()
    fb.read_pages([first], budget)
    assert len(stub.shapes) == 1 and budget.used == 1
    again = fb.OcrBudget()
    outcome = fb.read_pages([first, second], again)  # a is cached (free), b takes the only slot
    assert len(stub.shapes) == 2 and outcome.read == ["a", "b"] and again.used == 1
    assert ocr.sheet_ocr(first.image_path, run=False)[0]["text"] == "A-101"


def test_the_budget_is_shared_by_the_two_passes(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 3)
    budget = fb.OcrBudget()
    fb.read_pages([make_sheet(tmp_path, "a"), make_sheet(tmp_path, "b")], budget)
    outcome = fb.read_pages([make_sheet(tmp_path, "c"), make_sheet(tmp_path, "d")], budget)
    assert outcome.read == ["c"] and outcome.capped == ["d"]


def test_ocr_that_fails_or_times_out_gives_a_warning_not_an_error(tmp_path, stub, monkeypatch):
    stub.error = ocr.OcrTimeout("slow")
    slow = make_sheet(tmp_path, "slow")
    outcome = fb.read_pages([slow], fb.OcrBudget())
    assert outcome.read == [] and "ran out of time" in fb.warning_for(outcome, "slow")
    assert outcome.states["slow"]["status"] == "timed out"
    stub.error = RuntimeError("model missing")
    outcome = fb.read_pages([make_sheet(tmp_path, "broken")], fb.OcrBudget())
    assert "could not read" in fb.warning_for(outcome, "broken")
    assert ocr.sheet_ocr(slow.image_path, run=False) is None  # nothing half-read is cached


def test_every_page_read_gets_a_state_and_the_cap_is_recorded(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 2)
    monkeypatch.setattr(settings, "ocr_engine", "paddle")
    cached = make_sheet(tmp_path, "c")
    ocr.save_cache(cached.image_path, [word("OLD", 1, 1, 9, 9)])
    sheets = [cached] + [make_sheet(tmp_path, f"p{i}") for i in range(3)]
    outcome = fb.read_pages(sheets, fb.OcrBudget())
    assert set(outcome.states) == {"c", "p0", "p1", "p2"}
    assert outcome.states["c"]["status"] == "read from cache" and outcome.states["c"]["engine"] is None
    assert outcome.states["p0"]["status"] == "read" and outcome.states["p0"]["engine"] == "paddle"
    assert outcome.states["p0"]["seconds"] >= 0 and outcome.states["p0"]["at"]
    skipped = outcome.states["p2"]
    assert skipped["status"] == "skipped: over the per-PDF limit" and "limit of 2" in skipped["reason"]
    assert skipped["seconds"] is None and outcome.capped == ["p2"]


def test_the_ocr_pass_gives_each_considered_page_its_state_and_leaves_the_run_done(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 1)
    document = pdf_with_pages(tmp_path)
    sheets = [make_sheet(tmp_path, "s0"), make_sheet(tmp_path, "s3")]
    sheets[0].page_index, sheets[1].page_index = 0, 3
    pages = [SimpleNamespace(classification={"kind": "floor_plan"}, catalog_warning=None, ocr=None) for _ in sheets]
    run = SimpleNamespace(result=None, status="done")
    ww._ocr_pass(Db(), run, document, list(zip(sheets, pages)), fb.OcrBudget(), {}, after_classification=True)
    assert pages[0].ocr["status"] == "read"
    assert pages[1].ocr["status"] == "skipped: over the per-PDF limit"
    assert run.status == "done"


def test_a_failed_page_ocr_is_a_plain_warning_and_the_run_stays_done(tmp_path, stub, monkeypatch):
    stub.error = RuntimeError("engine crashed")
    document = pdf_with_pages(tmp_path)
    sheet = make_sheet(tmp_path, "f0")
    page = SimpleNamespace(classification={"kind": "floor_plan"}, catalog_warning=None, ocr=None)
    run = SimpleNamespace(result=None, status="done")
    notes = {}
    ww._ocr_pass(Db(), run, document, [(sheet, page)], fb.OcrBudget(), notes, after_classification=True)
    assert page.ocr["status"] == "could not read" and page.ocr["reason"] == "the OCR engine stopped with an error"
    assert page.catalog_warning.startswith("OCR could not read this page (the OCR engine stopped with an error).")
    assert run.status == "done" and notes == {"f0": page.catalog_warning}


def test_a_broken_ocr_pass_still_gives_its_pages_a_state(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("paddle crashed")
    monkeypatch.setattr(fb, "read_pages", boom)
    document = pdf_with_pages(tmp_path)
    sheet = SimpleNamespace(id="s0", page_index=0, dpi=150, number="Page 1", title="")
    page = SimpleNamespace(classification=None, ocr=None, catalog_warning=None)
    run = SimpleNamespace(result=None, status="done")
    ww._ocr_pass(Db(), run, document, [(sheet, page)], fb.OcrBudget(), {}, after_classification=False)
    assert page.ocr["status"] == "could not read" and page.ocr["reason"] == "the OCR step stopped early"
    assert run.status == "done"


def test_a_retry_replaces_the_cache_only_when_the_new_read_has_words(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_engine", "paddle")
    sheet = make_sheet(tmp_path, "r")
    ocr.save_cache(sheet.image_path, [word("OLD", 1, 1, 9, 9)])
    db = FakeDb()
    stub.words = []
    state = fb.retry_page(db, sheet)
    assert state["status"] == "could not read" and state["reason"] == "no text was found on it"
    assert ocr.sheet_ocr(sheet.image_path, run=False)[0]["text"] == "OLD"  # nothing found: the cache is kept
    stub.words = [word("NEW", 1, 1, 9, 9)]
    state = fb.retry_page(db, sheet)
    assert state["status"] == "read" and state["engine"] == "paddle" and state["seconds"] >= 0
    assert ocr.sheet_ocr(sheet.image_path, run=False)[0]["text"] == "NEW"
    assert db.page.ocr == state and db.commits == 2


def test_a_retry_uses_the_retry_limit_and_a_timeout_keeps_the_cache(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_retry_timeout_s", 900)
    limits = []
    real = ocr.reread_sheet
    monkeypatch.setattr(ocr, "reread_sheet", lambda path, timeout: limits.append(timeout) or real(path, timeout))
    sheet = make_sheet(tmp_path, "t")
    ocr.save_cache(sheet.image_path, [word("OLD", 1, 1, 9, 9)])
    stub.error = ocr.OcrTimeout("slow")
    db = FakeDb()
    state = fb.retry_page(db, sheet)
    assert limits == [900]
    assert state["status"] == "timed out" and "900 second retry limit" in state["reason"]
    assert ocr.sheet_ocr(sheet.image_path, run=False)[0]["text"] == "OLD"


def test_ocr_turned_off_is_reported_for_the_pages_that_needed_it(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", False)
    outcome = fb.read_pages([make_sheet(tmp_path, "x")], fb.OcrBudget())
    assert "turned off" in fb.warning_for(outcome, "x") and stub.shapes == []


def test_the_time_limit_stops_a_page_between_tiles():
    with ocr.time_limit(0.01):
        time.sleep(0.05)
        with pytest.raises(ocr.OcrTimeout):
            ocr._check_time()
    ocr._check_time()  # no limit outside the block


# ---------------------------------------------------------------- the shrunk image

def test_words_from_a_shrunk_image_come_back_in_sheet_pixels(stub):
    stub.words = [word("WT-3", 100, 50, 200, 80)]
    img = np.full((2000, 3000, 3), 255, np.uint8)
    words = ocr.ocr_scaled(img, 1500)
    assert stub.shapes == [(1000, 1500)]  # half size
    assert words[0]["box"] == [200.0, 100.0, 400.0, 160.0] and words[0]["text"] == "WT-3"


def test_a_small_image_is_not_resized(stub):
    stub.words = [word("A", 1, 2, 3, 4)]
    words = ocr.ocr_scaled(np.full((200, 300, 3), 255, np.uint8), 2800)
    assert stub.shapes == [(200, 300)] and words[0]["box"] == [1, 2, 3, 4]


def test_sheet_ocr_reads_the_shrunk_copy_and_caches_sheet_pixels(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_side_px", 150)
    sheet = make_sheet(tmp_path, "big", size=(300, 200))
    stub.words = [word("2A", 10, 10, 30, 20)]
    assert ocr.sheet_ocr(sheet.image_path)[0]["box"] == [20.0, 20.0, 60.0, 40.0]
    assert stub.shapes == [(100, 150)]


# ---------------------------------------------------------------- the title block corner

def test_the_corner_is_read_alone_and_mapped_back(stub):
    stub.words = [word("A-101", 10, 20, 110, 60)]
    img = np.full((1000, 2000, 3), 255, np.uint8)
    words = ocr.corner_ocr(img)
    assert stub.shapes == [(400, 800)]  # the right 40% and bottom 40%
    assert words[0]["box"] == [1210, 620, 1310, 660]


def drawing_page(text=""):
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    for k in range(20):
        page.draw_line((20 + k * 10, 20), (20 + k * 10, 300))
    if text:
        page.insert_text((20, 350), text)
    return page


def title_words():
    return [word("A-101", 1500, 900, 1700, 960), word("FIRST FLOOR PLAN", 1300, 1000, 1800, 1030)]


def test_a_page_with_no_text_gets_its_number_and_title_from_the_corner(tmp_path, stub, monkeypatch):
    sheet = make_sheet(tmp_path, "t", size=(2000, 1200))
    monkeypatch.setattr(fb, "read_title_corner", lambda path: title_words())
    number, title = pp._title_from_corner(drawing_page(), sheet.image_path, 2000, 1200, "", "file1", "", "")
    assert (number, title) == ("A-101", "FIRST FLOOR PLAN")
    # Sheet.number and title are filled only while they are the defaults.
    s = SimpleNamespace(number="Page 7", title="", width=2000, height=1200)
    assert fb.fill_identity(s, title_words()) and (s.number, s.title) == ("A-101", "FIRST FLOOR PLAN")
    kept = SimpleNamespace(number="A-2.0", title="PLAN", width=2000, height=1200)
    assert not fb.fill_identity(kept, title_words()) and (kept.number, kept.title) == ("A-2.0", "PLAN")


def test_the_corner_is_not_read_for_a_page_with_text_or_past_the_cap(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fb, "read_title_corner", lambda path: calls.append(path) or title_words())
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 1)
    pp._corner_reads.clear()
    text_page = drawing_page("This page has a real text layer on it")
    assert pp._title_from_corner(text_page, "x.png", 2000, 1200, "This page has a real text layer", "f", "", "") == ("", "")
    assert calls == []
    assert pp._title_from_corner(drawing_page(), "x.png", 2000, 1200, "", "f", "", "")[0] == "A-101"
    assert pp._title_from_corner(drawing_page(), "x.png", 2000, 1200, "", "f", "", "") == ("", "")  # cap of 1 reached
    assert len(calls) == 1
    pp._corner_reads.clear()


def test_a_failing_corner_read_leaves_the_page_as_it_was(monkeypatch):
    def boom(path):
        raise RuntimeError("no model")
    monkeypatch.setattr(fb, "read_title_corner", boom)
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 5)
    pp._corner_reads.clear()
    assert pp._title_from_corner(drawing_page(), "x.png", 2000, 1200, "", "g", "", "") == ("", "")
    pp._corner_reads.clear()


# ---------------------------------------------------------------- the workflow

class Db:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


class FakeDb(Db):
    """A session with one WallPage for the retry: get returns it, commit counts."""

    def __init__(self):
        super().__init__()
        self.page = SimpleNamespace(ocr=None)

    def get(self, model, key):
        return self.page

    def add(self, obj):
        self.page = obj


def test_the_ocr_pass_warns_the_capped_pages_and_the_run_goes_on(tmp_path, stub, monkeypatch):
    monkeypatch.setattr(settings, "ocr_max_pages_per_pdf", 1)
    document = pdf_with_pages(tmp_path)
    sheets = [make_sheet(tmp_path, "s0"), make_sheet(tmp_path, "s3")]
    sheets[0].page_index, sheets[1].page_index = 0, 3
    pages = [SimpleNamespace(classification={"kind": "floor_plan"}, catalog_warning=None) for _ in sheets]
    planned = list(zip(sheets, pages))
    notes, run = {}, SimpleNamespace(result=None)
    ww._ocr_pass(Db(), run, document, planned, fb.OcrBudget(), notes, after_classification=True)
    assert pages[0].catalog_warning is None and "OCR was skipped" in pages[1].catalog_warning
    assert notes == {"s3": pages[1].catalog_warning} and run.result["stage"] == "ocr"
    assert "OCR was skipped for 1 page" in run.result["ocr_note"]


def test_an_ocr_pass_that_breaks_does_not_stop_the_analysis(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("paddle crashed")
    monkeypatch.setattr(fb, "read_pages", boom)
    document = pdf_with_pages(tmp_path)
    sheet = SimpleNamespace(id="s0", page_index=0, dpi=150, number="Page 1", title="")
    ww._ocr_pass(Db(), SimpleNamespace(result=None), document, [(sheet, SimpleNamespace(classification=None))], fb.OcrBudget(),
                 {}, after_classification=False)


def test_the_text_comes_from_ocr_when_the_text_layer_is_nearly_empty(tmp_path, stub):
    document = pdf_with_pages(tmp_path)
    sheet = make_sheet(tmp_path, "t0")
    assert ww._text_source(sheet, document) == ([], None)
    stub.words = [word("WALL TYPES", 10, 10, 90, 20)]
    fb.read_pages([sheet], fb.OcrBudget())
    lines, source = ww._text_source(sheet, document)
    assert source == "ocr" and lines == [{"text": "WALL TYPES", "box": [10, 10, 90, 20]}]
    assert ww._text(sheet, document) == lines
    full = SimpleNamespace(**{**vars(sheet), "page_index": 2})  # a page with a real text layer keeps its own text
    assert ww._text_source(full, document)[1] == "text"


def test_upload_time_sheet_ocr_has_no_time_limit_but_the_fallback_does(tmp_path, monkeypatch):
    """A scanned page read at upload must finish; only the optional fallback runs on a budget."""
    path = tmp_path / "s.png"
    Image.new("RGB", (100, 80), "white").save(path)
    seen = []
    monkeypatch.setattr(ocr, "ocr_scaled", lambda img, side, timeout: seen.append(timeout) or [])
    monkeypatch.setattr(ocr, "ocr_enabled", lambda: True)
    ocr.sheet_ocr(str(path))
    (tmp_path / "s_ocr.json").unlink(missing_ok=True)
    ocr.sheet_ocr(str(path), timeout_s=600)
    assert seen == [None, 600]
