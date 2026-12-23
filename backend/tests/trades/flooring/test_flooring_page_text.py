"""OCR words put on a plan page as invisible text. The OCR itself is faked: no engine runs here."""

import fitz
import pytest

from app.services.documents.ocr import OcrFailed
from app.services.documents.search import page_lines
from app.trades.flooring import page_text

DPI = 144  # two sheet pixels to a PDF point


def _page(rotation=0, cropped=False):
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    if cropped:
        page.set_cropbox(fitz.Rect(40, 30, 540, 380))
    page.draw_line(fitz.Point(50, 50), fitz.Point(300, 50))
    page.set_rotation(rotation)
    return doc, page


def _pdf_text(page, x, y, text, size=10):
    """Text of the PDF itself, starting at (x, y) as the page is displayed."""
    at = fitz.Point(x, y) * page.derotation_matrix
    page.insert_text(at, text, fontsize=size, rotate=page.rotation)


def _fake(monkeypatch, words):
    monkeypatch.setattr(page_text, "sheet_ocr", lambda *a, **k: words)


@pytest.fixture(autouse=True)
def _usual_glyph_boxes():
    """These check where words land with MuPDF as the app runs it. Another test in the suite can leave its global
    "small glyph heights" switch on, which also moves the drawing's own text on an upside down page."""
    before = fitz.TOOLS.set_small_glyph_heights()
    fitz.TOOLS.set_small_glyph_heights(False)
    yield
    fitz.TOOLS.set_small_glyph_heights(before)


def _word(text, x0, y0, x1, y1, score=0.95):
    return {"text": text, "score": score, "box": [x0, y0, x1, y1]}


def _lines(page):
    return {line["text"]: line["box"] for line in page_lines(page, DPI)}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("cropped", [False, True])
def test_words_come_back_where_ocr_read_them(monkeypatch, rotation, cropped):
    doc, page = _page(rotation, cropped)
    _fake(monkeypatch, [_word("STORAGE ROOM", 200, 300, 380, 324), _word("104", 260, 340, 300, 364)])
    drawings = page.get_cdrawings()
    before = page.get_pixmap().samples

    added, note = page_text.add_ocr_text(page, "sheet.png", DPI)

    assert added == 3 and "OCR read 3 words" in note
    lines = _lines(page)
    # 4: a library used elsewhere in the suite can change how tall a glyph box is reported
    assert lines["STORAGE ROOM"] == pytest.approx([200, 300, 380, 324], abs=4)
    assert lines["104"] == pytest.approx([260, 340, 300, 364], abs=4)
    shown = []
    for w in page.get_text("words"):
        box = fitz.Rect(w[:4]) * page.rotation_matrix
        box.normalize()
        shown.append((w[4], box))
    number = next(box for text, box in shown if text == "104")
    assert list(number) == pytest.approx([130, 170, 150, 182], abs=4)
    assert page.get_cdrawings() == drawings  # no geometry added or changed
    assert page.get_pixmap().samples == before  # invisible


def test_text_running_up_the_sheet(monkeypatch):
    doc, page = _page()
    _fake(monkeypatch, [_word("CORRIDOR", 100, 200, 124, 360)])
    assert page_text.add_ocr_text(page, "sheet.png", DPI)[0] == 1
    assert _lines(page)["CORRIDOR"] == pytest.approx([100, 200, 124, 360], abs=2)


@pytest.mark.parametrize("rotation", [0, 90])
def test_the_pdfs_own_text_wins(monkeypatch, rotation):
    doc, page = _page(rotation)
    _pdf_text(page, 100, 100, "OFFICE")
    box = _lines(page)["OFFICE"]
    _fake(monkeypatch, [_word("0FFICE", *box)])  # OCR's misreading of the same words
    assert page_text.add_ocr_text(page, "sheet.png", DPI) == (0, "")
    assert list(_lines(page)) == ["OFFICE"]


def test_only_the_missing_part_of_a_line_is_added_once(monkeypatch):
    doc, page = _page()
    _pdf_text(page, 100, 100, "OFFICE")
    x0, y0, x1, y1 = _lines(page)["OFFICE"]
    end = x0 + (x1 - x0) * len("OFFICE 204") / len("OFFICE")
    words = [_word("OFFICE 204", x0, y0, end, y1), _word("204", end - (x1 - x0) / 2, y0, end, y1, 0.8)]
    _fake(monkeypatch, words)
    assert page_text.add_ocr_text(page, "sheet.png", DPI)[0] == 1
    assert sorted(w[4] for w in page.get_text("words")) == ["204", "OFFICE"]
    assert page_text.add_ocr_text(page, "sheet.png", DPI) == (0, "")


def test_doubtful_readings_are_dropped(monkeypatch):
    doc, page = _page()
    _fake(monkeypatch, [_word("LOBBY", 10, 10, 90, 34, 0.6), _word("I", 100, 100, 108, 124, 0.8),
                        _word("--", 200, 200, 230, 224), _word("B", 300, 300, 316, 324, 0.97)])
    assert page_text.add_ocr_text(page, "sheet.png", DPI)[0] == 1
    assert list(_lines(page)) == ["B"]


@pytest.mark.parametrize("error", [OcrFailed("PaddleOCR ran out of time"), RuntimeError("boom")])
def test_a_failed_read_is_only_a_note(monkeypatch, error):
    doc, page = _page()

    def fail(*a, **k):
        raise error

    monkeypatch.setattr(page_text, "sheet_ocr", fail)
    added, note = page_text.add_ocr_text(page, "sheet.png", DPI)
    assert added == 0 and "not read by OCR" in note


def test_no_ocr_available_is_a_note(monkeypatch):
    doc, page = _page()
    _fake(monkeypatch, None)
    added, note = page_text.add_ocr_text(page, "sheet.png", DPI)
    assert added == 0 and "not read by OCR" in note
