"""Step 8: rooms get their finishes from the drawings first, and a standing rule only fills a gap, flagged."""

from app.trades.flooring import rules
from app.trades.flooring.contract import Room, ScheduleResult, ScheduleRow
from app.trades.flooring.match import match_rooms


def room(number="", name="", confidence=0.9):
    return Room(number=number, name=name, points=[[0, 0], [1, 0], [1, 1]], area_sf=100, perimeter_lf=40,
                confidence=confidence)


def schedule(*rows):
    return ScheduleResult(rows=[ScheduleRow(*r) for r in rows])


def one(r, s):
    return match_rooms([r], s)[0]


def test_the_scheduled_finish_wins_and_numbers_match_however_they_are_written():
    found = one(room("007", "OFFICE"), schedule(("7", "OFFICE", "CPT-1", "RB-1", "PT-1")))
    assert (found.floor, found.base, found.wall) == ("CPT-1", "RB-1", "PT-1")
    assert (found.floor_source, found.base_source, found.confidence) == ("plan", "plan", 0.9)


def test_a_restroom_takes_the_base_the_drawings_specify_and_none_otherwise():
    drawn = one(room("116", "RESTROOM #1"), schedule(("116", "RESTROOM #1", "FF-4", "B-2", "WF-9")))
    assert (drawn.kind, drawn.base, drawn.base_source) == ("restroom", "B-2", "plan")
    silent = one(room("1", "RESTROOM A"), schedule(("1", "RESTROOM A", "TL-1", "", "")))
    assert (silent.base, silent.base_source) == ("", "none")


def test_wall_tile_printed_in_the_base_position_is_not_a_base():
    s = schedule(("1", "RESTROOM A", "TL-1", "TL-2 / TL-3", ""))
    s.legend = {"TL-2": "WALL TILE, ALMOND", "TL-3": "WALL TILE ACCENT"}
    found = one(room("1", "RESTROOM A"), s)
    assert found.base == "" and any("wall finish" in f for f in found.flags)


def test_a_locker_room_is_not_a_restroom_and_nothing_is_assumed_for_its_floor():
    found = one(room("2", "MEN'S LOCKER ROOM"), schedule(("9", "OFFICE", "CPT-1", "RB-1", "")))
    assert (found.kind, found.floor, found.floor_source) == ("locker", "", "none")
    assert found.confidence < 0.5


def test_nothing_given_means_sealed_concrete_with_base_and_both_are_flagged():
    found = one(room("", "STORAGE"), ScheduleResult(rows=[]))
    assert (found.floor, found.floor_source) == (rules.UNSCHEDULED_FLOOR, "default")
    assert found.base_source == "default" and len(found.flags) >= 3 and found.confidence < 0.5


def test_two_rooms_of_one_name_with_different_finishes_are_not_guessed_between():
    found = one(room("", "OFFICE"), schedule(("1", "OFFICE", "CPT-1", "RB-1", ""), ("2", "OFFICE", "LVT-1", "RB-1", "")))
    assert found.floor_source == "default" and any("different finishes" in f for f in found.flags)


def test_none_and_existing_are_not_materials_and_another_name_is_said_aloud():
    found = one(room("101", "OFFICE"), schedule(("101", "STORAGE", "ETR", "N/A", "")))
    assert (found.floor, found.base, found.floor_source) == ("", "", "plan")
    assert found.confidence <= 0.5 and any("check it is the same room" in f for f in found.flags)


def test_a_schedule_by_kind_of_room_covers_each_of_them_and_apostrophes_do_not_matter():
    s = schedule(("", "LIVING/BEDROOM", "WD.", "W.B.", ""), ("", "BATH", "T.B.D.", "", ""),
                 ("", "UTILITY & JANITOR'S ROOM", "FL-1", "WB-1", ""))
    assert one(room("", "BEDROOM #1"), s).floor == "WD."
    assert one(room("", "UTILITY & JANITORS ROOM"), s).floor == "FL-1"
    bath = one(room("", "BATHROOM"), s)
    assert bath.floor == "" and any("TBD" in f for f in bath.flags)


def test_a_dash_for_the_base_means_none_not_the_usual_four_inches():
    found = one(room("", "RESTROOM STORAGE"), schedule(("", "RESTROOM STORAGE", "FL-1", "-", "")))
    assert (found.floor, found.base, found.base_source) == ("FL-1", "", "plan")
