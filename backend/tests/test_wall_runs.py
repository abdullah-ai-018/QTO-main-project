"""The estimator traces a wall and names its legend type; the app keeps the length, area and materials."""

from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _sheets_are_processed(monkeypatch):
    """These tests are about walls: each PDF counts as fully processed here (the processing gate has its own tests)."""
    from app.services.documents import pdf_processing

    monkeypatch.setattr(pdf_processing, "processing_state",
                        lambda db, plan: {"processing_done": True, "steps": [], "blocking": ""})
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import Organization, PlanFile, Project, Sheet, TakeoffItem, User, WallPage
from app.routers import items, wall_takeoff
from app.services.takeoff import wall_runs
from app.services.takeoff.geometry import compute_quantity
from app.services.takeoff.materials import summarize

TWO_LAYER = ("2 HOUR RATED PARTITION w/ TWO LAYERS OF 5/8\" TYPE 'X' GWB ON EACH SIDE OF 3 5/8\" METAL STUDS @ 24\" O.C.")
CMU = "3 HOUR RATED CMU WALL. 8\" CMU BLOCKS WALL."


def test_a_drywall_type_is_read_for_layers_sides_and_framing():
    found = wall_runs.condition_defaults({"description": TWO_LAYER})
    assert (found["layers"], found["sides"], found["include_framing"], found["is_drywall"]) == (2, 2, True, True)
    one = wall_runs.condition_defaults({"description": "(1) LAYER OF 5/8\" GWB ON ONE SIDE OF 3 5/8\" METAL STUDS"})
    assert (one["layers"], one["sides"]) == (1, 1)


def test_a_masonry_or_concrete_type_takes_no_board_or_framing():
    for text in (CMU, "3 HOUR RATED REINFORCED CONCRETE WALL"):
        found = wall_runs.condition_defaults({"description": text})
        assert (found["is_drywall"], found["include_framing"]) == (False, False)


def test_a_rated_partition_with_no_construction_printed_is_counted_but_left_undecided():
    found = wall_runs.condition_defaults({"description": "2 HOUR RATED PARTITION GA FILE: WP 1524"})
    assert found["is_drywall"] is None and found["include_framing"] is True


def _condition(**values):
    base = dict(id="c", name="2A", kind="linear", color="#16a34a", height_ft=10.0, sides=2, layers=1, board_width_ft=4.0,
                board_length_ft=12.0, waste_pct=10.0, stud_spacing_in=16.0, include_framing=True, is_drywall=True,
                opening_width_ft=None, opening_height_ft=None, deduct_from_id=None, schedule_qty=None)
    return SimpleNamespace(**{**base, **values})


def _run(sheet_id, feet):
    return SimpleNamespace(classification_id="c", sheet_id=sheet_id, quantity=feet)


def test_each_wall_uses_the_height_of_the_floor_it_was_traced_on():
    rows = summarize([_condition()], [_run("f1", 100), _run("f2", 50)], {}, None, {"f1": 10, "f2": 12})["rows"][0]
    assert rows["wall_sqft"] == 100 * 10 + 50 * 12 and rows["heights_ft"] == [10, 12] and rows["height_ft"] is None
    assert rows["height_from_floor"] is True and rows["board_sqft"] == (1600) * 2


def test_a_floor_without_a_saved_height_falls_back_and_says_so():
    row = summarize([_condition(height_ft=9.0)], [_run("f1", 10)], {}, None, {"f1": None})["rows"][0]
    assert row["wall_sqft"] == 90 and row["height_ft"] == 9.0 and row["height_from_floor"] is False


def test_a_concrete_wall_is_measured_but_counts_no_board_or_studs():
    row = summarize([_condition(is_drywall=False)], [_run("f1", 20)], {}, None, {"f1": 10})["rows"][0]
    assert row["wall_sqft"] == 200 and row["board_applies"] is False
    assert (row["board_sqft"], row["board_sheets"], row["studs"], row["track_lf"]) == (0.0, 0, 0, 0.0)


# ---------------------------------------------------------------- the API


@pytest.fixture
def api():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    user = User(id="editor", org_id="org", email="estimator@example.com", password_hash="x", role="editor")
    with sessions() as db:
        db.add_all([Organization(id="org", name="Org"), user, Project(id="p", org_id="org", name="P"),
                    PlanFile(id="f", project_id="p", filename="f.pdf", path="f.pdf", status="ready", page_count=2)])
        db.commit()
        for index, height in enumerate((10.0, None)):
            db.add(Sheet(id=f"s{index}", project_id="p", file_id="f", page_index=index, number=f"A-10{index}",
                         image_path="i", thumb_path="t", width=100, height=100, dpi=72, pixels_per_foot=10.0,
                         scale_verified=True, wall_height_ft=height))
        entries = [{"tag": "2A", "file_id": "f", "sheet_id": "s0", "page_number": 1, "description": TWO_LAYER,
                    "category": "steel-stud drywall partition", "material": "GWB, METAL STUDS", "confidence": .8,
                    "requires_review": False, "legend_row": True},
                   {"tag": "7", "file_id": "f", "sheet_id": "s0", "page_number": 1, "description": CMU,
                    "category": "masonry (CMU) wall", "confidence": .8, "requires_review": False, "legend_row": True}]
        db.add(WallPage(sheet_id="s0", classification={"kind": "wall_schedule"}, wall_types=entries))
        db.commit()
    app = FastAPI()
    app.include_router(wall_takeoff.router)
    app.include_router(items.router)

    def session():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = session
    return TestClient(app), sessions


def _post(client, sheet, tag, points, color=None):
    return client.post(f"/sheets/{sheet}/wall-runs", json={"tag": tag, "color": color, "points": points})


