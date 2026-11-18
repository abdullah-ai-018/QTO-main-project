"""Material quantities from takeoff (materials.summarize), checked by hand arithmetic."""
import math
from types import SimpleNamespace

import pytest

from app.services.takeoff.materials import summarize


def wall_type(**kw):
    base = dict(id="w", name="A1", kind="linear", color="#000", height_ft=10.0, sides=2, layers=1,
                include_framing=True, stud_spacing_in=16.0, board_width_ft=4.0, board_length_ft=12.0,
                waste_pct=10.0, opening_width_ft=None, opening_height_ft=None, deduct_from_id=None, schedule_qty=None)
    return SimpleNamespace(**{**base, **kw})


def door_type(qty_schedule=None, deduct_from="w"):
    return wall_type(id="d", name="Door 3070", kind="count", opening_width_ft=3.0, opening_height_ft=7.0,
                     deduct_from_id=deduct_from, schedule_qty=qty_schedule, include_framing=False)


def item(cid, qty, points=None, sheet="s1"):
    return SimpleNamespace(classification_id=cid, quantity=qty, points=points or [], sheet_id=sheet)


def row(summary, cid):
    return next(r for r in summary["rows"] if r["classification_id"] == cid)


def test_board_sheets_studs_track():
    s = summarize([wall_type()], [item("w", 40.0), item("w", 60.0)], {})
    r = row(s, "w")
    assert r["wall_sqft"] == 1000  # 100 LF x 10 ft
    assert r["board_sqft"] == 2000  # 2 sides x 1 layer
    assert r["board_sheets"] == math.ceil(2000 * 1.10 / 48)  # 4x12 board, 10% waste
    assert r["studs"] == (math.ceil(40 * 12 / 16) + 1) + (math.ceil(60 * 12 / 16) + 1)  # per run
    assert r["track_lf"] == 200  # top + bottom


def test_counted_doors_deduct_from_their_wall_type():
    s = summarize([wall_type(), door_type()], [item("w", 100.0)] + [item("d", 1)] * 4, {})
    r = row(s, "w")
    assert r["openings_deducted_sqft"] == pytest.approx(4 * 3 * 7 * 2)  # both sides
    assert r["board_sqft"] == pytest.approx(2000 - 168)
    assert row(s, "d")["quantity"] == 4


def test_schedule_quantity_used_when_nothing_counted():
    s = summarize([wall_type(), door_type(qty_schedule=5)], [item("w", 100.0)], {})
    assert row(s, "w")["openings_deducted_sqft"] == pytest.approx(5 * 21 * 2)
    assert row(s, "d")["quantity"] == 5


def test_deduction_never_goes_negative():
    s = summarize([wall_type(), door_type(qty_schedule=500)], [item("w", 10.0)], {})
    assert row(s, "w")["board_sqft"] == 0 and row(s, "w")["board_sheets"] == 0


# ---- doors on walls that already stop at them (no double deduction) -----------------------------
PPF = 10.0  # px per foot; 100 ft wall along y = 0, one 3'-0" door at x = 50 ft
FACES = 2  # wall_type(): 2 sides x 1 layer


def door_summary(wall_items, door_at=(500, 0), ppf=PPF):
    return row(summarize([wall_type(), door_type()], wall_items + [item("d", 1, [list(door_at)])], {},
                         {"s1": ppf}), "w")


def test_wall_drawn_through_the_door_is_deducted():
    r = door_summary([item("w", 100.0, [[0, 0], [1000, 0]])])
    assert r["openings_deducted_sqft"] == pytest.approx(3 * 7 * FACES)
    assert r["headers_added_sqft"] == 0 and r["openings_in_wall_gaps"] == 0


def test_wall_stopping_at_the_door_is_not_deducted_again_and_gets_its_header():
    r = door_summary([item("w", 48.5, [[0, 0], [485, 0]]), item("w", 48.5, [[515, 0], [1000, 0]])])
    assert r["openings_deducted_sqft"] == 0 and r["openings_in_wall_gaps"] == 1
    assert r["headers_added_sqft"] == pytest.approx(3 * (10 - 7) * FACES)  # the 3 ft strip above the door
    # Same board as the wall drawn through the door: 97 LF of wall + header == 100 LF minus the opening.
    through = door_summary([item("w", 100.0, [[0, 0], [1000, 0]])])
    assert r["board_sqft"] == pytest.approx(through["board_sqft"])


def test_door_with_no_wall_near_is_still_deducted():
    r = door_summary([item("w", 100.0, [[0, 0], [1000, 0]])], door_at=(500, 400))
    assert r["openings_deducted_sqft"] == pytest.approx(3 * 7 * FACES)


def test_door_on_another_sheet_does_not_see_these_walls():
    walls = [item("w", 48.5, [[0, 0], [485, 0]], sheet="s2"), item("w", 48.5, [[515, 0], [1000, 0]], sheet="s2")]
    assert door_summary(walls)["openings_deducted_sqft"] == pytest.approx(3 * 7 * FACES)


def test_demo_plan_doors_all_sit_in_wall_gaps():
    """Detected doors on the demo plan's walls (which stop at every door): none deducted twice."""
    from app.services.detection.doors import detect_doors
    from evals.fixtures import DPI, PPF as DEMO_PPF, demo_page, demo_walls_px
    walls = [item("w", 1.0, w["points"]) for w in demo_walls_px()]
    doors = [item("d", 1, [d["at"]]) for d in detect_doors(demo_page(), DPI, DEMO_PPF)["doors"]]
    r = row(summarize([wall_type(), door_type()], walls + doors, {}, {"s1": DEMO_PPF}), "w")
    assert r["openings_in_wall_gaps"] == 12 and r["openings_deducted_sqft"] == 0
