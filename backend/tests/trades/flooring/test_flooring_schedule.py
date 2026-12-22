"""Step 7: the room finish schedule and legend. Drawn in memory with PyMuPDF; the AI is a fake."""

import fitz
import pytest

from app.services.ai.llm import AIError
from app.trades.flooring import ai
from app.trades.flooring.schedule import read_room_tags, read_schedule

SIZE = 9


def _text(page, x, y, text):
    """Text at a point given as the reader sees it, whatever the page rotation."""
    page.insert_text(fitz.Point(x, y) * page.derotation_matrix, text, fontsize=SIZE, rotate=page.rotation)


def _line(page, x0, y0, x1, y1):
    page.draw_line(fitz.Point(x0, y0) * page.derotation_matrix, fitz.Point(x1, y1) * page.derotation_matrix)


def _table(page, x, y, widths, rows, height=18):
    xs = [x]
    for w in widths:
        xs.append(xs[-1] + w)
    for i in range(len(rows) + 1):
        _line(page, x, y + i * height, xs[-1], y + i * height)
    for vx in xs:
        _line(page, vx, y, vx, y + len(rows) * height)
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value:
                _text(page, xs[c] + 4, y + r * height + 12, value)


def _page(rotation=0):
    doc = fitz.open()
    page = doc.new_page(width=900 if not rotation % 180 else 700, height=700 if not rotation % 180 else 900)
    page.set_rotation(rotation)
    return doc, page


WIDTHS = [50, 130, 60, 60, 50, 50, 50, 50, 110]


def _wall_per_side(page, x=40, y=80):
    """Two header rows: WALLS merged over N E S W."""
    _text(page, x + 4, y - 6, "ROOM FINISH SCHEDULE")
    xs = [x]
    for w in WIDTHS:
        xs.append(xs[-1] + w)
    for col, label in ((0, "NO."), (1, "ROOM NAME"), (2, "FLOOR"), (3, "BASE"), (8, "REMARKS")):
        _text(page, xs[col] + 4, y + 22, label)
    _text(page, xs[5] + 20, y + 12, "WALLS")
    for col, label in zip((4, 5, 6, 7), "NESW"):
        _text(page, xs[col] + 20, y + 30, label)
    _line(page, x, y, xs[-1], y)
    _line(page, xs[4], y + 18, xs[8], y + 18)
    _line(page, x, y + 36, xs[-1], y + 36)
    for i, vx in enumerate(xs):
        _line(page, vx, y + (18 if i in (5, 6, 7) else 0), vx, y + 36)
    _table(page, x, y + 36, WIDTHS, [
        ["101", "LOBBY", "CPT-1", "RB-1", "PT-1", "PT-1", "PT-1", "PT-1", ""],
        ["102", "TOILET", "PT-2", "-", "WT-1", "WT-1", "PT-1", "PT-1", "WET WALL"],
        ["103", "STORAGE", '"', "RB-1", "PT-1", "PT-1", "PT-1", "PT-1", ""],
        ["104", "VOID", "", "", "", "", "", "", ""],
    ])


def _no_ai(*args):
    raise AssertionError("the free reader had rows; no paid call is allowed")


@pytest.mark.parametrize("rotation", [0, 90, 270])
def test_merged_wall_headers_ditto_and_blank_cells(rotation):
    doc, page = _page(rotation)
    _wall_per_side(page)
    result = read_schedule(page, ask_ai=_no_ai)
    rows = {r.room_number: r for r in result.rows}
    assert list(rows) == ["101", "102", "103", "104"]
    assert (rows["101"].room_name, rows["101"].floor, rows["101"].base, rows["101"].wall) == ("LOBBY", "CPT-1", "RB-1", "PT-1")
    assert rows["102"].base == "" and rows["102"].wall == "WT-1 / PT-1"
    assert "WET WALL" in rows["102"].notes and "N: WT-1" in rows["102"].notes
    assert rows["103"].floor == "PT-2" and rows["103"].confidence < rows["101"].confidence
    assert rows["104"].floor == rows["104"].base == rows["104"].wall == ""
    assert all(r.source == "pdf_text" for r in result.rows) and result.usage is None