def test_tracing_a_wall_records_its_length_area_and_materials_with_the_floor_height(api):
    client, _ = api
    reply = _post(client, "s0", "2A", [[0, 0], [100, 0], [100, 50]], "#e11d48")  # 100 px + 50 px at 10 px per foot = 15 ft
    assert reply.status_code == 201, reply.text
    body = reply.json()
    assert body["item"]["quantity"] == pytest.approx(15.0) and body["classification"]["color"] == "#e11d48"
    assert (body["classification"]["layers"], body["classification"]["sides"]) == (2, 2)
    row = body["takeoff"]["rows"][0]
    assert row["tag"] == "2A" and row["height_ft"] == 10.0 and row["wall_sqft"] == 150.0
    assert row["board_sqft"] == 600.0 and row["board_sheets"] > 0 and row["studs"] > 0
    assert row["runs"][0]["length_ft"] == 15.0 and row["runs"][0]["wall_sqft"] == 150.0


def test_a_wall_type_remembers_its_colour_and_totals_keep_adding_up(api):
    client, _ = api
    _post(client, "s0", "2A", [[0, 0], [100, 0]], "#16a34a")
    second = _post(client, "s0", "2A", [[0, 0], [0, 50]])  # no colour given: the remembered green is used
    assert second.json()["classification"]["color"] == "#16a34a"
    row = second.json()["takeoff"]["rows"][0]
    assert row["item_count"] == 2 and row["quantity"] == 15.0 and row["wall_sqft"] == 150.0
    listing = client.get("/sheets/s0/wall-takeoff").json()
    assert next(t for t in listing["tags"] if t["tag"] == "2A")["color"] == "#16a34a"
    assert next(t for t in listing["tags"] if t["tag"] == "7")["color"] is None
    assert len(listing["palette"]) == 12 and listing["totals"]["floor"]["board_sheets"] > 0


def test_a_concrete_wall_type_adds_length_and_area_but_no_board(api):
    client, _ = api
    row = _post(client, "s0", "7", [[0, 0], [200, 0]]).json()["takeoff"]["rows"][0]
    assert row["wall_sqft"] == 200.0 and row["board_applies"] is False and row["board_sheets"] == 0 and row["studs"] == 0


def test_the_floor_height_and_a_legend_tag_are_required(api):
    client, sessions = api
    # no height on this floor and none chosen for the wall: the estimator is asked to choose one
    assert _post(client, "s1", "2A", [[0, 0], [10, 0]]).status_code == 409
    assert "how high" in _post(client, "s1", "2A", [[0, 0], [10, 0]]).json()["detail"]
    # a height chosen for this wall is enough, even on a floor with no saved height
    chosen = client.post("/sheets/s1/wall-runs", json={"tag": "2A", "points": [[0, 0], [10, 0]], "height_ft": 8.0,
                                                       "height_label": "Floor to ceiling"})
    assert chosen.status_code == 201 and chosen.json()["item"]["evidence"]["height_ft"] == 8.0
    assert chosen.json()["takeoff"]["rows"][0]["runs"][0]["height_label"] == "Floor to ceiling"
    assert _post(client, "s0", "ZZ", [[0, 0], [10, 0]]).status_code == 400      # not in the legend
    assert _post(client, "s0", "2A", [[0, 0], [10, 0]], "green").status_code == 400
    assert _post(client, "s0", "2A", [[0, 0]]).status_code == 422               # one point is not a wall
    with sessions() as db:
        sheet = db.get(Sheet, "s0")
        sheet.scale_verified = False
        db.commit()
    assert "scale" in _post(client, "s0", "2A", [[0, 0], [10, 0]]).json()["detail"]


def test_changing_a_wall_types_colour_recolours_every_wall_of_that_type(api):
    client, _ = api
    _post(client, "s0", "2A", [[0, 0], [100, 0]], "#16a34a")
    assert client.patch("/projects/p/wall-tags/7/color", json={"color": "#2563eb"}).status_code == 404
    changed = client.patch("/projects/p/wall-tags/2A/color", json={"color": "#9333ea"})
    assert changed.status_code == 200 and changed.json()["color"] == "#9333ea"
    assert client.get("/sheets/s0/wall-takeoff").json()["rows"][0]["color"] == "#9333ea"


# ---------------------------------------------------------------- materials per side, chosen by the estimator


def test_each_side_counts_its_own_layers_and_material():
    build = {"sides": [{"name": "Side A", "material": "5/8\" Type X GWB", "layers": 2},
                       {"name": "Side B", "material": "1/2\" cement board", "layers": 1}],
             "framing": {"include": True, "spacing_in": 24}}
    row = summarize([_condition(build=build)], [_run("f1", 100)], {}, None, {"f1": 10})["rows"][0]
    assert row["wall_sqft"] == 1000 and row["board_sqft"] == 3000          # 2 layers on one side + 1 on the other
    assert row["sides_detail"] == [{"side": "Side A", "material": "5/8\" Type X GWB", "layers": 2, "sqft": 2000.0},
                                   {"side": "Side B", "material": "1/2\" cement board", "layers": 1, "sqft": 1000.0}]
    assert row["studs"] == 51 and row["track_lf"] == 200                   # one stud every 24 in, plus the closing stud


def test_a_wall_with_its_own_build_overrides_its_wall_type():
    own = SimpleNamespace(classification_id="c", sheet_id="f1", quantity=50,
                          evidence={"build": {"sides": [{"name": "Side A", "material": None, "layers": 1}],
                                              "framing": {"include": False, "spacing_in": 16}}})
    row = summarize([_condition()], [_run("f1", 50), own], {}, None, {"f1": 10})["rows"][0]
    assert row["board_sqft"] == 500 * 2 + 500 * 1        # the type's 1 layer on 2 sides, plus the one-sided wall
    assert row["studs"] == 39 and row["track_lf"] == 100  # only the first wall is framed: 50 ft / 16 in + the closing stud


