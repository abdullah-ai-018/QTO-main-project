"""The flooring estimator's standing rules, and the promise that a filled gap is always flagged, never silent."""

import pytest

from app.trades.flooring import rules


@pytest.mark.parametrize("name", ["RESTROOM", "RESTROOM ACCESSIBLE 102", "Women's Washroom", "Staff Toilet 204",
                                  "BATHROOM"])
def test_a_restroom_is_recognised_whatever_the_plan_calls_it(name):
    assert rules.is_wet_room(name)


@pytest.mark.parametrize("name", ["OFFICE", "STORAGE/ UTILITY ROOM", "SERVER/ 104", "ELECTRICAL ROOM 106", "CORRIDOR",
                                  "VESTIBULE", "BREAK ROOM", "", "101"])
def test_a_dry_room_is_not_mistaken_for_a_restroom(name):
    assert not rules.is_wet_room(name)


def test_a_restroom_with_no_schedule_gets_porcelain_tile_and_no_wall_base():
    floor = rules.floor_finish("RESTROOM 102")
    assert floor.value == "porcelain tile" and floor.needs_confirming
    assert rules.wall_base("RESTROOM 102") is None  # tile runs up the wall instead


def test_a_room_the_schedule_does_not_cover_gets_sealed_concrete():
    floor = rules.floor_finish("STORAGE/ UTILITY ROOM")
    assert floor.value == "sealed concrete" and floor.needs_confirming
    assert "no floor finish scheduled" in floor.why


def test_the_schedule_always_wins_over_a_rule():
    for room in ("RESTROOM 102", "OFFICE 101"):
        floor = rules.floor_finish(room, scheduled="CS-01S")
        assert floor.value == "CS-01S" and floor.from_plan and not floor.needs_confirming
    base = rules.wall_base("OFFICE 101", scheduled="FTB-01")
    assert base.value == "FTB-01" and base.from_plan


def test_every_dry_room_gets_a_four_inch_base_and_the_missing_material_is_asked_not_guessed():
    base = rules.wall_base("OFFICE 101")
    assert rules.WALL_BASE_HEIGHT_IN == 4 and '4"' in base.value and "rubber" in base.value
    assert base.needs_confirming and "does not name the material" in base.why
    assert rules.UNITS["wall_base"] == "LF"


def test_an_exterior_threshold_is_counted_and_kept_out_of_the_bid_until_the_spec_says_otherwise():
    assumed = rules.exterior_threshold()
    assert rules.UNITS["exterior_threshold"] == "EA"  # counted per opening, never measured
    assert assumed.needs_confirming and "Division 08" in assumed.why
    drawn = rules.exterior_threshold(shown_on_finish_plan=True)
    assert drawn.from_plan and "flooring scope" in drawn.why


def test_wall_tile_height_is_offered_only_in_a_restroom_and_only_as_the_estimators_three_sizes():
    assert rules.wall_tile_height_ft("OFFICE 101") is None
    assert [label for _, label in rules.WALL_TILE_HEIGHTS_FT] == ["5'-0\"", "6'-8\"", "7'-0\""]
    assert [round(ft, 3) for ft, _ in rules.WALL_TILE_HEIGHTS_FT] == [5.0, 6.667, 7.0]

    chosen = rules.wall_tile_height_ft("RESTROOM 102")
    assert chosen.needs_confirming and all(label in chosen.why for _, label in rules.WALL_TILE_HEIGHTS_FT)

    given = rules.wall_tile_height_ft("RESTROOM 102", scheduled_ft=4.0)
    assert given.value == 4.0 and given.from_plan  # a height on the drawings is used as drawn


def test_a_transition_strip_is_measured_only_where_two_different_floors_meet():
    assert rules.needs_transition("wood", "rubber")
    assert not rules.needs_transition("CS-01S", "cs-01s  ")  # same finish, just typed differently
    assert not rules.needs_transition("wood", None)  # an unknown neighbour is the estimator's call
    assert rules.UNITS["transition_strip"] == "LF"


def test_a_rule_that_fills_a_gap_always_says_so():
    """Nothing the estimator has not seen may reach a bid as if it came from the drawings."""
    filled = [rules.floor_finish("OFFICE 101"), rules.floor_finish("RESTROOM 102"), rules.wall_base("OFFICE 101"),
              rules.wall_tile_height_ft("RESTROOM 102")]
    assert all(f.source == rules.DEFAULT and f.needs_confirming and f.why for f in filled)


@pytest.mark.parametrize("name", ["REST ROOM", "Wash Room 2", "RESTROOMS", "TOILETS", "W.C."])
def test_other_ways_of_writing_a_restroom(name):
    assert rules.is_wet_room(name)


def test_a_store_room_for_restroom_supplies_is_not_a_restroom():
    assert not rules.is_wet_room("TOILET PAPER STORAGE")


def test_wall_tile_is_traced_along_the_wall_not_filled_like_a_floor():
    kind = next(t for t in rules.CONDITION_TYPES if t["key"] == "wall_tile")
    assert kind["kind"] == "linear" and kind["unit"] == "SF"


def test_a_locker_room_is_not_a_restroom():
    """The estimator counts locker rooms on their own: they are not tiled or left without a base by rule."""
    assert not rules.is_wet_room("LOCKER ROOM")
