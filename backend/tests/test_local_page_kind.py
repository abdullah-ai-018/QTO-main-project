import pytest

from app.services.ai.local_page_kind import classify_page_from_text, demote_non_wall_sheet
from app.services.ai.page_analysis import classification_from_answer


def _lines(*texts):
    return [{"text": text, "box": [20, 20 + 40 * i, 400, 40 + 40 * i]} for i, text in enumerate(texts)]


def test_a_printed_floor_plan_title_makes_a_floor_plan_even_with_a_legend_on_the_sheet():
    result = classify_page_from_text(_lines("SECOND FLOOR CONSTRUCTION PLAN", "1/8\" = 1'-0\"",
                                            "CONSTRUCTION PLAN LEGEND", "NEW PARTITION TYPE TAG", "GENERAL NOTES"))
    assert result["kind"] == "floor_plan" and result["has_wall_types"] is False
    assert result["evidence"]["source"] == "page_text"


def test_drawing_index_rows_and_references_are_not_plan_titles():
    result = classify_page_from_text(_lines("A-101 CELLAR PLAN", "(REFER TO CONSTRUCTION PLANS)", "NOTES: SEE FINISH PLAN",
                                            "BUILDING ELEVATION - EAST", "A-201"))
    assert result is None  # Not a plan, and the text alone does not show wall information: Jev decides.


def test_wall_and_partition_type_headings_make_a_wall_information_page():
    result = classify_page_from_text(_lines("INTERIOR WALL TYPES", "WALL & PARTITION LEGEND", "2a", "6a", "NTS"))
    assert result["kind"] == "wall_schedule" and result["has_wall_types"] is True


def test_lighting_and_zoning_plans_and_unclear_pages_are_left_to_jev():
    assert classify_page_from_text(_lines("1ST FLOOR LIGHTING PLAN", "A", "B", "C", "D")) is None
    assert classify_page_from_text(_lines("ZONING ANALYSIS", "A", "B", "C", "D")) is None
    assert classify_page_from_text(_lines("one", "two")) is None


def test_a_page_listing_bare_wall_tags_is_left_to_jev_because_callout_heavy_pages_look_the_same():
    assert classify_page_from_text(_lines("SCHEDULES", "WT-8", "WT-9", "WT-10", "WT-11", "FL-1", "FL-2")) is None


def test_a_finish_plan_with_a_finish_key_is_a_floor_plan_but_not_wall_information():
    result = classify_page_from_text(_lines("FIRST FLOOR FINISH PLAN", "SCALE: 1/8\" = 1'-0\"", "PT-1 PAINT GYPSUM BOARD",
                                            "PT-2 PAINT GWB", "WC-1 WALL COVERING GYPSUM BOARD", "NOTES"))
    assert result["kind"] == "floor_plan" and result["has_wall_types"] is False


def test_a_partition_detail_title_makes_a_wall_information_page_but_a_finish_schedule_does_not():
    wall = classify_page_from_text(_lines("PERIMETER FURRING PARTITION 7A", "7A", "SCALE", "1 1/2\" = 1'-0\"", "DETAIL"))
    assert wall["kind"] == "wall_schedule" and wall["has_wall_types"] is True
    finish = classify_page_from_text(_lines("FINISH SCHEDULE", "PT-1 PAINT GYPSUM BOARD", "PT-2 PAINT GWB",
                                            "WC-1 GYPSUM BOARD", "NOTES"))
    assert finish["kind"] == "other" and finish["has_wall_types"] is False


SCALE = "SCALE: 1/8" + chr(34) + " = 1" + chr(39) + "-0" + chr(34)


def test_a_plan_named_in_a_note_is_not_a_drawing_title():
    """Real failures: "SHOWN IN ROOF PLAN" on a details sheet, "REFER TO FINISH PLAN" and a title block that lists
    "PROPOSED FLOOR PLAN," on a notes sheet. None is a drawing, so the text does not call the page a floor plan."""
    for mention in ("SHOWN IN ROOF PLAN", "PROPOSED FLOOR PLAN,", "SEE FLOOR FINISH PLAN", "AS PER FIRST FLOOR PLAN"):
        assert classify_page_from_text(_lines(mention, "NOTES", "A", "B", "C", SCALE)) is None, mention