def test_a_build_with_no_layers_on_either_side_means_no_board_even_on_a_drywall_type():
    none = {"sides": [{"name": "Side A", "material": None, "layers": 0}, {"name": "Side B", "material": None, "layers": 0}],
            "framing": {"include": False, "spacing_in": 16}}
    row = summarize([_condition(build=none)], [_run("f1", 20)], {}, None, {"f1": 10})["rows"][0]
    assert row["board_sqft"] == 0 and row["board_applies"] is False and row["wall_sqft"] == 200


def test_a_build_on_a_concrete_wall_type_adds_board_for_the_layers_the_estimator_chose():
    build = {"sides": [{"name": "Side A", "material": "5/8\" GWB", "layers": 1}], "framing": {"include": True, "spacing_in": 16}}
    row = summarize([_condition(is_drywall=False, build=build)], [_run("f1", 20)], {}, None, {"f1": 10})["rows"][0]
    assert row["board_applies"] is True and row["board_sqft"] == 200


SIDES = [{"name": "Side A", "material": "5/8\" Type X GWB", "layers": 2}, {"name": "Side B", "material": None, "layers": 1}]


def _traced(client, sheet="s0", tag="2A", points=None):
    return _post(client, sheet, tag, points or [[0, 0], [100, 0]], "#16a34a").json()["item"]["id"]


def test_the_materials_set_for_a_wall_type_apply_to_every_wall_of_that_type(api):
    client, _ = api
    first, second = _traced(client), _traced(client, points=[[0, 0], [0, 100]])
    reply = client.put(f"/items/{first}/wall-build", json={"sides": SIDES, "include_framing": True,
                                                        "stud_spacing_in": 24, "scope": "type"})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["classification"]["build"]["sides"][0]["material"] == "5/8\" Type X GWB"
    assert (body["classification"]["layers"], body["classification"]["sides"], body["classification"]["is_drywall"]) == (2, 2, True)
    row = body["takeoff"]["rows"][0]
    assert row["item_count"] == 2 and row["wall_sqft"] == 200 and row["board_sqft"] == 600  # 20 ft x 10 ft, 3 layers in all
    assert [d["layers"] for d in row["sides_detail"]] == [2, 1] and row["sides_detail"][0]["material"] == "5/8\" Type X GWB"
    assert second in [run["id"] for run in row["runs"]]


def test_materials_set_for_one_wall_only_leave_the_wall_type_alone(api):
    client, _ = api
    first, second = _traced(client), _traced(client, points=[[0, 0], [0, 100]])
    client.put(f"/items/{first}/wall-build", json={"sides": SIDES, "scope": "type"})
    only = client.put(f"/items/{second}/wall-build", json={"sides": [{"name": "Side A", "material": "cement board", "layers": 1}],
                                                           "scope": "run"}).json()
    assert only["classification"]["build"]["sides"][0]["layers"] == 2            # the type keeps its own choice
    row = only["takeoff"]["rows"][0]
    assert any(run["own_build"] for run in row["runs"]) and {d["material"] for d in row["sides_detail"]} >= {"cement board"}
    back = client.put(f"/items/{second}/wall-build", json={"sides": SIDES, "scope": "type"}).json()["takeoff"]["rows"][0]
    assert not any(run["own_build"] for run in back["runs"])                      # saved for the type: the own choice is cleared


def test_sixth_wall_material_change_defaults_to_this_run_and_counts_a_separate_group(api):
    client, session = api
    ids = [_traced(client, tag="2A") for _ in range(6)]
    reply = client.put(f"/items/{ids[-1]}/wall-build", json={
        "sides": [{"name": "Side A", "material": "Moisture resistant GWB", "layers": 1},
                  {"name": "Side B", "material": "Moisture resistant GWB", "layers": 1}],
    })
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["classification"]["build"] is None
    assert body["classification"]["color"] == "#16a34a"
    groups = body["takeoff"]["rows"][0]["material_variants"]
    assert sorted(g["item_count"] for g in groups) == [1, 5]
    assert next(g for g in groups if g["item_count"] == 1)["faces"][0]["material"] == "Moisture resistant GWB"
    with session() as db:
        assert all(not (db.get(TakeoffItem, item_id).evidence or {}).get("build") for item_id in ids[:-1])
    # Reopening the takeoff reads the saved override and the same group counts.
    assert client.get("/sheets/s0/wall-takeoff").json()["rows"][0]["material_variants"] == groups


def test_different_boards_of_the_same_size_are_purchased_separately():
    from app.services.takeoff.materials import sheet_groups

    groups = sheet_groups(_condition(), [
        {"material": "Type X GWB", "sqft": 20},
        {"material": "Moisture resistant GWB", "sqft": 20},
        {"material": " type x   gwb ", "sqft": 5},
    ], {})
    assert len(groups) == 2
    assert sorted(g["sqft"] for g in groups) == [20, 25]


def test_a_wall_type_the_legend_does_not_have_can_be_added_by_the_estimator(api):
    client, _ = api
    assert _post(client, "s0", "XW", [[0, 0], [10, 0]]).status_code == 400
    reply = client.post("/sheets/s0/wall-runs", json={"tag": "XW", "color": "#ea580c", "points": [[0, 0], [100, 0]],
                                                      "custom": {"description": "Client's glass partition"}})
    assert reply.status_code == 201, reply.text
    assert reply.json()["classification"]["source"] == "manual" and reply.json()["classification"]["is_drywall"] is None
    tags = client.get("/sheets/s0/wall-takeoff").json()["tags"]
    mine = next(t for t in tags if t["tag"] == "XW")
    assert mine["custom"] is True and mine["color"] == "#ea580c" and mine["description"] == "Client's glass partition"
    assert next(t for t in tags if t["tag"] == "2A")["custom"] is False
    again = _post(client, "s0", "XW", [[0, 0], [50, 0]])                           # a later wall of it needs no description
    assert again.status_code == 201 and again.json()["takeoff"]["rows"][0]["item_count"] == 2


