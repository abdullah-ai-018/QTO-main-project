"""Material quantities from takeoff (materials.summarize), checked by hand arithmetic."""
import math
from types import SimpleNamespace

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


def test_doors_and_windows_are_counted_but_never_cut_out_of_the_board():
    """The estimator's rule: the wall area is taken whole, whatever doors are counted or scheduled."""
    for doors in ([item("d", 1)] * 4, []):
        s = summarize([wall_type(), door_type(qty_schedule=5)], [item("w", 100.0)] + doors, {})
        r = row(s, "w")
        assert r["board_sqft"] == 2000 and r["openings_deducted_sqft"] == 0 and r["headers_added_sqft"] == 0
        assert row(s, "d")["quantity"] == (4 if doors else 5)       # still counted (or taken from the schedule)
