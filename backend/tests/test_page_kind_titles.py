"""A sheet title that names a finish plan or a canopy drawing is not a floor plan of walls, and the word "partition" alone
does not make a wall information page."""

import pytest

from app.services.ai.local_page_kind import classify_page_from_text, demote_non_wall_sheet


@pytest.mark.parametrize("title,kept", [
    ("FLOOR FINISH PLAN, ROOM FINISH SCHEDULES NOTES AND DETAILS", False),
    ("FIRST FLOOR FINISH PLAN", False),
    ("PAY STATION CANOPY", False),
    ("KITCHEN EQUIPMENT PLAN", False),
    ("FURNITURE LAYOUT PLAN", False),
    ("ENLARGED KIOSK PLAN AND DETAILS", False),
    ("FLOOR PLAN & FINISH PLAN", True),
    ("FLOOR AND FINISH PLAN", True),
    ("FIRST FLOOR PLAN - ADD ALTERNATE CANOPY", True),
    ("FLOOR PLAN (FURNITURE)", True),
    ("ENLARGED RESTROOM PLAN, SCHEDULES AND EQUIPMENT", True),
    ("PROPOSED FLOOR PLAN, PARTITION TYPES, LEGEND, AND NOTES", True),
    ("PROPOSED CELLAR FLOOR", True),
])
@pytest.mark.parametrize("source", ["page_text", "gemini_text"])
def test_the_title_demotes_whoever_classified_the_page(title, kept, source):
    result = demote_non_wall_sheet({"kind": "floor_plan", "has_wall_types": True, "evidence": {"source": source}}, title)
    assert (result["kind"] == "floor_plan") is kept
    assert result["has_wall_types"] is True


def _lines(*texts):
    return [{"text": text, "box": [0, i * 30, 200, i * 30 + 12]} for i, text in enumerate(texts)]


def test_details_titled_type_n_with_a_stray_partition_label_are_not_wall_information():
    lines = _lines("TYPE 1 CONCRETE BENCH DETAILS PLAN & SECTION", "TYPE 2 BENCH DETAILS", "SCALE 1:20", "Cement wall",
                   "partition", "SHRUB PLANTING AND DETAIL")
    assert classify_page_from_text(lines, None, "LANDSCAPING DETAIL") is None


@pytest.mark.parametrize("heading", ["PERIMETER FURRING PARTITION 7A", "PARTITION TYPE DETAIL 5E - 2 HR RATED"])
def test_a_titled_partition_detail_is_still_wall_information(heading):
    result = classify_page_from_text(_lines(heading, "SCALE 1:20", "A", "B", "C", "D"), None, "DETAILS")
    assert result["kind"] == "wall_schedule"
