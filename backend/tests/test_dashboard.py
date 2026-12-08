"""The dashboard's numbers come from the saved rows, and a member sees only the project they were added to."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.auth import get_current_user
from app.core.db import Base, get_db
from app.models import (Classification, Organization, PlanFile, Project, ProjectMember, Sheet, TakeoffItem, User,
                        WallPage)
from app.routers import dashboard


@pytest.fixture
def world():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)
    with session() as db:
        db.add_all([Organization(id="org", name="Org"), Project(id="a", org_id="org", name="Alpha"),
                    Project(id="b", org_id="org", name="Beta",
                            bid_due_date=datetime.now(timezone.utc).date() + timedelta(days=2))])
        db.add(PlanFile(id="f", project_id="a", filename="a.pdf", path="/a.pdf", status="ready", page_count=2))
        for i in range(2):
            db.add(Sheet(id=f"s{i}", project_id="a", file_id="f", page_index=i, number=f"A{i}", title="", image_path="x",
                         thumb_path="y", width=100, height=100, dpi=100, pixels_per_foot=10.0 if i == 0 else None,
                         scale_verified=i == 0))
            db.add(WallPage(sheet_id=f"s{i}", classification={"kind": "floor_plan"}))
        db.add(Classification(id="c", project_id="a", name="Wall", kind="linear"))
        db.add(TakeoffItem(id="t", sheet_id="s0", classification_id="c", kind="linear", points=[], quantity=12.5))
        db.add(Classification(id="seg", project_id="a", name="Segment", kind="linear", layers=0))
        db.add(TakeoffItem(id="g", sheet_id="s0", classification_id="seg", kind="linear", points=[], quantity=40.0))
        db.add(ProjectMember(project_id="b", user_id="m"))
        db.commit()
    app = FastAPI()
    app.include_router(dashboard.router)

    def app_db():
        with session() as db:
            yield db

    app.dependency_overrides[get_db] = app_db
    return app, TestClient(app)


def _as(app, role, uid="u"):
    user = User(id=uid, org_id="org", email="x@example.test", password_hash="x", role=role)
    app.dependency_overrides[get_current_user] = lambda: user


def test_totals_activity_and_attention_come_from_the_saved_rows(world):
    app, client = world
    _as(app, "owner")
    data = client.get("/dashboard").json()
    assert data["totals"] == {"projects": 2, "open_bids": 2, "sheets": 2, "floor_plans": 2, "verified": 1, "marks": 0,
                              "walls": 1, "length_ft": 12.5, "pdfs": 1}
    assert len(data["activity"]) == dashboard.DAYS and data["week"]["walls"] == 1 and data["week"]["sheets"] == 2
    assert [(item["name"], item["kind"]) for item in data["attention"]] == [("Beta", "due"), ("Alpha", "scale")]


def test_a_member_sees_only_their_project(world):
    app, client = world
    _as(app, "member", "m")
    data = client.get("/dashboard").json()
    assert [p["name"] for p in data["projects"]] == ["Beta"] and data["totals"]["sheets"] == 0