def test_roof_and_other_trade_plans_are_left_to_jev_even_with_a_scale():
    assert classify_page_from_text(_lines("PROPOSED ROOF PLAN", SCALE, "A", "B", "C")) is None
    assert classify_page_from_text(_lines("1ST FLOOR FRAMING PLAN", SCALE, "A", "B", "C")) is None
    # A floor plan on a mechanical or electrical sheet is that trade's plan, not the wall plan: Jev looks at it.
    for number in ("M1.2", "E1.2", "P-101", "S2.1"):
        assert classify_page_from_text(_lines("FIRST FLOOR PLAN", SCALE, "A", "B", "C"), number=number) is None, number
    assert classify_page_from_text(_lines("FIRST FLOOR PLAN", SCALE, "A", "B", "C"), number="A-1.0")["kind"] == "floor_plan"
    assert classify_page_from_text(_lines("FIRST FLOOR PLAN", SCALE, "A", "B", "C"), number="Page 4")["kind"] == "floor_plan"


def test_a_floor_plan_sheet_title_does_not_need_a_printed_scale_to_keep_its_identity():
    no_scale = _lines("1ST FLOOR PLAN", "A", "B", "C", "D")
    assert classify_page_from_text(no_scale, title="FIRST FLOOR PLAN")["kind"] == "floor_plan"
    far = _lines("1ST FLOOR PLAN", "A", "B", "C", "D", "E", "F", "G", "H", SCALE)  # a scale on the page, not beside the title
    assert classify_page_from_text(far) is None
    assert classify_page_from_text(far, title="DOOR SILL DETAIL") is None
    assert classify_page_from_text(far, title="PLAN KEY NOTES") is None
    assert classify_page_from_text(far, title="FIRST FLOOR PLAN")["kind"] == "floor_plan"


def test_an_enlarged_plan_with_its_scale_is_a_floor_plan_even_on_a_details_sheet():
    result = classify_page_from_text(_lines("1 SPARK PARK ENLARGED PLAN", SCALE, "A", "B", "C"), title="SPARK PARK HUB DETAILS")
    assert result["kind"] == "floor_plan"


def test_a_lone_partition_word_in_a_note_does_not_make_a_wall_information_page():
    assert classify_page_from_text(_lines("ALL PARTITIONS SHALL BE BRACED TO THE DECK ABOVE", "SEE DETAILS FOR PARTITION SUPPORT",
                                          "A", "B", "C")) is None


def test_a_floor_plan_without_scale_keeps_its_identity_for_later_scale_calibration():
    from app.services.ai.local_page_kind import require_printed_scale

    jev = {"kind": "floor_plan", "has_wall_types": True, "confidence": .9, "reason": "A plan.", "evidence": {}}
    no_scale = _lines("PLAN", "A", "B", "C", "D")
    result = require_printed_scale(jev, no_scale)
    assert result["kind"] == "floor_plan" and result["has_wall_types"] is True
    assert result["evidence"]["printed_scale"] is False
    assert require_printed_scale(jev, _lines("PLAN", SCALE, "B", "C", "D"))["kind"] == "floor_plan"
    assert require_printed_scale(jev, _lines("PLAN"))["kind"] == "floor_plan"      # almost no text (a picture): left alone
    assert require_printed_scale({"kind": "detail"}, no_scale) == {"kind": "detail"}


def test_a_printed_plan_title_is_recognized_without_a_printed_scale():
    result = classify_page_from_text(_lines("SECOND FLOOR PLAN", "ROOM 201", "ROOM 202", "DOOR 1", "WINDOW A"),
                                     "A-102", "SECOND FLOOR PLAN")
    assert result["kind"] == "floor_plan"
    assert result["evidence"]["source"] == "page_text"


ROWS = ["AP-1 5/8\" GYPSUM BOARD ACCESS PANEL", "AP-2 5/8\" GYPSUM BOARD PANEL", "AP-3 1/2\" GYPSUM BOARD PANEL", "NOTES"]


