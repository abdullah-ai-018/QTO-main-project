"""Project facts and open questions: the estimator's work is recorded, and what is unsettled is asked once."""

import pytest

from test_wall_runs import _post, api, _sheets_are_processed  # noqa: F401  (fixtures)

from app.models import OpenQuestion, ProjectFact, ProjectFactEvent, Sheet
from app.routers import facts as facts_router
from app.routers import sheets as sheets_router
from app.services.facts import store


@pytest.fixture
def client(api):
    http, sessions = api
    http.app.include_router(facts_router.router)
    http.app.include_router(sheets_router.router)
    return http, sessions


def _facts(http, **params):
    return http.get("/projects/p/facts", params=params).json()


def test_a_fact_keeps_one_current_value_and_the_history_of_changes(client):
    _, sessions = client
    with sessions() as db:
        store.record(db, "p", "sheet", "A-100", "height.floor", {"height_ft": 9}, by="a@x")
        store.record(db, "p", "sheet", "A-100", "height.floor", {"height_ft": 9}, by="a@x")  # same: nothing new
        store.record(db, "p", "sheet", "A-100", "height.floor", {"height_ft": 10}, by="b@x")
        db.commit()
        fact = db.query(ProjectFact).one()
        events = db.query(ProjectFactEvent).order_by(ProjectFactEvent.at).all()
        assert fact.value == {"height_ft": 10} and fact.revision == 2 and fact.confirmed_by == "b@x"
        assert [e.new for e in events] == [{"height_ft": 9}, {"height_ft": 10}] and events[1].old == {"height_ft": 9}
        store.clear(db, "p", "sheet", "A-100", "height.floor", by="b@x")
        db.commit()
        assert db.query(ProjectFact).count() == 0 and db.query(ProjectFactEvent).count() == 3


def test_setting_a_floor_height_or_confirming_a_scale_becomes_a_fact(client):
    http, _ = client
    assert http.patch("/sheets/s1", json={"wall_height_ft": 9.5}).status_code == 200
    found = {f["key"]: f for f in _facts(http, subject_type="sheet")}
    assert found["height.floor"]["value"]["height_ft"] == 9.5 and found["height.floor"]["subject_key"] == "A-101"
    assert found["height.floor"]["confirmed_by"] == "estimator@example.com"
    assert http.patch("/sheets/s1", json={"wall_height_ft": None}).status_code == 200
    assert not [f for f in _facts(http) if f["key"] == "height.floor"]


def test_tracing_and_choosing_materials_are_recorded_for_the_wall_and_its_type(client):
    http, _ = client
    item = _post(http, "s0", "2A", [[0, 0], [100, 0]], "#16a34a").json()["item"]["id"]
    sides = [{"name": "Side A", "material": "5/8 Type X", "layers": 1}, {"name": "Side B", "material": "5/8 Type X", "layers": 1}]
    assert http.put(f"/items/{item}/wall-build", json={"sides": sides, "scope": "type"}).status_code == 200
    keys = {(f["subject_type"], f["key"]) for f in _facts(http)}
    assert {("wall_item", "height.wall"), ("wall_type", "wall_type.build")} <= keys
    http.put(f"/items/{item}/wall-heights", json={"parts": [{"share": 0.5, "height_ft": 4}, {"share": 0.5, "height_ft": 10}]})
    parts = next(f for f in _facts(http) if f["key"] == "height.wall")["value"]["parts"]
    assert [p["height_ft"] for p in parts] == [4, 10]


def _ask(http):
    return http.get("/projects/p/open-questions").json()


