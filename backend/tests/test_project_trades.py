"""A project is bid on the trades its estimator chose, and only those.

What this pins down: the choice is stored and can be changed later; a trade that is switched off or made up is never
stored; a project is never left with no trade at all; and a trade only declares processing steps when it really has
some, so a drywall-only job never waits for flooring."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user, require_editor
from app.core.db import Base, get_db
from app.models import Classification, Organization, Project, User
from app.routers import classifications, projects
from app.routers import trades as trades_router
from app.trades import registry


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    user = User(id="u", org_id="org", email="e@x.test", password_hash="x", role="editor")
    with sessions() as db:
        db.add_all([Organization(id="org", name="Org"), user])
        db.commit()
    app = FastAPI()
    for module in (projects, classifications, trades_router):
        app.include_router(module.router)

    def session():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_editor] = lambda: user
    app.dependency_overrides[get_db] = session
    return TestClient(app)


def _new(client, name="Job", trades=None):
    body = {"name": name} if trades is None else {"name": name, "trades": trades}
    made = client.post("/projects", json=body)
    assert made.status_code == 201, made.text
    return made.json()


# ---------------------------------------------------------------- choosing the trades


def test_a_new_project_keeps_the_trades_the_estimator_ticked(client):
    made = _new(client, "Clinic fit-out", ["drywall", "flooring"])
    assert made["trades"] == ["drywall", "flooring"]
    assert client.get(f"/projects/{made['id']}").json()["trades"] == ["drywall", "flooring"]


def test_a_project_that_names_no_trade_is_a_drywall_job(client):
    """Drywall is the original product, so a client that sends no trades still gets a working project."""
    assert _new(client)["trades"] == ["drywall"]


def test_a_trade_that_does_not_exist_is_dropped_rather_than_stored(client):
    assert _new(client, "Typo", ["drywall", "plumbing"])["trades"] == ["drywall"]


def test_a_null_trade_list_leaves_the_trades_alone(client):
    made = _new(client, "Floors", ["flooring"])
    assert client.patch(f"/projects/{made['id']}", json={"trades": None}).json()["trades"] == ["flooring"]


def test_a_project_can_not_end_up_with_no_trade_at_all(client):
    """Unticking everything would leave the estimator nothing to work in, so it falls back to drywall."""
    made = _new(client, "Empty", [])
    assert made["trades"] == ["drywall"]
    for nothing in ([], ["plumbing"]):
        assert client.patch(f"/projects/{made['id']}", json={"trades": nothing}).status_code == 422


def test_the_trades_are_stored_in_display_order_whatever_order_they_arrive_in(client):
    """So the picker never reshuffles itself between two projects."""
    assert _new(client, "Reversed", ["roofing", "flooring", "drywall"])["trades"] == ["drywall", "flooring", "roofing"]


# ---------------------------------------------------------------- changing them later


def test_a_trade_can_be_added_to_a_job_that_is_already_under_way(client):
    made = _new(client, "Grew", ["drywall"])
    assert client.patch(f"/projects/{made['id']}", json={"trades": ["drywall", "flooring"]}).json()["trades"] \
        == ["drywall", "flooring"]


def test_dropping_a_trade_leaves_its_measured_work_untouched(client):
    """An estimator who unticks flooring by mistake gets everything back by ticking it again: the project stops
    offering the trade, but nothing measured is deleted."""
    made = _new(client, "Both", ["drywall", "flooring"])
    carpet = client.post(f"/projects/{made['id']}/classifications",
                         json={"trade": "flooring", "name": "Carpet", "kind": "area"}).json()

    client.patch(f"/projects/{made['id']}", json={"trades": ["drywall"]})
    assert [t["key"] for t in client.get(f"/projects/{made['id']}/trades").json()] == ["drywall"]

    client.patch(f"/projects/{made['id']}", json={"trades": ["drywall", "flooring"]})
    back = client.get(f"/projects/{made['id']}/classifications?trade=flooring").json()
    assert [c["id"] for c in back] == [carpet["id"]]


def test_changing_something_else_leaves_the_trades_alone(client):
    made = _new(client, "Renamed", ["flooring"])
    assert client.patch(f"/projects/{made['id']}", json={"name": "Renamed again"}).json()["trades"] == ["flooring"]


# ---------------------------------------------------------------- what a project offers


def test_the_project_only_offers_the_trades_it_was_bid_on(client):
    made = _new(client, "Floors only", ["flooring"])
    assert [t["key"] for t in client.get(f"/projects/{made['id']}/trades").json()] == ["flooring"]


def test_the_catalogue_still_lists_every_trade_so_a_new_job_can_pick_any(client):
    keys = [t["key"] for t in client.get("/trades").json()]
    assert keys == ["drywall", "flooring", "roofing"]


def test_only_drywall_has_processing_of_its_own_today(client):
    """Flooring and roofing are honest about it: a PDF is ready for them once the shared steps are done."""
    by_key = {t["key"]: t for t in client.get("/trades").json()}
    assert by_key["drywall"]["has_own_processing"] is True
    assert by_key["flooring"]["has_own_processing"] is False
    assert by_key["roofing"]["has_own_processing"] is False


# ---------------------------------------------------------------- the registry's own rules


@pytest.mark.parametrize("asked, expected", [
    (None, ["drywall"]),
    ([], ["drywall"]),
    (["flooring"], ["flooring"]),
    (["roofing", "drywall"], ["drywall", "roofing"]),
    (["nope"], ["drywall"]),
    (["drywall", "drywall"], ["drywall"]),
    ([None, 3, "flooring"], ["flooring"]),
])
def test_clean_keeps_only_real_trades_in_display_order(asked, expected):
    assert registry.clean(asked) == expected


def test_of_project_reads_the_project_trades():
    chosen = registry.of_project(Project(id="x", org_id="org", name="n", trades=["flooring", "drywall"]))
    assert [m.key for m in chosen] == ["drywall", "flooring"]


def test_a_project_row_written_before_the_column_existed_still_works():
    """Backfilled rows are drywall; a row read as NULL must not crash the picker."""
    assert [m.key for m in registry.of_project(Project(id="x", org_id="org", name="n"))] == ["drywall"]


# ---------------------------------------------------------------- what a trade not bid on can not do


def test_a_trade_not_bid_on_has_no_download_and_starts_no_paid_analysis():
    from fastapi import HTTPException

    from app.services import exports
    from app.trades.drywall.bid import bid_on_drywall

    floors = Project(id="x", org_id="org", name="n", trades=["flooring"])
    with pytest.raises(HTTPException) as refused:
        exports.require_bid(floors, "drywall")
    assert refused.value.status_code == 409
    exports.require_bid(floors, "flooring")

    db = type("Db", (), {"get": lambda self, model, key: floors})()
    assert bid_on_drywall(db, "x") is False
