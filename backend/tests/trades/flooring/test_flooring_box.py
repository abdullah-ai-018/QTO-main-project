"""The flooring box is mounted, says honestly what it can do, and offers the conditions an estimator draws."""

from fastapi.testclient import TestClient

from app.main import app
from app.trades.flooring import rules

http = TestClient(app)


def test_flooring_status_says_what_works_and_what_does_not():
    assert http.get("/trades/flooring/status").json() == {
        "trade": "flooring", "status": "ready", "manual_takeoff": True, "auto_rooms": False,
        "reads_finish_schedule": False}


def test_the_trade_list_and_the_status_route_tell_the_same_story():
    listed = next(t for t in http.get("/trades").json() if t["key"] == "flooring")
    assert listed["status"] == http.get("/trades/flooring/status").json()["status"]
    assert listed["can_export"] is True  # the Excel and CSV downloads are built


def test_the_condition_types_are_shapes_the_viewer_can_already_draw():
    body = http.get("/trades/flooring/condition-types").json()
    types = {t["key"]: t for t in body["types"]}
    assert set(types) == set(rules.UNITS)
    assert {"floor", "wall_base", "transition_strip", "wall_tile", "exterior_threshold"} <= set(types)
    assert all(t["kind"] in {"area", "linear", "count"} for t in types.values())
    assert all(t["label"] and t["unit"] and t["hint"] and t["color"].startswith("#") for t in types.values())


def test_each_condition_carries_the_unit_it_is_billed_in():
    types = {t["key"]: t["unit"] for t in http.get("/trades/flooring/condition-types").json()["types"]}
    assert {k: types[k] for k in ("floor", "wall_base", "transition_strip", "wall_tile", "exterior_threshold")} == {
        "floor": "SF", "wall_base": "LF", "transition_strip": "LF", "wall_tile": "SF", "exterior_threshold": "EA"}
    assert types == dict(rules.UNITS)  # the screen and the maths read the same table


def test_the_screen_is_told_the_three_wall_tile_heights_the_estimator_picks_from():
    body = http.get("/trades/flooring/condition-types").json()
    assert body["wall_base_height_in"] == 4
    assert [h["label"] for h in body["wall_tile_heights"]] == ["5'-0\"", "6'-8\"", "7'-0\""]
    assert [h["ft"] for h in body["wall_tile_heights"]] == [5.0, 6.6667, 7.0]


def test_flooring_checks_pages_only_on_a_job_without_drywall(monkeypatch):
    """Where drywall is bid on, its own analysis verifies scales, and flooring must not touch what it works from."""
    from types import SimpleNamespace

    from app.core import db as core_db
    from app.trades.flooring import processing

    class Db:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, model, key):
            return SimpleNamespace(id="f", project_id="p", path="missing.pdf", trades=["drywall", "flooring"])

        def query(self, *args):
            raise AssertionError("flooring read the sheets of a drywall job")

    monkeypatch.setattr(core_db, "SessionLocal", Db)
    processing.check_pages("f", "u")