def test_two_blocks_side_by_side_and_below():
    doc, page = _page()
    head = ["ROOM NO", "NAME", "FLOOR", "BASE", "WALL"]
    _table(page, 40, 60, [55, 80, 50, 50, 50], [head, ["101", "OFFICE", "CPT-1", "RB-1", "PT-1"]])
    _table(page, 420, 60, [55, 80, 50, 50, 50], [head, ["201", "BREAK", "VCT-1", "RB-2", "PT-2"]])
    _table(page, 40, 300, [55, 80, 50, 50, 50], [head, ["301", "HALL", "LVT-1", "RB-1", "PT-1"]])
    rows = read_schedule(page).rows
    assert sorted((r.room_number, r.floor) for r in rows) == [("101", "CPT-1"), ("201", "VCT-1"), ("301", "LVT-1")]


def test_schedule_without_ruled_lines_and_wrapped_name():
    doc, page = _page()
    for x, label in zip((40, 100, 240, 320, 400), ("NO.", "ROOM NAME", "FLOOR", "BASE", "WALL")):
        _text(page, x, 60, label)
    for y, values in ((80, ("101", "MEN'S", "CT-1", "CTB-1", "CT-2")), (92, ("", "RESTROOM", "", "", "")),
                      (108, ("102", "JANITOR", "SC-1", "", "PT-1"))):
        for x, value in zip((40, 100, 240, 320, 400), values):
            if value:
                _text(page, x, y, value)
    rows = read_schedule(page).rows
    assert [(r.room_number, r.room_name, r.floor, r.base) for r in rows] == [
        ("101", "MEN'S RESTROOM", "CT-1", "CTB-1"), ("102", "JANITOR", "SC-1", "")]
    assert rows[0].confidence < 1.0


def test_legend_table_codes_are_normalised_and_other_schedules_ignored():
    doc, page = _page()
    _text(page, 44, 54, "MASTER FINISH SCHEDULE")
    _table(page, 40, 60, [60, 150, 90, 120], [
        ["CODE", "MATERIAL DESCRIPTION", "MFR", "REMARKS"],
        ["CS-01 S", "CONCRETE FLOOR", "", "SMOOTH FINISH"],
        ["FTB-01", "RUBBER WALL BASE", "ROPPE", "WHITE"],
    ])
    _text(page, 44, 394, "TOILET ACCESSORY SCHEDULE")
    _table(page, 40, 400, [60, 150, 90], [["TAG", "TYPE", "MFR"], ["AC-1", "SOAP DISPENSER", "BOBRICK"]])
    result = read_schedule(page)
    assert result.legend == {"CS-01S": "CONCRETE FLOOR, SMOOTH FINISH", "FTB-01": "RUBBER WALL BASE, ROPPE"}


def test_legend_as_a_plain_list():
    doc, page = _page()
    _text(page, 40, 60, "FINISH LEGEND")
    _text(page, 40, 80, "CPT-1")
    _text(page, 110, 80, "CARPET TILE, INTERFACE")
    _text(page, 40, 96, "RB-1")
    _text(page, 110, 96, "4 INCH RUBBER BASE")
    assert read_schedule(page).legend == {"CPT-1": "CARPET TILE, INTERFACE", "RB-1": "4 INCH RUBBER BASE"}