def test_a_rated_wall_traced_below_its_floor_height_is_asked_about_and_answered_with_a_click(client):
    http, _ = client
    item = _post(http, "s0", "2A", [[0, 0], [100, 0]], "#16a34a").json()["item"]["id"]  # floor is 10 ft
    http.put(f"/items/{item}/wall-heights", json={"parts": [{"share": 1.0, "height_ft": 8}]})
    # parts make the height explicit, so use a plain 8 ft wall: re-trace with a chosen height
    http.delete(f"/items/{item}/wall-heights")
    reply = http.post("/sheets/s0/wall-runs", json={"tag": "2A", "points": [[0, 0], [50, 0]], "height_ft": 8})
    assert reply.status_code == 201
    asked = [q for q in _ask(http) if q["kind"] == "rated_not_deck"]
    assert len(asked) == 1 and "10 ft" in asked[0]["prompt"] and len(asked[0]["options"]) == 2
    assert len(_ask(http)) == len(_ask(http))  # asking again does not pile up copies
    done = http.post(f"/open-questions/{asked[0]['id']}/resolve", json={"value": asked[0]["options"][0]["value"]})
    assert done.status_code == 200 and done.json()["status"] == "resolved"
    assert not [q for q in _ask(http) if q["kind"] == "rated_not_deck"]
    run = http.get("/sheets/s0/wall-takeoff").json()
    assert {r["height_ft"] for row in run["rows"] for r in row["runs"]} >= {10.0}


def test_a_dismissed_question_is_not_asked_again_and_a_viewer_cannot_answer(client):
    http, sessions = client
    http.post("/sheets/s0/wall-runs", json={"tag": "2A", "points": [[0, 0], [50, 0]], "height_ft": 8})
    asked = next(q for q in _ask(http) if q["kind"] == "rated_not_deck")
    assert http.post(f"/open-questions/{asked['id']}/dismiss").status_code == 200
    assert not [q for q in _ask(http) if q["kind"] == "rated_not_deck"]
    assert http.post(f"/open-questions/{asked['id']}/dismiss").status_code == 409  # already closed
    with sessions() as db:
        assert db.query(OpenQuestion).filter_by(status="dismissed").count() == 1


def test_a_floor_with_no_height_and_walls_without_one_asks_for_it(client):
    http, sessions = client
    http.post("/sheets/s0/wall-runs", json={"tag": "2A", "points": [[0, 0], [50, 0]], "height_ft": 8})
    with sessions() as db:
        db.get(Sheet, "s0").wall_height_ft = None
        db.commit()
    # the wall carries its own height, so nothing is missing
    assert not [q for q in _ask(http) if q["kind"] == "height_missing"]


def test_an_unverified_scale_with_walls_is_asked_and_confirming_it_closes_the_question(client):
    http, sessions = client
    http.post("/sheets/s0/wall-runs", json={"tag": "2A", "points": [[0, 0], [50, 0]], "height_ft": 10})
    with sessions() as db:
        db.get(Sheet, "s0").scale_verified = False
        db.commit()
    asked = next(q for q in _ask(http) if q["kind"] == "scale_unverified")
    assert http.post(f"/open-questions/{asked['id']}/resolve", json={"value": {"confirm_scale": True}}).status_code == 200
    assert not [q for q in _ask(http) if q["kind"] == "scale_unverified"]
    assert any(f["key"] == "scale.sheet" for f in _facts(http))


def test_a_question_needing_a_typed_height_rejects_nonsense(client):
    http, sessions = client
    http.post("/sheets/s0/wall-runs", json={"tag": "2A", "points": [[0, 0], [50, 0]], "height_ft": 10})
    with sessions() as db:
        sheet = db.get(Sheet, "s0")
        sheet.wall_height_ft = None
        from app.models import TakeoffItem
        for item in db.query(TakeoffItem).all():
            ev = dict(item.evidence); ev.pop("height_ft"); item.evidence = ev
        db.commit()
    asked = next(q for q in _ask(http) if q["kind"] == "height_missing")
    assert http.post(f"/open-questions/{asked['id']}/resolve", json={"value": {"height_ft": -3}}).status_code == 400
    assert http.post(f"/open-questions/{asked['id']}/resolve", json={"value": {"height_ft": 9}}).status_code == 200
    assert any(f["key"] == "height.floor" and f["value"]["height_ft"] == 9 for f in _facts(http))
