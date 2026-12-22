"""Waste, attic stock and room kind: every condition has a value, and a locker room is never a restroom."""

import pytest

from app.trades.flooring import estimating, rules


def test_every_condition_has_a_waste_and_an_attic_stock_value():
    assert set(estimating.WASTE_PCT) == set(rules.UNITS)
    assert set(estimating.ATTIC_STOCK_PCT) == set(rules.UNITS)


def test_counted_items_get_no_waste_and_no_attic_stock():
    for key, unit in rules.UNITS.items():
        if unit == "EA":
            assert estimating.order_quantity(key, 7) == (7, 0)


@pytest.mark.parametrize("name", ["LOCKER ROOM", "Men's Lockers 110", "LOCKER/SHOWER", "WOMEN'S LOCKER & TOILET"])
def test_a_locker_room_is_its_own_kind(name):
    assert estimating.room_kind(name) == "locker"


@pytest.mark.parametrize("name", ["RESTROOM 102", "Rest Rooms", "W.C.", "Staff Toilets", "SHOWER", "Wash Room"])
def test_restrooms_however_they_are_written(name):
    assert estimating.room_kind(name) == "restroom"


@pytest.mark.parametrize("name", ["", "OFFICE", "JANITOR CLOSET", "TOILET PAPER STORAGE", "LOCKER STORAGE",
                                  "BATHURST SUITE", "BLOCKER BAY"])
def test_other_rooms_match_whole_words_only(name):
    assert estimating.room_kind(name) == "other"


def test_attic_stock_is_figured_on_the_net_quantity_and_kept_separate():
    assert estimating.order_quantity("carpet_tile", 1000) == (1050, 50)
    assert estimating.order_quantity("porcelain_tile", 200) == (220, 6)
    assert estimating.order_quantity("wall_base", 500) == (550, 10)
    assert estimating.order_quantity("sealed_concrete", 300) == (300, 0)


def test_an_unknown_condition_or_a_negative_quantity_is_refused():
    with pytest.raises(KeyError):
        estimating.order_quantity("drywall", 10)
    with pytest.raises(ValueError):
        estimating.order_quantity("vct", -1)
