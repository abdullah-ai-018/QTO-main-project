"""Material quantities from takeoff (materials.summarize), checked by hand arithmetic."""
import math
from types import SimpleNamespace

from app.services.takeoff.materials import summarize, summarize_by_sheet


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


# ---- boards named without a thickness, or with a quality in front of the board ----

def test_a_board_printed_with_qualities_and_no_thickness_is_still_the_wall_type_material():
    """Real legend rows of a plan set: A3 prints no thickness and calls its board "TYPE X ABUSE, MOLD AND MOISTURE
    RESISTANT GYPSUM BOARD"; the wall traced with it had no material."""
    from app.services.takeoff.materials import legend_faces, legend_material

    a3 = '3 5/8" METAL STUD W/ (1) LAYER TYPE X ABUSE, MOLD AND MOISTURE\nRESISTANT GYPSUM BOARD'
    assert legend_material(a3) == "Type X abuse/mold/moisture-resistant GWB"
    a4 = ('3 5/8" METAL STUD W/ (1) LAYER 5/8" TYPE X ABUSE, MOLD AND MOISTURE\nRESISTANT GYPSUM BOARD AND (1) LAYER 1" TYPE X '
          'ABUSE, MOLD AND\nMOISTURE RESISTANT GYPSUM BOARD - COORDINATE WITH CONSTRUCTION')
    assert legend_material(a4) == '5/8" Type X abuse/mold/moisture-resistant GWB'
    assert legend_faces(a3) is None  # no side is named: the wall type's layers and the printed board fill both sides


def test_plain_boards_and_a_later_thicknessless_mention_read_as_before():
    from app.services.takeoff.materials import legend_faces, legend_material

    assert legend_material('5/8" TYPE X GWB EACH SIDE') == '5/8" Type X GWB'
    assert legend_material('1/2" CEMENT BOARD') == '1/2" cement board'
    text = '5/8" TYPE X GWB EACH SIDE. PROVIDE GYP. BD. AT SOFFITS'
    assert legend_faces(text) == [{"material": '5/8" Type X GWB', "layers": 1}, {"material": '5/8" Type X GWB', "layers": 1}]
    assert legend_material("METAL STUD PARTITION, 2 HR RATED") is None


def test_a_traced_wall_of_a_type_with_a_thicknessless_board_gets_that_board_on_both_sides():
    from types import SimpleNamespace

    from app.services.takeoff.materials import build_of

    a3 = SimpleNamespace(notes='A3\n3 5/8" METAL STUD W/ (1) LAYER TYPE X ABUSE, MOLD AND MOISTURE\nRESISTANT GYPSUM BOARD',
                         build=None, sides=2, layers=1, include_framing=True, stud_spacing_in=16)
    sides = build_of(SimpleNamespace(evidence=None), a3)["sides"]
    assert [side["material"] for side in sides] == ["Type X abuse/mold/moisture-resistant GWB"] * 2


def test_quantities_split_by_floor_plan_add_up_to_the_project():
    types = [wall_type()]
    items = [item("w", 20, sheet="s1"), item("w", 30, sheet="s2"), item("w", 10, sheet="s2")]
    sheets = [SimpleNamespace(id=sid, number=sid.upper(), title="Plan") for sid in ("s1", "s2", "s3")]
    floors = summarize_by_sheet(types, items, {}, sheets)
    assert [f["sheet_id"] for f in floors] == ["s1", "s2"]  # a plan with nothing on it is left out
    assert [f["rows"][0]["quantity"] for f in floors] == [20, 40]
    assert sum(f["rows"][0]["quantity"] for f in floors) == row(summarize(types, items, {}), "w")["quantity"]