def test_the_build_needs_a_traced_wall_and_sensible_numbers(api):
    client, _ = api
    assert client.put("/items/nope/wall-build", json={"sides": SIDES}).status_code == 404
    item = _traced(client)
    assert client.put(f"/items/{item}/wall-build", json={"sides": []}).status_code == 422
    assert client.put(f"/items/{item}/wall-build", json={"sides": [{"layers": 9}]}).status_code == 422
    assert client.put(f"/items/{item}/wall-build", json={"sides": SIDES, "stud_spacing_in": 0}).status_code == 422


def test_a_double_traced_wall_gives_each_face_its_own_material_without_counting_the_wall_twice(api):
    client, _ = api
    item = _traced(client)
    client.put(f"/items/{item}/wall-build", json={"sides": SIDES, "scope": "type"})
    reply = client.post(f"/items/{item}/double-trace")
    assert reply.status_code == 201, reply.text
    body = reply.json()
    twin = body["twin"]["id"]
    assert body["item"]["evidence"]["face"] == "A" and body["twin"]["evidence"]["face"] == "B"
    row = body["takeoff"]["rows"][0]
    assert row["item_count"] == 1 and row["quantity"] == 10 and row["wall_sqft"] == 100  # the wall is counted once
    assert row["board_sqft"] == 300 and row["studs"] == body["takeoff"]["rows"][0]["studs"] > 0
    assert [run["id"] for run in row["runs"]] == [item] and row["runs"][0]["double"] is True
    run = row["runs"][0]                                   # the run lists each face with its own board, for the side panel
    assert run["twin_id"] == twin and [d["side"] for d in run["sides_detail"]] == ["Side A", "Side B"]
    assert run["board_sqft"] == 300 and run["studs"] == row["studs"]
    assert client.post(f"/items/{item}/double-trace").status_code == 409

    # each face is set on its own; the other face stays as it is
    client.put(f"/items/{item}/wall-build", json={"sides": [{"name": "Side A", "material": "Type X", "layers": 1}]}).json()
    b = client.put(f"/items/{twin}/wall-build", json={"sides": [{"name": "Side A", "material": "ignored", "layers": 3},
                                                                {"name": "Side B", "material": "cement board", "layers": 2}]}).json()
    detail = {d["side"]: d for d in b["takeoff"]["rows"][0]["sides_detail"]}
    assert detail["Side A"]["material"] == "Type X" and detail["Side A"]["layers"] == 1 and detail["Side A"]["sqft"] == 100
    assert detail["Side B"]["material"] == "cement board" and detail["Side B"]["layers"] == 2 and detail["Side B"]["sqft"] == 200
    assert b["takeoff"]["rows"][0]["board_sqft"] == 300 and b["takeoff"]["rows"][0]["item_count"] == 1

    back = client.delete(f"/items/{twin}/double-trace")
    assert back.status_code == 200 and back.json()["removed"] == twin
    again = back.json()["takeoff"]["rows"][0]
    assert again["board_sqft"] == 300 and again["item_count"] == 1 and not again["runs"][0]["double"]
    assert client.delete(f"/items/{item}/double-trace").status_code == 409


def test_the_assistant_is_given_the_traced_walls_with_every_number_already_counted(api):
    from app.services.ai.assistant_traced import traced_evidence

    client, sessions = api
    with sessions() as db:
        assert traced_evidence(db, "p", "which wall types are defined") is None            # nothing traced, not a tracing question
        said = traced_evidence(db, "p", "how many walls are traced")
        assert said and "No wall has been traced yet" in said["text"] and "10 ft" in said["text"]
    item = _traced(client)
    client.put(f"/items/{item}/wall-build", json={"sides": SIDES, "scope": "run"})
    client.post(f"/items/{item}/double-trace")
    with sessions() as db:
        block = traced_evidence(db, "p", "length of 2A walls")
    text = block["text"]
    assert block["kind"] == "traced_walls" and block["front"] is True and block["sheet_id"] == "s0"
    assert "Wall type 2A: 1 traced run, 10 ft in all, 100 sq ft of wall" in text and "Wall heights: 10 ft on 1 run." in text
    assert "A-100: 1 run, 10 ft" in text
    # Side B was saved with no material: it takes the board the 2A legend prints, it is never "not chosen".
    assert '5/8" Type X GWB, 2 layers, 200 sq ft of board' in text and '5/8" Type X GWB, 1 layer, 100 sq ft of board' in text
    assert "material not chosen" not in text
    assert "double-traced" in text and "Doors and windows are not deducted" in text


def test_a_pasted_wall_keeps_its_wall_type_and_materials_and_counts_on_its_own(api):
    client, _ = api
    item = _traced(client)
    client.put(f"/items/{item}/wall-build", json={"sides": SIDES, "scope": "run"})
    copy = client.post(f"/items/{item}/duplicate", json={"dx": 30, "dy": 20})
    assert copy.status_code == 201, copy.text
    body = copy.json()
    assert body["id"] != item and body["classification_id"] and body["quantity"] == 10
    assert body["points"] == [[30, 20], [130, 20]] and body["evidence"]["build"]["sides"][0]["layers"] == 2
    row = client.get("/sheets/s0/wall-takeoff").json()["rows"][0]
    assert row["item_count"] == 2 and row["quantity"] == 20
    other = client.post(f"/items/{item}/duplicate", json={"sheet_id": "s1"})        # another floor of the project
    assert other.status_code == 201 and other.json()["sheet_id"] == "s1"
    assert client.post("/items/nope/duplicate", json={}).status_code == 404


def test_a_side_with_no_chosen_material_shows_the_board_the_legend_prints():
    from app.services.takeoff.materials import legend_material

    assert legend_material(TWO_LAYER) == '5/8" Type X GWB'
    assert legend_material('1/2" CEMENT BOARD ON ONE SIDE') == '1/2" cement board'
    assert legend_material("3 HOUR RATED REINFORCED CONCRETE WALL") is None
    row = summarize([_condition(notes=TWO_LAYER)], [_run("f1", 10)], {}, None, {"f1": 10})["rows"][0]
    assert {d["material"] for d in row["sides_detail"]} == {'5/8" Type X GWB'}


