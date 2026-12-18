"""Walls with more than one height: parts of a wall, their quantities, the API and the legend height hint."""

from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _sheets_are_processed(monkeypatch):
    """These tests are about wall heights: each PDF counts as fully processed here (the processing gate has its own tests)."""
    from app.services.documents import pdf_processing

    monkeypatch.setattr(pdf_processing, "processing_state",
                        lambda db, plan: {"processing_done": True, "steps": [], "blocking": ""})

from test_wall_runs import _condition, _traced, api  # noqa: F401  (api is a fixture)

from app.services.takeoff import wall_runs
from app.services.takeoff.materials import summarize


def _part(share, height, label="", source="estimator"):
    return {"share": share, "height_ft": height, "height_label": label, "source": source}


def _wall(feet, parts=None, sheet="f1", **evidence):
    return SimpleNamespace(id="w", classification_id="c", sheet_id=sheet, quantity=feet,
                           evidence={**({"parts": parts} if parts else {}), **evidence})


def test_each_part_is_counted_with_its_own_height():
    wall = _wall(20, [_part(0.6, 4), _part(0.4, 10)])
    row = summarize([_condition()], [wall], {}, None, {"f1": 9})["rows"][0]
    assert row["wall_sqft"] == pytest.approx(12 * 4 + 8 * 10)            # 128 sq ft, not 20 x 9
    assert row["board_sqft"] == pytest.approx(128 * 2)                    # two faces
    assert row["board_sheets"] == 6                                       # 256 x 1.10 / 48 = 5.9, rounded up
    assert row["heights_ft"] == [4, 10] and row["height_ft"] is None
    assert row["studs"] == 16 and row["track_lf"] == 40                   # framing follows the length, not the height


def test_a_wall_without_parts_counts_as_before():
    row = summarize([_condition()], [_wall(20, height_ft=8)], {}, None, {"f1": 9})["rows"][0]
    assert row["wall_sqft"] == 160


def test_parts_that_do_not_add_up_are_ignored_not_trusted():
    row = summarize([_condition()], [_wall(20, [_part(0.5, 4), _part(0.2, 10)])], {}, None, {"f1": 9})["rows"][0]
    assert row["wall_sqft"] == 180


def test_a_change_of_scale_keeps_the_parts_in_proportion():
    parts = [_part(0.25, 4), _part(0.75, 12)]
    short = summarize([_condition()], [_wall(10, parts)], {}, None, {})["rows"][0]["wall_sqft"]
    long = summarize([_condition()], [_wall(20, parts)], {}, None, {})["rows"][0]["wall_sqft"]
    assert short == pytest.approx(2.5 * 4 + 7.5 * 12) and long == pytest.approx(2 * short)


def test_the_run_shows_every_part_in_its_formula_and_a_heights_note():
    wall = _wall(20, [_part(0.6, 4, "Partial"), _part(0.4, 10, "Deck")])
    run = wall_runs._run(wall, _condition(), [wall], {}, None, {})
    assert run["height_label"] == "2 heights" and run["wall_sqft"] == 128
    assert [p["length_ft"] for p in run["parts"]] == [12, 8]
    lines = [row["formula"] for row in run["calc"]]
    assert "part 1: 12 ft x 4 ft = 48 sq ft (Partial)" in lines and "part 2: 8 ft x 10 ft = 80 sq ft (Deck)" in lines


# ---------------------------------------------------------------- the API


def _put(client, item, parts):
    return client.put(f"/items/{item}/wall-heights", json={"parts": parts})


def test_saving_parts_recounts_the_wall_and_writes_the_history(api):  # noqa: F811
    client, _ = api
    item = _traced(client)                                                # 10 ft at the floor's 10 ft
    reply = _put(client, item, [_part(0.5, 4, "4 ft", "estimator"), _part(0.5, 10, "Deck", "legend")])
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert set(body) == {"item", "classification", "takeoff"}
    assert body["item"]["evidence"]["parts"][1]["source"] == "legend"
    assert "split into 2 heights" in body["item"]["evidence"]["history"][-1]["action"]
    row = body["takeoff"]["rows"][0]
    assert row["wall_sqft"] == 70 and row["runs"][0]["height_label"] == "2 heights"
    back = client.delete(f"/items/{item}/wall-heights").json()
    assert "parts" not in back["item"]["evidence"] and back["takeoff"]["rows"][0]["wall_sqft"] == 100


def test_the_parts_must_make_a_whole_wall_with_sensible_heights(api):  # noqa: F811
    client, _ = api
    item = _traced(client)
    assert _put(client, item, []).status_code == 422
    assert _put(client, item, [_part(0.5, 4), _part(0.4, 10)]).status_code == 422          # shares add to 0.9
    assert _put(client, item, [_part(0.5, 0), _part(0.5, 10)]).status_code == 422
    assert _put(client, item, [_part(0.5, 4), _part(0.5, 201)]).status_code == 422
    assert _put(client, item, [{**_part(1, 9), "source": "guess"}]).status_code == 422
    assert _put(client, item, [_part(1 / 13, 9)] * 13).status_code == 422                   # more than 12 parts
    assert _put(client, item, [_part(0.5, 4), _part(0.5004, 10)]).status_code == 200        # within tolerance
    assert _put(client, "missing", [_part(1, 9)]).status_code == 404