def _picture_schedule():
    """A schedule pasted in as a picture: the only text on the page is the sheet title."""
    doc, page = _page()
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 100, 60), False)
    pix.clear_with(200)
    page.insert_image(fitz.Rect(40, 300, 440, 540), pixmap=pix)
    _text(page, 600, 660, "ROOM FINISH SCHEDULE")
    for i in range(40):
        _text(page, 40 + (i % 8) * 60, 40 + (i // 8) * 14, "note")
    return doc, page


def test_ai_is_used_once_on_the_cropped_picture_and_marked():
    doc, page = _picture_schedule()
    calls = []

    def fake(system, prompt, schema, images):
        calls.append(images)
        return ({"rows": [{"room_number": "101", "room_name": "OFFICE", "floor": "CPT-9", "base": "", "wall": "-",
                           "notes": ""},
                          {"room_number": "", "room_name": "", "floor": "CPT-1", "base": "", "wall": "", "notes": ""},
                          "junk"],
                 "legend": [{"code": "CPT-9", "description": "Carpet"}]},
                {"calls": 1, "input_tokens": 10, "output_tokens": 5, "model": "m"})

    result = read_schedule(page, ask_ai=fake)
    assert len(calls) == 1 and len(calls[0]) == 1
    png = fitz.Pixmap(calls[0][0])
    assert png.width / png.height == pytest.approx(400 / 240, abs=0.02)  # the picture, not the sheet
    assert [(r.room_number, r.floor, r.wall, r.source) for r in result.rows] == [("101", "CPT-9", "", "ai")]
    assert result.rows[0].confidence < 0.6  # a code the page's own text does not carry
    assert result.legend == {"CPT-9": "Carpet"} and result.usage["input_tokens"] == 10


def test_a_failed_call_keeps_its_usage_and_invents_nothing():
    doc, page = _picture_schedule()

    def fake(*args):
        error = AIError("no answer")
        error.usage = {"calls": 1, "input_tokens": 7}
        raise error

    result = read_schedule(page, ask_ai=fake)
    assert result.rows == [] and result.usage == {"calls": 1, "input_tokens": 7} and result.warnings


def test_no_call_for_a_page_with_no_schedule_or_only_a_legend():
    doc, page = _page()
    for i in range(40):
        _text(page, 40 + (i % 8) * 60, 40 + (i // 8) * 14, "note")
    assert read_schedule(page, ask_ai=_no_ai).rows == []
    _text(page, 44, 254, "FINISH SCHEDULE")
    _table(page, 40, 260, [60, 150], [["TAG", "TYPE"], ["TL-1", "FLOOR TILE"]])
    result = read_schedule(page, ask_ai=_no_ai)
    assert result.rows == [] and result.legend == {"TL-1": "FLOOR TILE"}


def test_ask_ai_uses_the_small_model_and_usage_is_booked(monkeypatch):
    monkeypatch.setattr(ai.settings, "gemini_api_key", "test-key")
    monkeypatch.setattr(ai.settings, "gemini_page_model", "gemini-3.6-flash")
    seen = {}

    def fake(system, prompt, schema, images, **kwargs):
        seen.update(kwargs)
        return {"rows": []}, {"model": "gemini-3.6-flash", "calls": 1, "input_tokens": 1000, "output_tokens": 100}

    monkeypatch.setattr(ai, "ask_gemini", fake)
    _, usage = ai.ask_ai("s", "p", {}, [b"png"])
    assert seen["model"] == "gemini-3.6-flash" and seen["need"] == "rows" and usage["provider"] == "gemini"

    class Db:
        added, commits = [], 0

        def add(self, row):
            self.added.append(row)

        def commit(self):
            self.commits += 1

    db = Db()
    ai.record_usage(db, "project", usage)
    ai.record_usage(db, "project", None)
    run = db.added[0]
    assert len(db.added) == 1 and db.commits == 1
    assert (run.trade, run.kind, run.input_tokens) == ("flooring", ai.RUN_KIND, 1000)
    assert run.cost_usd > 0 and len(ai.RUN_KIND) <= 20


def _tag(page, x, y, name, number, rows):
    """A boxed tag as on a finish plan: name, number, then ruled rows of one or two cells."""
    _text(page, x + 10, y - 16, name)
    _text(page, x + 36, y - 4, number)
    for i, cells in enumerate(rows):
        top = y + i * 13
        _line(page, x, top, x + 80, top)
        for c, value in enumerate(cells):
            _text(page, x + 6 + c * 40, top + 10, value)
    for vx in [x, x + 80] + ([x + 40] if len(rows[0]) == 2 else []):
        _line(page, vx, y, vx, y + len(rows) * 13)
    _line(page, x, y + len(rows) * 13, x + 80, y + len(rows) * 13)


def _key(page, x=600, y=500):
    _text(page, x + 40, y, "###")
    _text(page, x - 60, y + 14, "CEILING FINISH")
    _text(page, x + 30, y + 14, "X-#")
    _text(page, x + 60, y + 14, "X-#")
    _text(page, x + 110, y + 14, "WALL FINISH")
    _text(page, x + 28, y + 28, "XX-#")
    _text(page, x + 58, y + 28, "XXX-##")
    _text(page, x - 30, y + 54, "BASE FINISH")
    _text(page, x + 90, y + 54, "FLOOR FINISH")


@pytest.mark.parametrize("rotation", [0, 90])
def test_room_tags_follow_the_key_on_the_drawing(rotation):
    doc, page = _page(rotation)
    _key(page)
    _tag(page, 60, 100, "STORAGE", "4", [["GWB", "PNT-1"], ["WB-1", "FL-1"]])
    _tag(page, 240, 100, "CLOSET", "-", [["-", "PNT-1"], ["-", "FL-1"]])
    result = read_room_tags(page)
    rows = {r.room_name: r for r in result.rows}
    assert set(rows) == {"STORAGE", "CLOSET"}
    s = rows["STORAGE"]
    assert (s.room_number, s.floor, s.base, s.wall, s.notes) == ("4", "FL-1", "WB-1", "PNT-1", "ceiling: GWB")
    assert rows["CLOSET"].room_number == "" and rows["CLOSET"].base == "-" and s.confidence == 0.9  # "-": no base
    assert not result.warnings


def test_room_tags_without_a_key_are_low_confidence_and_say_so():
    doc, page = _page()
    _tag(page, 60, 100, "OFFICE", "101", [["CS-01S"], ["FTB-01"], ["PT-01"]])
    _tag(page, 240, 100, "BREAK", "102", [["CS-01S"], ["FTB-01"], ["PT-02"]])
    result = read_room_tags(page, legend={"CS-01S": "CONCRETE FLOOR"})
    row = result.rows[0]
    assert (row.floor, row.base, row.wall, row.confidence) == ("CS-01S", "FTB-01", "PT-01", 0.4)
    assert result.warnings and result.legend["CS-01S"] == "CONCRETE FLOOR"


def test_a_legend_that_contradicts_the_key_is_flagged():
    doc, page = _page()
    _key(page)
    _tag(page, 60, 100, "HALL", "5", [["GWB", "PNT-1"], ["FL-1", "WB-1"]])
    result = read_room_tags(page, legend={"WB-1": "WALL BASE, ROPPE", "FL-1": "CONCRETE FLOOR COATING"})
    assert result.rows[0].confidence < 0.9 and any("legend" in w for w in result.warnings)


def test_a_sectioned_finish_table_needs_no_title_above_it():
    doc, page = _page()
    _table(page, 40, 60, [50, 130, 180], [
        ["TAG", "PRODUCT TYPE", "APPLICATION"],
        ["FLOOR FINISH", "", ""],
        ["FF-1", "CARPET TILE", "OFFICES"],
        ["FF-2", "OMITTED FROM SCOPE", ""],
        ["BASE", "", ""],
        ["B-1", "WALL BASE", "THROUGHOUT"],
    ])
    _table(page, 40, 400, [50, 130], [["TAG", "TYPE"], ["AC-1", "SOAP DISPENSER"]])  # no section: not a finish table
    assert read_schedule(page).legend == {"FF-1": "CARPET TILE", "B-1": "WALL BASE"}


def _stack(page, x, y, name, number, codes, floor, floor_at):
    """A tag whose wall and base codes are boxed under the number and whose floor code is a symbol of its own."""
    _text(page, x, y, name)
    _text(page, x + 8, y + 12, number)
    for i, code in enumerate(codes):
        _text(page, x + 6, y + 27 + i * 12, code)
    _text(page, x + floor_at[0], y + floor_at[1], floor)


@pytest.mark.parametrize("rotation", [0, 90])
def test_room_tags_with_the_floor_code_in_its_own_symbol(rotation):
    doc, page = _page(rotation)
    _text(page, 600, 500, "XX-#")
    _text(page, 650, 500, "FLOOR FINISH TAG")
    _text(page, 600, 540, "WF-1")
    _text(page, 600, 551, "B-1")
    _text(page, 650, 540, "WALL AND BASE FINISH")
    _text(page, 650, 551, "TAG")
    _stack(page, 60, 100, "OFFICE", "101", ["WF-1", "B-1"], "FF-3", (8, 64))
    _stack(page, 240, 100, "RESTROOM", "102", ["WF-9", "WF-1", "B-2"], "FF-4", (8, 76))
    _stack(page, 420, 100, "CLOSET", "103", ["WF-1", "B-1"], "FF-5", (48, 34))  # the floor symbol beside
    _text(page, 68, 300, "CORRIDOR")   # a narrow room: the codes beside the number, the floor beside those
    _text(page, 82, 311, "104")
    _text(page, 118, 303, "WF-1")
    _text(page, 120, 314, "B-1")
    _text(page, 150, 309, "FF-6")
    _text(page, 100, 112, "5")  # a keynote circle next to a name is no room
    rows = {r.room_number: r for r in read_room_tags(page).rows}
    assert sorted(rows) == ["101", "102", "103", "104"]
    assert (rows["104"].room_name, rows["104"].floor, rows["104"].base, rows["104"].wall) == ("CORRIDOR", "FF-6", "B-1", "WF-1")
    assert [(r.room_name, r.floor, r.base, r.wall) for r in (rows["101"], rows["102"], rows["103"])] == [
        ("OFFICE", "FF-3", "B-1", "WF-1"), ("RESTROOM", "FF-4", "B-2", "WF-9 / WF-1"), ("CLOSET", "FF-5", "B-1", "WF-1")]