# ---------------------------------------------------------------- one-sided, two-sided, double sided

ONE_SIDED = '5/8" TYPE X GWB ON EXTERIOR SIDE ONLY OF 3 5/8" METAL STUDS @ 16" O.C.'
SAME_BOTH = '1 HOUR RATED PARTITION: 5/8" TYPE X GYP. BD. EA. SIDE OF 3 5/8" METAL STUDS @ 16" O.C.'
DIFFERENT = '5/8" TYPE X GWB ON ONE SIDE, 1/2" CEMENT BOARD ON OTHER SIDE OF 3 5/8" METAL STUDS'


def _add_legend_rows(sessions):
    with sessions() as db:
        page = db.get(WallPage, "s0")
        extra = [{"tag": tag, "file_id": "f", "sheet_id": "s0", "page_number": 1, "description": text,
                  "category": "steel-stud drywall partition", "material": "GWB, METAL STUDS", "confidence": .8,
                  "requires_review": False, "legend_row": True}
                 for tag, text in (("1S", ONE_SIDED), ("3B", SAME_BOTH), ("4D", DIFFERENT))]
        page.wall_types = [*page.wall_types, *extra]
        db.commit()


def test_the_legend_decides_one_sided_two_sided_and_double_sided():
    one, same, different = (wall_runs.describe_faces(t) for t in (ONE_SIDED, SAME_BOTH, DIFFERENT))
    assert one["kind"] == "one_side" and wall_runs.condition_defaults({"description": ONE_SIDED})["sides"] == 1
    assert same["kind"] == "same_both" and wall_runs.condition_defaults({"description": SAME_BOTH})["sides"] == 2
    assert different["kind"] == "different" and [f["material"] for f in different["faces"]] == [
        '5/8" Type X GWB', '1/2" cement board']
    # A legend that names no side keeps the usual partition: board on both faces.
    assert wall_runs.describe_faces('5/8" GWB, 3 5/8" STUDS @ 16" O.C.')["kind"] == "unknown"
    assert wall_runs.condition_defaults({"description": '5/8" GWB, 3 5/8" STUDS'})["sides"] == 2


def test_a_one_sided_wall_counts_one_face_and_is_never_flagged_double_sided(api):
    client, sessions = api
    _add_legend_rows(sessions)
    body = _post(client, "s0", "1S", [[0, 0], [100, 0]]).json()      # 10 ft x 10 ft floor height
    row = body["takeoff"]["rows"][0]
    assert body["classification"]["sides"] == 1
    assert row["wall_sqft"] == 100 and row["board_sqft"] == 100       # one face only, not 200
    assert [d["side"] for d in row["sides_detail"]] == ["Side A"] and row["sides_detail"][0]["material"] == '5/8" Type X GWB'
    run = row["runs"][0]
    assert run["needs_double"] is False and run["needs_material"] is False
    assert row["legend_sides"].startswith("One-sided")


def test_the_same_board_on_both_faces_counts_two_faces_with_no_double_sided_signal(api):
    client, sessions = api
    _add_legend_rows(sessions)
    row = _post(client, "s0", "3B", [[0, 0], [100, 0]]).json()["takeoff"]["rows"][0]
    assert row["board_sqft"] == 200 and row["runs"][0]["needs_double"] is False
    assert {d["material"] for d in row["sides_detail"]} == {'5/8" Type X GWB'} and len(row["sides_detail"]) == 2


def test_different_boards_raise_the_signal_and_double_trace_counts_the_same_board(api):
    client, sessions = api
    _add_legend_rows(sessions)
    body = _post(client, "s0", "4D", [[0, 0], [100, 0]]).json()
    row = body["takeoff"]["rows"][0]
    single = row["board_sqft"]
    assert single == 200 and row["runs"][0]["needs_double"] is True and row["runs"][0]["needs_material"] is False
    assert {d["material"] for d in row["sides_detail"]} == {'5/8" Type X GWB', '1/2" cement board'}

    doubled = client.post(f"/items/{body['item']['id']}/double-trace").json()["takeoff"]["rows"][0]
    # One trace or two: the same wall gives exactly the same board, length, area and studs.
    assert (doubled["board_sqft"], doubled["quantity"], doubled["wall_sqft"], doubled["studs"]) == (
        single, row["quantity"], row["wall_sqft"], row["studs"])
    assert doubled["runs"][0]["needs_double"] is False and doubled["runs"][0]["double"] is True
    assert {(d["side"], d["material"]) for d in doubled["sides_detail"]} == {
        ("Side A", '5/8" Type X GWB'), ("Side B", '1/2" cement board')}


# ---- one trace or two, the same wall type takes the same board ----

L_WALL = [[0, 0], [100, 0], [100, 100]]  # a corner: the offset second trace is not exactly as long as the first
COUNTED = ("quantity", "wall_sqft", "board_sqft", "board_sheets", "studs", "track_lf", "board_applies")


@pytest.mark.parametrize("tag", ["1S", "2A", "3B", "4D", "7"])
def test_one_trace_or_two_gives_the_same_board_and_studs_for_every_wall_type(api, tag):
    client, sessions = api
    _add_legend_rows(sessions)
    body = _post(client, "s0", tag, [[0, 0], [100, 0]]).json()
    single = {k: body["takeoff"]["rows"][0][k] for k in COUNTED}
    doubled = client.post(f"/items/{body['item']['id']}/double-trace").json()["takeoff"]["rows"][0]
    assert {k: doubled[k] for k in COUNTED} == single
    back = client.delete(f"/items/{body['item']['id']}/double-trace").json()["takeoff"]["rows"][0]
    assert {k: back[k] for k in COUNTED} == single


