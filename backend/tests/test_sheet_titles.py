"""Title block reading across a set, and the scale printed under a view title with a large bubble number."""
import fitz

from app.services.ai.local_page_kind import demote_non_wall_sheet
from app.services.documents.pdf_processing import guess_sheet_info, sheet_context
from app.services.documents.scale_verification import printed_plan_scale

ADDRESS = "100 SAMPLE STREET"


def make_set(titles, label=None, index=False):
    document = fitz.open()
    for i, lines in enumerate(titles):
        page = document.new_page(width=1000, height=700)
        page.insert_text((800, 520), ADDRESS, fontsize=14)
        if label:
            page.insert_text((800, 560), label, fontsize=7)
        for k, line in enumerate(lines):
            page.insert_text((800, 575 + 13 * k), line, fontsize=11)
        page.insert_text((900, 670), f"A-10{i}", fontsize=28)
    if index:
        page = document[0]
        page.insert_text((50, 50), "LIST OF DRAWINGS", fontsize=14)
        for i in range(5):
            page.insert_text((50, 80 + 14 * i), f"A-10{i}=INDEXED NAME {i}", fontsize=9)
    return document


def read(document):
    context = sheet_context(document)
    return [guess_sheet_info(page, context) for page in document]


def test_text_repeated_on_every_title_block_is_not_a_title_and_lines_are_joined():
    got = read(make_set([["PROPOSED CELLAR", "FLOOR PLAN"], ["WALL TYPE PARTITIONS"], ["STAIR SECTIONS"], ["COVER"]]))
    assert [title for _, title in got] == ["PROPOSED CELLAR FLOOR PLAN", "WALL TYPE PARTITIONS", "STAIR SECTIONS", "COVER"]
    assert got[0][0] == "A-100"


def test_the_text_under_the_title_label_wins_over_a_larger_drawing_label():
    document = make_set([["REFLECTED CEILING PLAN,", "SCHEDULES AND NOTES"]], label="Drawing Title:")
    document[0].insert_text((650, 450), "PLAN KEY NOTES", fontsize=19)
    assert guess_sheet_info(document[0])[1] == "REFLECTED CEILING PLAN, SCHEDULES AND NOTES"


def test_the_drawing_list_names_a_sheet_without_a_title_label():
    got = read(make_set([["CEILING HEIGHT"]] + [["SECTION"]] * 4, index=True))
    assert got[2] == ("A-102", "INDEXED NAME 2")


def test_a_small_tag_never_beats_a_split_sheet_number():
    document = fitz.open()
    page = document.new_page(width=1000, height=700)
    page.insert_text((700, 500), "FTB-01", fontsize=10)
    page.insert_text((930, 640), "A", fontsize=36)
    page.insert_text((920, 676), "8.1", fontsize=36)
    assert guess_sheet_info(page)[0] == "A8.1"


def test_a_section_scale_under_a_tall_view_title_does_not_compete_with_the_plan_scale():
    document = fitz.open()
    page = document.new_page(width=1000, height=700)
    for x, name, scale in ((60, "PROPOSED CELLAR FLOOR PLAN", "1/8"), (500, "WALL SECTION THRU VENT", "3/8")):
        page.insert_text((x, 300), "1", fontsize=30)  # the bubble number makes the title line's box tall
        page.insert_text((x + 20, 300), name, fontsize=12)
        page.insert_text((x + 30, 308), f'SCALE: {scale}" = 1\'-0"', fontsize=10)
    assert printed_plan_scale(page, 72)["label"] == '1/8" = 1\'-0"'


def test_a_trade_name_over_the_title_is_left_out():
    got = read(make_set([["MECHANICAL", "AIR DISTRIBUTION PLAN"], ["ELECTRICAL"], ["COVER SHEET"], ["NOTES"]]))
    assert got[0][1] == "AIR DISTRIBUTION PLAN" and got[1][1] == "ELECTRICAL"


def test_an_enlarged_floor_view_still_gives_a_plan_scale():
    document = fitz.open()
    page = document.new_page(width=1000, height=700)
    page.insert_text((60, 300), "ENLARGED FIRST FLOOR - UNIT 4", fontsize=12)
    page.insert_text((70, 316), 'SCALE: 1/4" = 1\'-0"', fontsize=10)
    assert printed_plan_scale(page, 72)["label"] == '1/4" = 1\'-0"'


def test_a_correctly_titled_section_sheet_is_not_a_floor_plan():
    outcome = {"kind": "floor_plan", "has_wall_types": False, "model": "vision"}
    assert demote_non_wall_sheet(outcome, "ENLARGED STAIR SECTIONS")["kind"] == "detail"
