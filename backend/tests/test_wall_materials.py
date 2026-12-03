"""Each face's material: what the PDF prints for it, and the flag "needs estimator input" when it prints none."""

from types import SimpleNamespace

from app.services.takeoff import wall_runs
from app.services.takeoff.materials import legend_faces, side_status

GWB = '5/8" Type X GWB'
CEMENT = '1/2" cement board'


def _type(text, **changes):
    """A wall type as the legend reading makes it (condition_defaults), with the fields the takeoff reads."""
    found = wall_runs.condition_defaults({"description": text})
    base = dict(id="c", name="T", kind="linear", color="#16a34a", tag="T", height_ft=10.0, notes=text, build=None,
                board_width_ft=4.0, board_length_ft=12.0, waste_pct=10.0, stud_spacing_in=16.0, include_framing=True,
                is_drywall=found["is_drywall"], sides=found["sides"], layers=found["layers"],
                drywall_proof={"category": found["category"]}, opening_width_ft=None, opening_height_ft=None,
                deduct_from_id=None, schedule_qty=None)
    return SimpleNamespace(**{**base, **changes})


def _wall(evidence=None, quantity=100.0):
    return SimpleNamespace(id="w1", classification_id="c", sheet_id="s1", kind="linear", quantity=quantity,
                           evidence=evidence, points=[])


def _run(condition, item=None):
    item = item or _wall()
    return wall_runs._run(item, condition, [item], {}, None, {"s1": 10.0})


def test_interior_and_exterior_abbreviations_put_each_board_on_its_own_face():
    """"INT. SIDE" with a full stop is read as a side, so the two faces of an interior/exterior wall keep their boards."""
    assert legend_faces('5/8" TYPE X GWB INT. SIDE; 1/2" CEMENT BOARD EXT. SIDE') == [
        {"material": GWB, "layers": 1}, {"material": CEMENT, "layers": 1}]
    assert legend_faces('5/8" TYPE X GWB INTERIOR SIDE, 1/2" CEMENT BOARD EXTERIOR SIDE') == [
        {"material": GWB, "layers": 1}, {"material": CEMENT, "layers": 1}]


def test_a_one_sided_type_counts_one_face_and_asks_nothing():
    run = _run(_type('5/8" GWB ON INTERIOR SIDE OF 3-5/8" METAL STUDS'))
    assert run["sides_detail"] == [{"side": "Side A", "material": '5/8" GWB', "layers": 1, "sqft": 1000.0}]
    assert run["board_sqft"] == 1000 and run["needs_material"] is False and run["flag"] is None


def test_a_two_sided_type_with_each_side_named_gets_both_faces_and_asks_nothing():
    run = _run(_type('2 HOUR PARTITION: 5/8" TYPE X GWB EACH SIDE OF 3-5/8" METAL STUDS'))
    assert run["board_sqft"] == 2000 and run["needs_material"] is False and run["input_needed"] == []
    assert {d["material"] for d in run["sides_detail"]} == {GWB}


def test_a_face_the_pdf_prints_no_board_for_is_asked_and_not_given_the_other_faces_board():
    """A saved build with board on side B that names no material: the legend names only side A, so B is not guessed."""
    condition = _type('5/8" GWB ON INTERIOR SIDE OF 3-5/8" METAL STUDS', sides=2, layers=1)
    item = _wall({"build": {"sides": [{"name": "Side A", "material": GWB, "layers": 1},
                                      {"name": "Side B", "material": None, "layers": 1}],
                            "framing": {"include": True, "spacing_in": 16.0}}})
    assert side_status(item, condition)["missing"] is True
    run = _run(condition, item)
    assert run["needs_material"] is True and run["flag"] == wall_runs.NEEDS_INPUT
    assert run["input_needed"] == ["a face has no material printed in the PDF"]
    assert [d["material"] for d in run["sides_detail"]] == [GWB, None]  # side B is counted, its material is left open


def test_a_two_sided_wall_whose_pdf_names_no_side_for_its_board_is_asked_and_still_counts_both_faces():
    run = _run(_type('1 HOUR PARTITION, 5/8" TYPE X GWB, 3-5/8" METAL STUDS @ 16" O.C.'))
    assert run["board_sqft"] == 2000                                     # the legend's board on both faces, as before
    assert run["needs_material"] is True and run["flag"] == wall_runs.NEEDS_INPUT
    assert run["input_needed"] == ["the PDF names no side for its board: say which faces take it"]


def test_a_furred_masonry_wall_with_no_board_printed_is_asked_and_counts_no_board():
    text = '8" CMU FURRED OUT w/ 3-5/8" METAL STUD'
    condition = _type(text)
    assert wall_runs.mixed_without_board(condition.drywall_proof["category"], text)
    run = _run(condition)
    assert run["board_sqft"] == 0
    assert run["flag"] == wall_runs.NEEDS_INPUT and run["needs_material"] is True


def test_a_furred_masonry_wall_whose_board_is_printed_on_one_face_is_not_asked():
    text = '8" CMU FURRED OUT w/ 3-5/8" METAL STUD w/ GYP. BD. ONE SIDE PARTITION WALL (NON-RATED)'
    run = _run(_type(text))
    assert run["flag"] is None and run["needs_material"] is False
    assert run["board_sqft"] == 1000 and [d["material"] for d in run["sides_detail"]] == ["GWB"]


def test_a_concrete_or_masonry_wall_is_never_asked_for_board():
    run = _run(_type("8\" CMU BLOCK WALL W/ 7/8\" HAT CHANNELS"))
    assert run["board_applies"] is False and run["flag"] is None and run["needs_material"] is False
