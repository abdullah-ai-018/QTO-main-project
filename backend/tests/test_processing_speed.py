"""The faster page reading and table search must give exactly what the plain ones give."""

import fitz
import pytest

from app.services.context import table_speed
from app.services.documents.pdf_processing import TEXT_FLAGS, PageRead, repair_shifted_fonts, shift_text
from app.services.documents.search import page_lines


def _table_page(rotation: int = 0):
    document = fitz.open()
    page = document.new_page(width=600, height=400)
    xs, ys = (50, 130, 330, 450), (80, 110, 140, 170, 200)
    for x in xs:
        page.draw_line((x, ys[0]), (x, ys[-1]))
    for y in ys:
        page.draw_line((xs[0], y), (xs[-1], y))
    rows = (("TAG", "DESCRIPTION", "RATING"), ("1A", "GWB ON METAL STUDS", "1 HR"), ("2", "CMU \\ BLOCK", ""),
            ("3B", "SHAFT WALL 5/8\"", "2 HR"))
    for row, y in zip(rows, ys):
        for text, x in zip(row, xs):
            page.insert_text((x + 4, y + 19), text, fontsize=9)
    page.insert_text((52, 74), "WALL TYPES", fontsize=11)
    page.set_rotation(rotation)
    return document


def _search(page):
    found = page.find_tables()
    return [(t.bbox, t.extract(), t.header.names, t.header.bbox) for t in found.tables]


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_fast_table_search_gives_the_same_tables(rotation):
    with _table_page(rotation) as document:
        plain = _search(document[0])
    with _table_page(rotation) as document:
        with table_speed.fast_tables():
            fast = _search(document[0])
    assert plain and fast == plain


def test_text_in_a_rectangle_is_the_same_as_pymupdf():
    with _table_page() as document:
        page = document[0]
        textpage = page.get_textpage()
        areas = [(0, 0, 600, 400), (50, 80, 130, 110), (60, 90, 61, 100), (500, 300, 590, 390), (54, 112, 340, 142)]
        plain = [page.get_textbox(area, textpage=textpage) for area in areas]
        with table_speed.fast_tables():
            assert [page.get_textbox(area, textpage=textpage) for area in areas] == plain
            assert [page.get_textbox(area) for area in areas] == plain


def test_faster_steps_are_for_the_supported_release():
    assert table_speed.SUPPORTED, "PyMuPDF changed: check table_speed against its table.py before supporting it"


def test_shift_text_moves_characters_and_leaves_impossible_codes():
    assert shift_text("81'(5", 29) == "UNDER"
    assert shift_text("\x03", 29) == " "
    assert shift_text("A", -100) == "A"  # below zero
    assert shift_text("\U0010FFFF", 5) == "\U0010FFFF"
    assert shift_text("퟿", 1) == "퟿"  # would be a surrogate


def test_one_text_page_reads_the_same_blocks_words_and_lines():
    with _table_page(90) as document:
        page = document[0]
        blocks = page.get_text("dict", flags=TEXT_FLAGS)["blocks"]
        repair_shifted_fonts(blocks)
        words = [list(word[:5]) for word in page.get_text("words")]
        read = PageRead.from_page(page)
        assert read.blocks == blocks and read.words == words
        assert page_lines(read, 150) == page_lines(page, 150)