def test_a_one_faced_type_double_traced_is_boarded_on_side_a_only(api):
    client, sessions = api
    _add_legend_rows(sessions)
    item = _post(client, "s0", "1S", [[0, 0], [100, 0]]).json()["item"]["id"]
    row = client.post(f"/items/{item}/double-trace").json()["takeoff"]["rows"][0]
    expected = [{"side": "Side A", "material": '5/8" Type X GWB', "layers": 1, "sqft": 100.0}]
    assert row["board_sqft"] == 100 and row["sides_detail"] == expected
    assert row["runs"][0]["sides_detail"] == expected and row["runs"][0]["needs_material"] is False


def test_a_face_saved_without_a_material_still_counts_that_face_only(api):
    client, sessions = api
    _add_legend_rows(sessions)
    item = _post(client, "s0", "3B", [[0, 0], [100, 0]]).json()["item"]["id"]
    client.post(f"/items/{item}/double-trace")
    row = client.put(f"/items/{item}/wall-build",
                     json={"sides": [{"name": "Side A", "material": None, "layers": 1}]}).json()["takeoff"]["rows"][0]
    assert row["board_sqft"] == 200                                    # still one face each, never three
    assert sorted(d["side"] for d in row["sides_detail"]) == ["Side A", "Side B"]


def test_a_double_traced_wall_with_board_on_side_b_only_keeps_its_studs(api):
    client, sessions = api
    _add_legend_rows(sessions)
    item = _post(client, "s0", "3B", [[0, 0], [100, 0]]).json()["item"]["id"]
    single = client.put(f"/items/{item}/wall-build", json={"sides": [
        {"name": "Side A", "layers": 0}, {"name": "Side B", "material": "cement board", "layers": 1}],
        "scope": "run"}).json()["takeoff"]["rows"][0]
    row = client.post(f"/items/{item}/double-trace").json()["takeoff"]["rows"][0]
    assert {k: row[k] for k in COUNTED} == {k: single[k] for k in COUNTED}
    assert row["board_sqft"] == 100 and row["studs"] > 0 and [d["side"] for d in row["sides_detail"]] == ["Side B"]


def test_the_second_face_takes_the_length_of_the_wall_not_of_its_offset_line(api):
    """The second trace is drawn a little way off, so after a corner its own line is not as long as the wall: when the
    scale is set again both faces must still use the wall's length."""
    client, sessions = api
    _add_legend_rows(sessions)
    body = _post(client, "s0", "3B", L_WALL).json()
    twin = client.post(f"/items/{body['item']['id']}/double-trace").json()["twin"]["id"]
    with sessions() as db:
        second = db.get(TakeoffItem, twin)
        second.quantity = compute_quantity("linear", second.points, 10.0)  # what a scale change does to every item
        assert second.quantity != pytest.approx(20.0)
        db.commit()
    row = client.get("/sheets/s0/wall-takeoff").json()["rows"][0]
    assert row["board_sqft"] == body["takeoff"]["rows"][0]["board_sqft"] == 400
    assert {d["sqft"] for d in row["sides_detail"]} == {200.0}


def _item(sessions, item_id):
    with sessions() as db:
        return db.get(TakeoffItem, item_id)


def test_undoing_a_double_trace_leaves_the_wall_as_it_was_and_redo_brings_back_the_same_second_face(api):
    client, sessions = api
    item = _traced(client)
    twin = client.post(f"/items/{item}/double-trace").json()["twin"]["id"]
    assert client.delete(f"/items/{item}/double-trace").json()["removed"] == twin
    assert "build" not in _item(sessions, item).evidence            # still follows its wall type, as before
    again = client.post(f"/items/{item}/double-trace", json={"twin_id": twin})
    assert again.status_code == 201, again.text
    assert again.json()["twin"]["id"] == twin and _item(sessions, twin).deleted_at is None
    assert again.json()["takeoff"]["rows"][0]["board_sqft"] == 400
    assert client.post(f"/items/{item}/double-trace", json={"twin_id": twin}).status_code == 409


def test_undoing_back_to_one_trace_gives_each_face_its_own_choice_again(api):
    client, _ = api
    item = _traced(client)
    twin = client.post(f"/items/{item}/double-trace").json()["twin"]["id"]
    client.put(f"/items/{item}/wall-build", json={"sides": [{"material": "Type X", "layers": 1}]})
    before = client.put(f"/items/{twin}/wall-build", json={"sides": [
        {"layers": 0}, {"material": "cement board", "layers": 2}]}).json()["takeoff"]["rows"][0]
    one = client.delete(f"/items/{item}/double-trace").json()["takeoff"]["rows"][0]
    assert one["board_sqft"] == before["board_sqft"] == 300
    two = client.post(f"/items/{item}/double-trace", json={"twin_id": twin}).json()["takeoff"]["rows"][0]
    assert two["sides_detail"] == before["sides_detail"] and two["board_sqft"] == 300


def test_only_a_removed_second_face_of_the_same_wall_can_be_brought_back(api):
    client, _ = api
    first, second = _traced(client), _traced(client, points=[[0, 0], [0, 100]])
    twin = client.post(f"/items/{first}/double-trace").json()["twin"]["id"]
    assert client.post(f"/items/{second}/double-trace", json={"twin_id": twin}).status_code == 409
    client.delete(f"/items/{first}/double-trace")
    for other in (second, "nope"):
        assert client.post(f"/items/{first}/double-trace", json={"twin_id": other}).status_code == 409
    assert client.post(f"/items/{second}/double-trace", json={"twin_id": twin}).status_code == 409


def test_the_tag_list_says_what_each_legend_puts_on_each_side(api):
    client, sessions = api
    _add_legend_rows(sessions)
    tags = {t["tag"]: t["sides"]["kind"] for t in client.get("/sheets/s0/wall-takeoff").json()["tags"]}
    assert tags["1S"] == "one_side" and tags["3B"] == "same_both" and tags["4D"] == "different"
    assert tags["2A"] == "same_both"