def test_a_door_or_access_panel_schedule_is_not_wall_information():
    """Real failure: the codes of a DOOR SCHEDULE (AP-1 access panel, J2, H1) became wall types."""
    by_title = classify_page_from_text(_lines("DOOR SCHEDULE", *ROWS), "A-500", "DOOR SCHEDULE")
    assert by_title["kind"] == "other" and by_title["has_wall_types"] is False
    by_heading = classify_page_from_text(_lines("HARDWARE SCHEDULE", *ROWS), "A-501", "SCHEDULES")
    assert by_heading["kind"] == "other" and by_heading["has_wall_types"] is False
    with_types = classify_page_from_text(_lines("DOOR SCHEDULE", "WALL TYPES", *ROWS), "A-500", "DOOR SCHEDULE")
    assert with_types["has_wall_types"] is True  # a printed wall types heading still wins


def test_a_notes_or_symbols_sheet_without_a_wall_types_heading_is_left_to_the_model():
    rows = ["1A 5/8\" GYPSUM BOARD SYMBOL", "2B 5/8\" GYPSUM BOARD SYMBOL", "3C 1/2\" GYPSUM BOARD SYMBOL", "ABBREVIATIONS"]
    assert classify_page_from_text(_lines("GENERAL NOTES", *rows), "G-100", "GENERAL NOTES, SYMBOLS") is None
    assert classify_page_from_text(_lines("PARTITION TYPES", *rows), "G-100", "GENERAL NOTES")["has_wall_types"] is True


def test_an_egress_or_life_safety_plan_is_not_a_floor_plan_by_its_text():
    """Real failure: "CELLAR TO ROOF EGRESS PLANS" (sheet EG-100) was marked as a floor plan and searched for tags."""
    rows = _lines("CELLAR FLOOR EGRESS PLAN", SCALE, "FIRST FLOOR EGRESS PLAN", "GRAPHIC SCALE", "A")
    assert classify_page_from_text(rows, "EG-100", "CELLAR TO ROOF EGRESS PLANS") is None
    assert classify_page_from_text(_lines("FIRST FLOOR LIFE SAFETY PLAN", SCALE, "A", "B", "C"), "LS-101") is None
    assert classify_page_from_text(_lines("FIRST FLOOR PLAN", SCALE, "A", "B", "C"), number="EG-100") is None


@pytest.mark.parametrize("title,kind", [
    ("CELLAR TO ROOF EGRESS PLANS", "other"), ("LIFE SAFETY PLAN", "other"),
    ("=WATERPROOFING DETAIL @ BATHROOM", "detail"), ("ELEVATOR DETAILS, NOTES & SPECS", "detail"), ("DETAILS", "detail"),
    ("BUILDING SECTIONS A & B", "detail"), ("ENLARGED PLANS & ELEVATIONS", "floor_plan"), ("PLAN DETAILS", "floor_plan"),
    ("PROPOSED FIRST FLOOR PLAN", "floor_plan"), ("616 HARTMAN LANE", "floor_plan"), (None, "floor_plan")])
def test_the_sheet_title_overrules_a_model_that_calls_a_page_a_floor_plan(title, kind):
    model = {"kind": "floor_plan", "has_wall_types": True, "confidence": .9, "evidence": {"source": "gemini_text"}}
    result = demote_non_wall_sheet(model, title)
    assert result["kind"] == kind and result["has_wall_types"] is True


def test_a_printed_plan_title_in_the_text_outweighs_a_details_sheet_title():
    text_rules = {"kind": "floor_plan", "has_wall_types": False, "evidence": {"source": "page_text"}}
    assert demote_non_wall_sheet(text_rules, "DETAILS")["kind"] == "floor_plan"
    assert demote_non_wall_sheet(text_rules, "EGRESS PLANS")["kind"] == "other"


def test_an_egress_drawing_the_model_calls_a_floor_plan_is_not_a_wall_plan():
    answer = {"page_kind": "floor_plan", "has_wall_types": False, "confidence": .9, "reason": "plans", "floor": "",
              "drawings": [{"title": "FIRST FLOOR EGRESS PLAN", "scale": "", "type": "floor_plan"}]}
    assert classification_from_answer(answer, _lines("A", SCALE), 1)["kind"] == "other"
