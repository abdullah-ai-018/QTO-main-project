"""One read per PDF page: shifted fonts are decoded, the table search has a time budget, and every page gets a context row."""

import threading
import time

import fitz
import pytest

from app.models import Sheet
from app.services.context import extract
from app.services.documents import pdf_processing as pp

WORDS = "WALL TYPE PARTITION FLOOR PLAN UNDERSIDE OF STRUCTURE"


def _raw(text: str, shift: int = -29) -> str:
    """How a font without a Unicode map stores the text: every character moved by a constant."""
    return pp.shift_text(text, shift)


# A shifted font: the decoded text is clean, the raw codes are real characters minus 29.
def test_a_shifted_font_is_found_from_its_words_and_decoded():
    raw = _raw(WORDS)
    assert raw != WORDS and "\x03" in raw  # spaces are stored as \x03 in this kind of font
    shift = pp.font_shift(raw)
    assert shift == 29
    assert pp.shift_text(raw, shift) == WORDS


def test_normal_text_is_not_shifted():
    assert pp.font_shift(WORDS) == 0
    assert pp.font_shift("A-101 FIRST FLOOR PLAN 1/4\" = 1'-0\" 3 5/8\" METAL STUD @ 16\" O.C.") == 0


def test_a_shift_is_found_for_any_constant_not_only_this_one():
    raw = _raw(WORDS, shift=-17)
    assert pp.font_shift(raw) == 17
    assert pp.shift_text(raw, 17) == WORDS


def test_callouts_in_a_shifted_font_decode_when_the_font_has_words():
    # "2A" and "3B" carry no dictionary word; the shift is taken from the font's words and applied to every span of it.
    spans = [{"font": "Shift", "text": _raw(WORDS)}, {"font": "Shift", "text": _raw("2A")},
             {"font": "Shift", "text": _raw("3B")}, {"font": "Arial", "text": "2A"}]
    blocks = [{"lines": [{"spans": [span]} for span in spans]}]
    applied = pp.repair_shifted_fonts(blocks)
    decoded = [span["text"] for line in blocks[0]["lines"] for span in line["spans"]]
    assert applied == {"Shift": 29}
    assert decoded[0] == WORDS and decoded[1] == "2A" and decoded[2] == "3B"
    assert decoded[3] == "2A"  # the normal font is left alone


def test_a_font_with_only_callouts_is_decoded_by_printable_range():
    raw = _raw("2A 3B 4C 1A")
    assert pp.font_shift(raw + " " + raw) == 29
    assert pp.shift_text(raw, 29) == "2A 3B 4C 1A"


def test_budget_stops_a_search_that_runs_too_long_and_says_so():
    def spin():  # a search that keeps calling functions, as find_tables does
        while True:
            _tick()

    started = time.monotonic()
    result, note = pp.budgeted(spin, 0.2)
    assert result is None and note == "tables skipped: time limit"
    assert time.monotonic() - started < 3


def test_a_search_within_its_budget_keeps_its_result():
    assert pp.budgeted(lambda: [1, 2], 5) == ([1, 2], "")


def _tick():
    return None


def _sheet(**overrides):
    values = dict(id="page", project_id="project", file_id="pdf", page_index=0, number="A-101", title="Plan",
                  width=600, height=800, dpi=72, image_path="page.png", thumb_path="thumb.png",
                  scale_source="none", scale_verified=False)
    values.update(overrides)
    return Sheet(**values)


def test_a_page_whose_tables_run_out_of_time_keeps_its_text_and_records_the_note(monkeypatch):
    monkeypatch.setattr(extract.settings, "table_time_budget_s", 0.2)

    def slow_tables(page, transform):
        while True:
            _tick()

    monkeypatch.setattr(extract, "_tables", slow_tables)
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((40, 40), "FIRST FLOOR PLAN")
        page.insert_text((40, 60), "WALL TYPE 2A")
        payload = extract.extract_page_context(page, _sheet())
    assert payload["status"] == "ready"
    assert any("WALL TYPE 2A" in row["text"] for row in payload["texts"])
    assert payload["metadata"]["tables"]["note"] == "tables skipped: time limit"
    assert payload["metadata"]["tables"]["count"] == 0


def test_a_page_read_by_the_render_process_keeps_the_tables_it_reported():
    read = pp.PageRead(index=0, width=600, height=800, rotation=0, matrix=[1, 0, 0, 1, 0, 0],
                       blocks=[{"lines": [{"spans": [{"font": "A", "text": "WALL TYPE 1", "bbox": [40, 40, 120, 52],
                                                      "size": 10}], "bbox": [40, 40, 120, 52]}],
                                "bbox": [40, 40, 120, 52]}])
    table = {"rows": [{"text": "1 | GWB", "box": [0, 0, 10, 10], "cells": ["1", "GWB"]}], "box": [0, 0, 10, 10],
             "header": ["1", "GWB"]}
    read.tables, read.table_note = [table], ""
    payload = extract.extract_page_context(read, _sheet())
    assert any(entity["kind"] == "table" and entity["metadata"]["cells"] == [["1", "GWB"]] for entity in payload["entities"])
    assert payload["metadata"]["tables"] == {"count": 1, "note": "", "budget_s": extract.settings.table_time_budget_s}


def test_a_blank_page_is_saved_as_a_page_with_no_text_not_dropped():
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        payload = extract.extract_page_context(page, _sheet())
    assert payload["status"] == "ready" and payload["text_source"] is None
    assert payload["texts"] == []
    assert payload["metadata"]["text_lines"] == 0
    assert "No text on this page" in payload["error"]


def test_every_page_of_the_pdf_gets_a_context_row_even_when_one_fails(tmp_path, monkeypatch):
    saved: list[tuple[str, str]] = []
    monkeypatch.setattr(pp, "_start_context_capture", lambda *a: True)
    monkeypatch.setattr(pp, "_save_rendered_context", lambda db, read, sheet, words: saved.append(("ready", read.index)) or True)
    monkeypatch.setattr(pp, "_save_failed_page_context",
                        lambda db, f, index, page_id, error: saved.append(("failed", index)) or True)

    def add(db, f, page, read, i, *args):
        if i == 1:
            raise RuntimeError("damaged page")
        saved.append(("ready", i))  # what _add_page does through _save_rendered_context for a readable page
        return True

    monkeypatch.setattr(pp, "_add_page", add)
    monkeypatch.setattr(pp, "PageRenderer", lambda *a, **k: _NoRender())
    monkeypatch.setattr(pp.settings, "storage_dir", str(tmp_path))
    path = tmp_path / "three.pdf"
    with fitz.open() as doc:
        for _ in range(3):
            doc.new_page()
        doc.save(path)
    from app.models import PlanFile

    class _Query:
        def __init__(self, plan):
            self.plan = plan

        def __getattr__(self, name):
            return lambda *a, **k: self

        def one_or_none(self):
            return self.plan

        def first(self):
            return None

        def all(self):
            return []

        def __iter__(self):
            return iter([])

    class _Session:
        def __init__(self, plan):
            self.plan = plan

        def get(self, model, key):
            return self.plan

        def query(self, *a):
            return _Query(self.plan)

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    plan = PlanFile(id="f", project_id="p", filename="three.pdf", path=str(path), size_bytes=1)
    monkeypatch.setattr(pp, "SessionLocal", lambda: _Session(plan))
    pp.process_file("f")
    assert sorted(saved) == [("failed", 1), ("ready", 0), ("ready", 2)]
    assert plan.status == "ready" and "1 page(s) could not be read" in plan.error


class _NoRender:
    def take(self, index):
        return None

    def close(self):
        pass
