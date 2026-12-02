"""Text search on sheets: lines in sheet pixels, garbled text repaired, cached, case-insensitive."""
from types import SimpleNamespace as NS

import fitz
import pytest

from app.services.documents.search import page_lines, search_sheets
from evals.fixtures import DPI, demo_page


def test_demo_room_names_and_tags_are_found_where_drawn(tmp_path):
    lines = page_lines(demo_page(), DPI)
    office = next(ln for ln in lines if ln["text"] == "OFFICE 101")
    # sample_plan_pdf writes it at x = 250 + 4 ft * 9 pt = 286 pt -> 595.8 px at 150 dpi
    assert office["box"][0] == pytest.approx(286 * DPI / 72, abs=2)
    assert sum(ln["text"] == "A1" for ln in lines) == 2


def make_sheet(tmp_path, text, rotation=0, number="A-101"):
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    page.insert_text((100, 100), text, fontsize=12)
    page.set_rotation(rotation)
    pdf = tmp_path / f"{number}.pdf"
    doc.save(pdf)
    return NS(id=number, number=number, title="PLAN", file_id=number, page_index=0, dpi=DPI,
              image_path=str(tmp_path / f"{number}.png")), str(pdf)


def test_search_is_case_insensitive_across_sheets_and_cached(tmp_path):
    a, pa = make_sheet(tmp_path, "PROVIDE  FIRE  RATED  PARTITION", number="A-101")
    b, pb = make_sheet(tmp_path, "Fire rated partition, see A-601", number="A-102")
    hits = search_sheets([a, b], {"A-101": pa, "A-102": pb}, "fire rated")
    assert [h["number"] for h in hits] == ["A-101", "A-102"]
    assert (tmp_path / "A-101_text.json").exists()
    assert search_sheets([a, b], {"A-101": pa, "A-102": pb}, "nothing like this") == []


def test_rotated_sheet_boxes_are_in_screen_pixels(tmp_path):
    s, p = make_sheet(tmp_path, "CORRIDOR", rotation=90)
    (hit,) = search_sheets([s], {s.file_id: p}, "corridor")
    x0, y0, x1, y1 = hit["box"]
    # A 600 x 400 page turned 90 degrees is 400 wide on screen; the text runs down the screen.
    assert 0 <= x0 < x1 <= 400 * DPI / 72 and y1 - y0 > x1 - x0


def test_saved_page_text_answers_a_search_without_reading_the_pdf(tmp_path, monkeypatch):
    from app.services.documents import search

    sheet, _ = make_sheet(tmp_path, "CORRIDOR")
    saved = {sheet.id: [{"text": "FIRE RATED WALL", "box": [1, 2, 3, 4]}]}
    monkeypatch.setattr(search, "saved_lines", lambda ids: saved)
    monkeypatch.setattr(search, "sheet_lines", lambda *a: pytest.fail("the PDF must not be read"))
    (hit,) = search.search_sheets([sheet], {sheet.file_id: "missing.pdf"}, "fire rated")
    assert hit["number"] == "A-101" and hit["box"] == [1, 2, 3, 4]
