"""Flooring step 2: finish plans, floor plans and finish schedules are found from the PDF's own text."""

import fitz

from app.trades.flooring.contract import FINISH_PLAN, FINISH_SCHEDULE, FLOOR_PLAN
from app.trades.flooring.pages import find_pages


def _doc(*pages):
    """One sheet per argument: a list of (text, x, y, size). Each also gets a paragraph of ordinary small notes."""
    doc = fitz.open()
    for items in pages:
        page = doc.new_page(width=1200, height=800)
        for i in range(12):
            page.insert_text((40, 40 + 12 * i), "General note text of the ordinary size on this sheet", fontsize=8)
        for text, x, y, size in items:
            page.insert_text((x, y), text, fontsize=size)
    return doc


def test_plan_titles_and_schedule_headings_are_found():
    found = find_pages(_doc(
        [("FIRST FLOOR FINISH PLAN", 300, 700, 18)],
        [("1ST FLOOR PLAN", 300, 700, 18)],
        [("ROOM FINISH SCHEDULE", 300, 200, 14)],
        [("SECOND FLOOR CONSTRUCTION PLAN", 300, 700, 18), ("FINISH SCHEDULE", 800, 100, 14)],
    ))
    assert [(p.page_index, p.kinds) for p in found] == [
        (0, (FINISH_PLAN,)), (1, (FLOOR_PLAN,)), (2, (FINISH_SCHEDULE,)), (3, (FLOOR_PLAN, FINISH_SCHEDULE))]
    assert found[0].title == "FIRST FLOOR FINISH PLAN"
    assert "FIRST FLOOR FINISH PLAN" in found[0].reason


def test_a_small_title_counts_only_with_its_scale_beside_it():
    with_scale = [("FLOOR PLAN", 300, 700, 8), ('SCALE: 1/4" = 1\'-0"', 300, 712, 8)]
    found = find_pages(_doc(with_scale, [("FLOOR PLAN", 300, 700, 8)]))
    assert [p.page_index for p in found] == [0]


def test_other_drawings_indexes_and_notes_are_not_flooring_pages():
    assert find_pages(_doc(
        [("FIRST FLOOR DEMOLITION PLAN", 300, 700, 18)],
        [("REFLECTED CEILING PLAN - FIRST FLOOR", 300, 700, 18)],
        [("1ST FLOOR LIGHTING PLAN", 300, 700, 18)],
        [("FIRST FLOOR PLAN", 300, 600, 18), ("S-100", 1120, 770, 30)],   # a structural sheet
        [("A-101  FIRST FLOOR PLAN", 300, 300, 8), ("A-102  SECOND FLOOR PLAN", 300, 312, 8)],
        [("SEE FINISH SCHEDULE", 300, 300, 14), ("REFER TO FLOOR PLAN", 300, 340, 14)],
        [("FINISH PLAN LEGEND", 300, 300, 14), ("DOOR FINISH SCHEDULE", 300, 340, 14)],
    )) == []


def test_a_page_without_text_gives_nothing():
    doc = fitz.open()
    doc.new_page()
    assert find_pages(doc) == []


def test_a_schedule_heading_broken_over_two_lines_of_a_title_block():
    found = find_pages(_doc(
        [("INTERIOR FINISH", 900, 700, 24), ("SCHEDULE 1 OF 2", 900, 726, 24)],
        [("INTERIOR FINISH", 900, 500, 24), ("SCHEDULE 1 OF 2", 900, 700, 24)],   # not one heading
        [("DOOR FINISH", 900, 700, 24), ("SCHEDULE", 900, 726, 24)],
    ))
    assert [(p.page_index, p.kinds) for p in found] == [(0, (FINISH_SCHEDULE,))]
    assert found[0].title == "INTERIOR FINISH SCHEDULE 1 OF 2"
