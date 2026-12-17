"""The floor's height list and the wall type text the assistant is given: dimensions that cannot be one floor's height
are left out, the floor is found when the title block name is useless, and a wall type drawn as a detail brings the
callouts of its own drawing."""

import itertools

import pytest
from sqlalchemy import event

from app.services.ai import assistant_retrieval as retrieval
from app.services.ai import qto_assistant

from tests.test_section_heights import World, line


PLACES = itertools.count()


def storey(value, start, end, kind="floor_height", room=""):
    y = 10 + 70 * next(PLACES)  # entities of one page need their own places
    return {"kind": kind, "value": value, "box": [10, y, 20, y + 50],
            "metadata": {"from_level": start, "to_level": end, "room": room}}


@pytest.fixture
def world():
    w = World()
    yield w
    w.db.close()
    w.context.close()


def listed(world, sheet):
    found = retrieval.floor_height_list(world.db, world.context, "project", sheet)
    return found, [(h["group"], h["value"], h["from"]) for h in found["heights"]]


def test_height_options_use_a_fixed_number_of_queries_for_many_pages(world):
    for i in range(20):
        world.page(f"S-{i}", "BUILDING SECTION", [line("SECTION")], entities=[
            storey("10'-0\"", "FIRST FLOOR", "SECOND FLOOR")])
    queries = []
    engine = world.context.get_bind()
    def capture(*args):
        queries.append(args[2])
    event.listen(engine, "before_cursor_execute", capture)
    try:
        options, dropped = retrieval.document_options(world.context, ["file"])
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(options) == 20 and dropped == 0
    assert len(queries) == 3


def sections(world):
    """Two section sheets agreeing on 9'-7", and a third full of dimensions that are no floor height."""
    for number in ("A-300", "A-301"):
        world.page(number, "BUILDING SECTIONS", [line("x")], entities=[
            storey("9'-7\"", "FIRST FLOOR", "SECOND FLOOR"), storey("9'-7\"", "SECOND FLOOR", "THIRD FLOOR"),
            storey("9'-7\"", "THIRD FLOOR", "FOURTH FLOOR")])
    world.page("A-402", "STAIRS", [line("x")], entities=[
        storey("18'-0\"", "THIRD FLOOR", "FOURTH FLOOR"),                       # spans two storeys
        storey("10'-0\"", "BULKHEAD", "FIRST FLOOR"),                           # runs downwards from a bulkhead
        storey("9'-0\"", "FOURTH FLOOR", "PARAPET"),
        storey("12'-0\"", "FIRST FLOOR", "THIRD FLOOR"),                        # skips a floor
        storey("40'-0\"", "SECOND FLOOR", "THIRD FLOOR", "clear_height", "PROPOSED BUILDING"),
        storey("30'-0\"", "SECOND FLOOR", "THIRD FLOOR", "clear_height"),       # taller than its storey
        {"kind": "ceiling_height", "value": "9'-0\"", "box": [0, 0, 1, 1],
         "metadata": {"line": "SOLAR PANELS ABOVE APPROX 9'-0\" AFF"}},          # a mounting height
        {"kind": "ceiling_height", "value": "8'-6\"", "box": [0, 500, 1, 501],
         "metadata": {"line": "GWB CEILING @ 8'-6\" A.F.F."}}])


def test_only_dimensions_that_can_be_a_floor_height_are_listed_even_when_the_floor_is_unknown(world):
    sections(world)
    plan = world.page("A-104", "616 SOME STREET", [line("x")])
    found, heights = listed(world, plan)
    assert found["floor"] == [] and "could not be read" in found["note"] and "left out" in found["note"]
    assert sorted(heights, key=lambda h: (h[0] != "floor_to_floor", h[2])) == [("floor_to_floor", "9'-7\"", "FIRST FLOOR"), ("floor_to_floor", "9'-7\"", "SECOND FLOOR"),
                       ("floor_to_floor", "9'-7\"", "THIRD FLOOR"), ("ceiling_note", "8'-6\"", "")]


def test_a_title_block_that_says_only_plans_takes_the_floor_from_the_plan_title_drawn_on_the_sheet(world):
    sections(world)
    plan = world.page("A-102", "PLANS", [line("=PROPOSED SECOND THRU FOURTH FLOOR PLANS", 700, 1000),
                                         line("SCALE: 1/8\" = 1'-0\"", 720, 1035),
                                         line("SEE FIRST FLOOR PLAN FOR NOTES", 100, 200)])
    found, heights = listed(world, plan)
    assert found["floor"] == [2, 3, 4] and found["floor_from"] == "drawing_titles"
    assert sorted(h for h in heights if h[0] == "floor_to_floor") == [("floor_to_floor", "9'-7\"", "SECOND FLOOR"),
                                                                      ("floor_to_floor", "9'-7\"", "THIRD FLOOR")]


