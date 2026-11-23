"""The estimator traces a wall and names its legend type; the app keeps the length, area and materials."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import Organization, PlanFile, Project, Sheet, User, WallPage
from app.routers import items, wall_takeoff
from app.services.takeoff import wall_runs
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
    assert _post(client, "s1", "2A", [[0, 0], [10, 0]]).status_code == 409      # no height saved on this floor
    assert "wall height" in _post(client, "s1", "2A", [[0, 0], [10, 0]]).json()["detail"]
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
    reply = client.put(f"/items/{first}/wall-build", json={"sides": SIDES, "include_framing": True, "stud_spacing_in": 24})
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
    a = client.put(f"/items/{item}/wall-build", json={"sides": [{"name": "Side A", "material": "Type X", "layers": 1}]}).json()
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
    assert "Wall type 2A: 1 traced run, 10 ft in all, 100 sq ft of wall at a wall height of 10 ft." in text
    assert "A-100: 1 run, 10 ft" in text
    assert '5/8" Type X GWB, 2 layers, 200 sq ft of board' in text and "board (material not chosen), 1 layer, 100 sq ft of board" in text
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