def test_a_manual_low_height_saves_and_recalculates_only_the_selected_wall(api):
    client, _ = api
    first, second = _traced(client), _traced(client)
    saved = _put(client, second, [_part(1, 1.5, 'Manual: 18"')])
    assert saved.status_code == 200, saved.text
    runs = {run["id"]: run for run in saved.json()["takeoff"]["rows"][0]["runs"]}
    assert runs[first]["height_ft"] == 10
    assert runs[second]["height_ft"] == 1.5 and runs[second]["wall_sqft"] == 15


def test_a_double_traced_wall_keeps_counting_once_with_parts(api):  # noqa: F811
    client, _ = api
    item = _traced(client)
    client.post(f"/items/{item}/double-trace")
    body = _put(client, item, [_part(0.5, 4), _part(0.5, 10)]).json()
    row = body["takeoff"]["rows"][0]
    assert row["item_count"] == 1 and row["wall_sqft"] == 70 and row["board_sqft"] == 280   # 70 sq ft x 2 faces x 2 layers
    assert row["runs"][0]["parts"] and row["runs"][0]["double"] is True


def test_a_wall_can_be_traced_with_parts_and_the_legend_hint_is_offered(api):  # noqa: F811
    client, _ = api
    reply = client.post("/sheets/s0/wall-runs", json={"tag": "2A", "points": [[0, 0], [100, 0]],
                                                        "parts": [_part(0.3, 4), _part(0.7, 10)]})
    assert reply.status_code == 201, reply.text
    assert reply.json()["takeoff"]["rows"][0]["wall_sqft"] == pytest.approx(10 * (0.3 * 4 + 0.7 * 10))
    tags = client.get("/sheets/s0/wall-takeoff").json()["tags"]
    assert all("height_hint" in tag for tag in tags)


def test_the_assistant_reports_the_area_weighted_height_and_the_parts(api):  # noqa: F811
    from app.services.ai.assistant_traced import traced_evidence

    client, sessions = api
    item = _traced(client)                                                # 10 ft traced
    assert _put(client, item, [_part(0.4, 4, "Partial"), _part(0.6, 10, "Deck")]).status_code == 200
    with sessions() as db:
        text = traced_evidence(db, "p", "how high are the 2A walls")["text"]
    # 40% at 4 ft and 60% at 10 ft is 7.6 ft over the whole wall: 76 sq ft, not the floor's 10 ft.
    assert "Wall heights: 7.6 ft area-weighted, in 2 parts: 4 ft at 4 ft (Partial) + 6 ft at 10 ft (Deck) on 1 run." in text
    assert "76 sq ft of wall" in text


# ---------------------------------------------------------------- the legend height hint


@pytest.mark.parametrize("text,hint", [
    ("EXTEND WALL TO UNDERSIDE OF DECK", "deck"), ("FULL HEIGHT", "deck"), ("EXTEND TO ROOF DECK", "deck"),
    ("UP TO DECK", "deck"), ("WALL TO STRUCTURE ABOVE", "deck"), ("PARTITION TO CEILING", "ceiling"),
    ("EXTEND 6\" ABOVE CEILING", "ceiling"), ("4'-0\" HIGH PARTITION WALL", "partial"), ("HALF WALL", "partial"),
    ("KNEE WALL", "partial"), ("2 HOUR RATED PARTITION", None), ("ACOUSTICAL CEILING TILE", None),
    ("3-5/8\" STUDS 16\" OC", None), (None, None), ("", None),
    ("EXTEND TO DECK ABOVE", "deck"), ("TO STRUCTURE", "deck"), ("U.N.O. FULL HEIGHT", "deck"),
    ("TO UNDERSIDE OF ROOF DECK", "deck"), ("ABOVE CEILING TO DECK", "deck"), ("SHAFT WALL FULL HEIGHT", "deck"),
    ("EXTEND TO U/S OF THE FLOOR ABOVE", "deck"), ("UP TO UNDERSIDE OF SLAB ABOVE", "deck"), ("TO ROOF JOISTS", "deck"),
    ("PARTIAL HEIGHT", "partial"), ("PARTIAL HT. PARTITION", "partial"), ("LOW WALL", "partial"),
    # negatives: a finish or a fitting that is full height, a deck or slab that is not a height, and a legend that says both
    ("CERAMIC TILE FULL HEIGHT", None), ("FULL HEIGHT GLASS", None), ("METAL DECK", None), ("SLAB ON GRADE", None),
    ("STRUCTURE ABOVE", None), ("PARTIAL HEIGHT CERAMIC TILE", "partial"), ("KNEE WALL, EXTEND TO DECK", None)])
def test_the_legend_height_hint(text, hint):
    assert wall_runs.height_hint(text) == hint
