from app.services.ai.local_page_kind import classify_page_from_text


def _lines(*texts):
    return [{"text": text, "box": [20, 20 + 40 * i, 400, 40 + 40 * i]} for i, text in enumerate(texts)]


def test_a_printed_floor_plan_title_makes_a_floor_plan_even_with_a_legend_on_the_sheet():
    result = classify_page_from_text(_lines("SECOND FLOOR CONSTRUCTION PLAN", "CONSTRUCTION PLAN LEGEND",
                                            "NEW PARTITION TYPE TAG", "GENERAL NOTES", "1/8\" = 1'-0\""))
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
    result = classify_page_from_text(_lines("FIRST FLOOR FINISH PLAN", "PT-1 PAINT GYPSUM BOARD", "PT-2 PAINT GWB",
                                            "WC-1 WALL COVERING GYPSUM BOARD", "NOTES"))
    assert result["kind"] == "floor_plan" and result["has_wall_types"] is False


def test_a_partition_detail_title_makes_a_wall_information_page_but_a_finish_schedule_does_not():
    wall = classify_page_from_text(_lines("PERIMETER FURRING PARTITION 7A", "7A", "SCALE", "1 1/2\" = 1'-0\"", "DETAIL"))
    assert wall["kind"] == "wall_schedule" and wall["has_wall_types"] is True
    finish = classify_page_from_text(_lines("FINISH SCHEDULE", "PT-1 PAINT GYPSUM BOARD", "PT-2 PAINT GWB",
                                            "WC-1 GYPSUM BOARD", "NOTES"))
    assert finish["kind"] == "other" and finish["has_wall_types"] is False