def test_real_legend_wording_alternatives_base_layers_and_sides_in_other_sentences():
    """Wording seen on a real plan set: bathroom alternatives, "base layer" pointers, a side named before the board,
    a side that belongs to the sheathing sentence, and a hatch label beside a concrete row."""
    chase = ('PLUMBING CHASE WALL. ONE LAYER OF 5/8" TYPE \'X\' GWB ON EACH SIDE OF A DOUBLE ROW OF 1 5/8" METAL STUDS '
             'SPACED 24" O.C. ANOTHER ONE LAYER OF 5/8" TYPE \'X\' GWB ON TOP OF THE BASE LAYER OF 5/8" GWB ON DRY SIDE '
             'OF THE DOUBLE ROW METAL STUDS. ONE LAYER OF 1/2" CEMENT BOARD ON TOP OF THE BASE LAYER OF 5/8" GWB ON WET SIDE.')
    exterior = ('STEEL FRAMED EXTERIOR WALL w/ 6" METAL STUDS @ 16" O.C. TWO LAYERS OF 5/8" TYPE \'X\' GWB ON INTERIOR SIDE '
                'FOR DRY WALL OR ONE LAYER OF 1/2" CEMENT BOARD ON TOP OF THE BASE LAYER OF 5/8" TYPE \'X\' GWB FOR WET WALL. '
                '1/2" SHEATHING w/ WATERPROOFING MEMBRANE ON TOP ON EXTERIOR SIDE.')
    furred = ('3 HOUR RATED REINFORCED CONCRETE WALL. 7/8" FURRING CHANNEL @ MAX. 24" O.C. ON KITCHENETTE SIDE OF '
              'CONCRETE WALL w/ ONE LAYER OF 5/8" TYPE \'X\' GWB.')
    partition = ('PARTITION w/ TWO LAYERS OF 5/8" TYPE \'X\' GWB ON EACH SIDE OF 3 5/8" METAL STUDS FOR DRY WALL OR ONE '
                 'LAYER OF 1/2" CEMENT BOARD ON TOP OF THE BASE LAYER OF 5/8" GWB FOR WET WALL IN BATHROOM.')
    labelled_cmu = '5/8" TYPE "X" GWB 3 HOUR RATED CMU WALL. 8" CMU BLOCKS WALL.'

    faces = wall_runs.describe_faces(chase)
    assert faces["kind"] == "different" and [(f["material"], f["layers"]) for f in faces["faces"]] == [
        ('5/8" Type X GWB', 2), ('5/8" Type X GWB + 1/2" cement board', 2)]
    assert wall_runs.describe_faces(exterior)["kind"] == "one_side"            # the exterior side is sheathing
    assert wall_runs.describe_faces(exterior)["faces"] == [{"material": '5/8" Type X GWB', "layers": 2}]
    assert wall_runs.describe_faces(furred)["kind"] == "one_side"              # the side is named before the board
    assert wall_runs.condition_defaults({"description": furred})["is_drywall"] is True
    assert wall_runs.describe_faces(partition)["faces"] == [{"material": '5/8" Type X GWB', "layers": 2}] * 2
    cmu = wall_runs.condition_defaults({"description": labelled_cmu})
    assert cmu["is_drywall"] is False                                          # the label is not board on the CMU wall


def test_a_chase_wall_with_one_board_is_one_sided_and_a_blank_save_never_hides_the_legend_material():
    chase = ('PLUMBING CHASE BY 2 HOUR RATED PARTITION. REFER TO WALL TYPE #2a FOR DETAILS. 1 5/8" METAL STUDS SPACED '
             '24" O.C. WITHIN 6" OF PIPE SPACE FROM 2 HOUR RATED PARTITION w/ ONE LAYER OF 1/2" CEMENT BOARD ON TOP.')
    assert wall_runs.describe_faces(chase)["faces"] == [{"material": '1/2" cement board', "layers": 1}]
    from app.services.takeoff.materials import build_of

    blank = {"sides": [{"name": "Side A", "material": None, "layers": 1}, {"name": "Side B", "material": None, "layers": 1}],
             "framing": {"include": True, "spacing_in": 16}}
    c = _condition(notes=chase, sides=1, build=blank)
    sides = build_of(None, c)["sides"]
    assert sides[0] == {"name": "Side A", "material": '1/2" cement board', "layers": 1} and len(sides) == 1


# ---- a wall type made from an earlier, poorer reading of the legend ----

def _legend_condition(**changes):
    values = dict(tag="A3", name='A3 - A3 3 5/8" METAL STUD W/ (1) LAYER TYPE X', notes='A3 3 5/8" METAL STUD W/ (1) LAYER TYPE X',
                  source="ai", build=None, layers=1, sides=2, include_framing=True, is_drywall=None, drywall_proof={"source": "wall legend"})
    values.update(changes)
    return SimpleNamespace(**values)


A3_FULL = 'A3 3 5/8" METAL STUD W/ (1) LAYER TYPE X ABUSE, MOLD AND MOISTURE RESISTANT GYPSUM BOARD'


def test_a_wall_type_made_from_a_short_reading_takes_the_fuller_legend_text():
    """A3 was created when its legend was read as one line (no board named); the legend is now read in full."""
    condition = _legend_condition()
    wall_runs.refresh_from_legend(condition, {"tag": "A3", "description": A3_FULL}, A3_FULL)
    assert condition.notes == A3_FULL and condition.name.startswith("A3 - A3 3 5/8") and "MOLD AND MOISTURE" in condition.name
    assert condition.is_drywall is True and condition.layers == 1


