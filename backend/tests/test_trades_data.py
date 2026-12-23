"""Trades share the PDF, sheets and scale but never each other's conditions, items, questions or downloads."""

import io
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.config import settings
from app.core.db import Base, get_db
from app.models import Classification, Organization, PlanFile, Project, Sheet, TakeoffItem, User
from app.routers import classifications, items, reports
from app.routers import trades as trades_router
from app.services.facts import questions


@pytest.fixture
def world():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    user = User(id="u", org_id="org", email="e@x.test", password_hash="x", role="editor")
    with sessions() as db:
        db.add_all([Organization(id="org", name="Org"), user, Project(id="p", org_id="org", name="Hospital", trades=["drywall", "flooring"]),
                    PlanFile(id="f", project_id="p", filename="f.pdf", path="f.pdf", status="ready", page_count=1),
                    Sheet(id="s", project_id="p", file_id="f", page_index=0, number="A-101", image_path="i",
                          thumb_path="t", width=100, height=100, dpi=72, pixels_per_foot=10.0, scale_verified=True)])
        db.add_all([Classification(id="cd", project_id="p", name="Wall 2A", kind="linear", tag="2A", color="#111111"),
                    Classification(id="cf", project_id="p", name="Carpet", kind="area", trade="flooring", color="#222222")])
        db.add_all([TakeoffItem(id="id", sheet_id="s", classification_id="cd", kind="linear", points=[[0, 0], [100, 0]],
                                quantity=10.0, evidence={"kind": "wall_run"}),
                    TakeoffItem(id="if", sheet_id="s", classification_id="cf", kind="area",
                                points=[[0, 0], [10, 0], [10, 10]], quantity=50.0)])
        db.commit()
    app = FastAPI()
    for module in (classifications, items, reports, trades_router):
        app.include_router(module.router)

    def session():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = session
    return TestClient(app), sessions


def test_each_trade_sees_only_its_own_conditions_and_items(world):
    http, _ = world
    assert [c["id"] for c in http.get("/projects/p/classifications").json()] == ["cd"]  # drywall is the default
    assert [c["id"] for c in http.get("/projects/p/classifications?trade=flooring").json()] == ["cf"]
    assert [i["id"] for i in http.get("/sheets/s/items").json()] == ["id"]
    assert [i["id"] for i in http.get("/sheets/s/items?trade=flooring").json()] == ["if"]


def test_a_condition_is_created_in_the_trade_that_asks(world):
    http, _ = world
    made = http.post("/projects/p/classifications", json={"name": "Shingles", "kind": "area", "trade": "roofing"})
    assert made.status_code == 201 and made.json()["trade"] == "roofing"
    assert made.json()["id"] not in [c["id"] for c in http.get("/projects/p/classifications").json()]
    assert http.post("/projects/p/classifications", json={"name": "x", "kind": "area", "trade": "plumbing"}).status_code == 422
    assert http.post("/projects/p/classifications", json={"name": "Walls", "kind": "linear"}).json()["trade"] == "drywall"


def test_the_drywall_report_never_includes_another_trades_rows(world):
    _, sessions = world
    with sessions() as db:
        classes, found, _ = reports._load(db, "p")
    assert [c.id for c in classes] == ["cd"] and [i.id for i in found] == ["id"]


def test_open_questions_are_the_drywall_questions_only(world):
    _, sessions = world
    with sessions() as db:
        project = db.get(Project, "p")
        questions.refresh(db, project)
        db.commit()
        assert {q.trade for q in questions.refresh(db, project)} <= {"drywall"}


def test_the_trade_list_offers_only_enabled_trades(world, monkeypatch):
    http, _ = world
    assert [t["key"] for t in http.get("/trades").json()] == ["drywall", "flooring", "roofing"]
    monkeypatch.setattr(settings, "enabled_trades", "drywall")
    assert [t["key"] for t in http.get("/trades").json()] == ["drywall"]
    monkeypatch.setattr(settings, "enabled_trades", "roofing")  # drywall can not be switched off
    assert [t["key"] for t in http.get("/trades").json()][0] == "drywall"


def test_downloads_per_trade_and_all_trades_together(world):
    http, _ = world
    alone = http.get("/projects/p/export.csv")
    assert alone.status_code == 200 and "drywall_takeoff" in alone.headers["content-disposition"]
    assert http.get("/projects/p/export.csv?trade=roofing").status_code == 409  # project p is not bid on roofing
    assert "roofing" in http.get("/projects/p/export.csv?trade=roofing").json()["detail"].lower()
    assert http.get("/projects/p/export.csv?trade=plumbing").status_code == 404

    flooring = http.get("/projects/p/export.csv?trade=flooring")
    assert flooring.status_code == 200 and "flooring_takeoff" in flooring.headers["content-disposition"]
    assert "Carpet" in flooring.text and "Wall 2A" not in flooring.text  # its own rows, never drywall's
    both = http.get("/projects/p/export.csv?trade=all")
    assert both.status_code == 200 and "all_trades" in both.headers["content-disposition"]
    assert both.text.splitlines()[0].lstrip("\ufeff") == "Trade,Condition,Kind,Quantity,Unit,Items,Note"
    assert "drywall,Wall 2A" in both.text
    book = load_workbook(io.BytesIO(http.get("/projects/p/export.xlsx?trade=all").content))
    assert book.sheetnames[0] == "All trades" and "Drywall" in book.sheetnames