def test_the_value_more_sheets_agree_on_is_offered_first(world):
    sections(world)
    world.page("A-200", "ELEVATIONS", [line("x")], entities=[storey("14'-0\"", "CELLAR", "FIRST FLOOR")])
    found, heights = listed(world, world.page("A-100", "", [line("x")]))
    assert heights[0][1] == "9'-7\""


def test_floor_ranges_are_expanded():
    assert retrieval._floor_key("SECOND THRU FOURTH FLOOR PLANS") == {2, 3, 4}
    assert retrieval._floor_key("1ST-3RD FLOOR") == {1, 2, 3}


# ---------- the wall type's own drawing ----------

def title(text, x, y):
    """A drawing title is printed larger than the callouts of the drawing."""
    return {"text": text, "box": [x, y, x + 400, y + 60], "source": "pdf"}


def detail_page(world):
    return world.page("A-500", "PARTITION DETAILS", [
        title("2B=EXTERIOR WALL", 1000, 100), line("SCALE: 1\" = 1'-0\"", 1040, 165),
        line("(2) LAYERS OF 5/8\" TYPE 'X' GYPSUM BOARD", 1100, 600), line("3 5/8\" METAL STUDS @ 16\" O.C.", 1100, 640),
        title("3A=NON RATED PARTITION", 300, 1000), line("SCALE: 1\" = 1'-0\"", 340, 1065),
        title("3B=2-HR RATED INTERIOR WALL", 1000, 1000), line("SCALE: 1\" = 1'-0\"", 1040, 1065),
        line("6\" CONCRETE BLOCK", 100, 600), title("3C=SOUND PARTITION", 1700, 1000), line("SCALE: 1\" = 1'-0\"", 1740, 1065)])


def entry(sheet, box, **extra):
    return {"tag": "3B", "description": "3B=2-HR RATED INTERIOR WALL", "sheet_id": sheet.id, "file_id": "file",
            "category": "rated partition (construction not printed)", "evidence": {"lines": [{"box": box}]}, **extra}


def test_a_wall_type_defined_by_a_drawing_title_brings_that_drawings_callouts(world):
    sheet = detail_page(world)
    sheets = retrieval._Sheets(world.db, "project", retrieval._plans(world.db, "project"))
    block = retrieval._definition_evidence(entry(sheet, [1000, 1000, 1400, 1060]), sheets, world.context)
    assert "(2) LAYERS OF 5/8\" TYPE 'X' GYPSUM BOARD / 3 5/8\" METAL STUDS" in block["text"]
    assert "CONCRETE BLOCK" not in block["text"]                      # the drawing beside it
    assert "not printed" not in block["text"]
    assert "callouts" in block["uncertain"] and block["legend"] == "3B=2-HR RATED INTERIOR WALL"


def test_a_legend_row_gets_no_callouts_and_never_says_the_drawing_prints_no_material(world):
    sheet = detail_page(world)
    sheets = retrieval._Sheets(world.db, "project", retrieval._plans(world.db, "project"))
    block = retrieval._definition_evidence(entry(sheet, [100, 600, 400, 630]), sheets, world.context)
    assert "callouts" not in block["text"] and "check it before saying they are not printed" in block["text"]


def test_the_answer_shows_the_saved_legend_text_and_where_it_was_read():
    evidence = [{"kind": "wall_definition", "tag": "C", "legend": "8\" CMU FURRED OUT", "sheet_number": "A1.0",
                 "page_number": 4},
                {"kind": "wall_definition", "tag": "C", "legend": "another mention", "sheet_number": "A7.0",
                 "page_number": 9},
                {"kind": "wall_definition", "tag": "D", "legend": "not asked", "sheet_number": "A1.0", "page_number": 4}]
    note = qto_assistant._legend_note(["c"], evidence)
    assert note == ("Wall type C, as the app saved it from sheet A1.0, page 4 (read automatically, check it there): "
                    "\"8\" CMU FURRED OUT\"")
    assert qto_assistant._legend_note([], evidence) == ""