def test_what_the_estimator_chose_is_never_refreshed():
    new = {"tag": "A3", "description": A3_FULL}
    own_build = _legend_condition(build={"sides": [{"material": '1/2" GWB', "layers": 1}]})
    wall_runs.refresh_from_legend(own_build, new, A3_FULL)
    assert own_build.notes.startswith('A3 3 5/8" METAL STUD W/ (1) LAYER TYPE X') and "GYPSUM" not in own_build.notes
    by_hand = _legend_condition(source="manual")
    wall_runs.refresh_from_legend(by_hand, new, A3_FULL)
    assert "GYPSUM" not in by_hand.notes
    decided = _legend_condition(drywall_proof={"source": "estimator"})
    wall_runs.refresh_from_legend(decided, new, A3_FULL)
    assert decided.is_drywall is None and "GYPSUM" not in decided.notes
    unchanged = _legend_condition(notes=A3_FULL)
    wall_runs.refresh_from_legend(unchanged, new, A3_FULL)
    assert unchanged.drywall_proof == {"source": "wall legend"}  # nothing changed, nothing rewritten


def test_the_material_popup_is_offered_only_the_boards_and_studs_this_pdf_prints(api):
    client, _ = api
    body = client.get("/projects/p/material-options").json()
    assert body["boards"] == ['5/8" Type X GWB']                 # the catalog's own board, first
    assert body["studs"] == ['3 5/8" metal studs']
    assert body["layers"] == [2]
    assert "standard_boards" not in body                          # no built-in list: only what this PDF prints
    assert client.get("/projects/nope/material-options").status_code == 404


# ---------------------------------------------------------------- a tag two sheets define differently

def test_a_wall_keeps_its_own_sheets_legend_when_another_sheet_defines_the_tag_differently():
    from app.services.ai import wall_workflow

    here = {"tag": "A1", "description": TWO_LAYER, "material": "5/8\" TYPE X GWB, METAL STUDS", "sheet_id": "s1",
            "other_definitions": [{"sheet_id": "s2", "description": "1/2\" GWB ONE SIDE"}], "own_sheet": True}
    there = {"tag": "A1", "description": "(1) LAYER OF 1/2\" GWB ON ONE SIDE OF 3 5/8\" METAL STUDS", "material": "1/2\" GWB"}
    assert wall_workflow._differs(here, there) and not wall_workflow._differs(here, {**here, "sheet_id": "s9"})
    legend = wall_runs.run_legend(here)
    assert legend["sides"] == 2 and legend["own_sheet"] and wall_runs.run_legend({**here, "other_definitions": []}) is None
    # The wall type holds the other sheet's definition; the wall counts with the one it was traced under.
    condition = _condition(notes=there["description"], sides=1)
    wall = SimpleNamespace(id="w", classification_id="c", sheet_id="s1", quantity=10, evidence={"legend": legend})
    row = summarize([condition], [wall], {}, None, {"s1": 10})["rows"][0]
    assert row["board_sqft"] == 10 * 10 * 4  # two faces of two layers
    other = SimpleNamespace(id="x", classification_id="c", sheet_id="s2", quantity=10, evidence={})
    assert summarize([condition], [other], {}, None, {"s2": 10})["rows"][0]["board_sqft"] == 100


def test_a_legend_read_later_fills_a_wall_type_that_has_no_description():
    condition = SimpleNamespace(source="manual", build=None, drywall_proof=None, notes="", tag="A1", name="A1", layers=1,
                                sides=2, include_framing=True, is_drywall=None)
    wall_runs.refresh_from_legend(condition, {"tag": "A1", "description": TWO_LAYER}, TWO_LAYER)
    assert condition.notes == TWO_LAYER[:2000] and condition.layers == 2 and condition.is_drywall is True
    # A description someone saved is not replaced by a sheet that defines the tag differently.
    kept = SimpleNamespace(source="ai", build=None, drywall_proof={"source": "wall legend"}, notes="OLD", tag="A1",
                           name="A1", layers=1, sides=2, include_framing=True, is_drywall=True)
    wall_runs.refresh_from_legend(kept, {"tag": "A1", "other_definitions": [{"sheet_id": "s2"}]}, TWO_LAYER)
    assert kept.notes == "OLD"


# ---------------------------------------------------------------- what an estimator would decide when the legend is silent

def test_cement_board_is_bought_in_its_own_sheet_and_is_not_taped():
    from types import SimpleNamespace
    from app.services.takeoff.materials import _NOT_TAPED, sheet_groups
    c = SimpleNamespace(board_width_ft=4.0, board_length_ft=12.0)
    detail = [{"side": "Side A", "material": "5/8\" cement board", "layers": 1, "sqft": 135.0},
              {"side": "Side B", "material": "5/8\" Type X GWB", "layers": 1, "sqft": 96.0}]
    groups = {g["size"]: g["sqft"] for g in sheet_groups(c, detail, {})}
    assert groups == {"3x5": 135.0, "4x12": 96.0}
    assert _NOT_TAPED.search("5/8\" cement board") and not _NOT_TAPED.search("5/8\" Type X GWB")


def test_a_sure_decision_stands_in_for_sides_the_legend_does_not_print():
    from types import SimpleNamespace
    from app.services.takeoff.materials import build_of
    text = "A9 METAL STUD W/ (1) LAYER GYPSUM BOARD"
    decision = {"faces": [{"material": "5/8\" GWB", "layers": 1}], "confidence": 0.8, "for": text}
    c = SimpleNamespace(notes=text, build=None, layers=1, sides=2, include_framing=True, stud_spacing_in=16,
                        drywall_proof={"decision": decision})
    sides = build_of(SimpleNamespace(evidence={}), c)["sides"]
    assert [(s["material"], s["layers"]) for s in sides] == [("5/8\" GWB", 1), (None, 0)]
    c.drywall_proof = {"decision": {**decision, "confidence": 0.4}}   # not sure: the old reading and the question stay
    assert build_of(SimpleNamespace(evidence={}), c)["sides"][1]["layers"] == 1
