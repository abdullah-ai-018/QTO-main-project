"""Sheet text: garbled-font repair, scale, sheet number and title, scanned-page check.
(Moved from integration/pdf_text.py; needs no database or API.)"""
import fitz
import pytest

from app.services.documents.pdf_processing import detect_scale, fix_text, guess_sheet_info, is_scanned
from evals.fixtures import demo_page


def garble(s: str) -> str:
    return "".join(chr(ord(c) - 29) for c in s)


@pytest.mark.parametrize("clean", ["Hello world", "A-101", "A-101.00", '1/8" = 1\'-0"', "(2)", "12,345",
                                   "10'-6\"", "Line one\nline two"])
def test_normal_text_left_alone(clean):
    assert fix_text(clean) == clean and fix_text(clean, inline=True) == clean


@pytest.mark.parametrize("word", ["PROGRESS", "PROGRESS INSPECTION", "FIRST FLOOR PLAN", "A1"])
def test_garbled_text_repaired(word):
    assert fix_text(garble(word), inline=True) == word


def test_scale_read_after_repair():
    scale = garble('SCALE: 1/8" = 1\'-0"')
    assert "\n" in scale  # a garbled foot mark is a newline character
    assert detect_scale(fix_text(scale, inline=True)) == ('1/8" = 1\'-0"', 0.125)


@pytest.mark.parametrize("text,want", [
    ('SCALE: 1/4" = 1\'-0"', 0.25),
    ('3/16" = 1\'-0"', 3 / 16),
    ('1 1/2" = 1\'-0"', 1.5),
    ('Floor 1\n1/8" = 1\'-0"', 0.125),
    ('SCALE: 1" = 20\'', 1 / 20),
])
def test_detect_scale_inches_per_foot(text, want):
    assert detect_scale(text)[1] == pytest.approx(want)


def test_most_common_scale_wins_and_none_without_one():
    assert detect_scale('1/8" = 1\'-0" ... 1/8" = 1\'-0" ... DETAIL 1/2" = 1\'-0"')[1] == 0.125
    assert detect_scale("no scale here") is None


def test_demo_sheet_number_title_and_not_scanned():
    page = demo_page()
    number, title = guess_sheet_info(page)
    assert number == "A-101" and "FLOOR PLAN" in title
    assert not is_scanned(page)


def test_image_only_page_is_scanned():
    doc = fitz.open()
    page = doc.new_page(width=300, height=200)
    pix = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 50, 50), False)
    pix.clear_with(128)
    page.insert_image(page.rect, pixmap=pix)
    assert is_scanned(page)


def test_a_sheet_number_printed_in_pieces_is_joined_in_reading_order():
    """Real title block: "A" above "1.0" in the same large type, with smaller title text around it."""
    from app.services.documents.pdf_processing import joined_sheet_number

    spans = [(37.7, "A", 2490.0, 1570.0), (37.7, "1.0", 2490.0, 1605.0), (19.1, "PLAN KEY NOTES", 2200.0, 1500.0)]
    assert joined_sheet_number(spans) == "A1.0"
    assert joined_sheet_number([(37.7, "1.0", 2490.0, 1605.0), (37.7, "A", 2490.0, 1570.0)]) == "A1.0"  # order of the PDF does not matter
    assert joined_sheet_number([(30.0, "A-", 100.0, 50.0), (30.0, "2.0", 150.0, 52.0)]) == "A-2.0"        # beside each other
    assert joined_sheet_number([(40.0, "MKA", 10.0, 10.0), (12.0, "ARCHITECT", 10.0, 80.0)]) == ""        # a logo is not a number
    assert joined_sheet_number([]) == ""
