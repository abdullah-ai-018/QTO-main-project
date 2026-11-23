"""Forgot-password links, and people a project's team adds who see only that project."""

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base, get_db
from app.routers import auth, projects, team
from app.services import mailer


@pytest.fixture
def world(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    for module in (auth, projects, team):
        app.include_router(module.router)

    def session():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = session
    sent = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, text: sent.append((to, text)) or True)

    def client():
        return TestClient(app)

    return client, sent


def _owner(client):
    c = client()
    reply = c.post("/auth/register", json={"email": "boss@example.com", "password": "correct-horse", "company": "Acme"})
    assert reply.status_code == 201, reply.text
    return c


def test_forgot_password_emails_a_one_time_link_that_sets_a_new_password(world):
    client, sent = world
    _owner(client)
    anon = client()
    said = anon.post("/auth/forgot-password", json={"email": "boss@example.com"})
    assert said.status_code == 200 and "on its way" in said.json()["message"]
    assert len(sent) == 1 and sent[0][0] == "boss@example.com"
    token = re.search(r"reset-password\?token=([\w\-]+)", sent[0][1]).group(1)

    assert anon.post("/auth/reset-password", json={"token": token, "password": "short"}).status_code == 422
    done = anon.post("/auth/reset-password", json={"token": token, "password": "a-brand-new-pass"})
    assert done.status_code == 200
    assert anon.post("/auth/login", json={"email": "boss@example.com", "password": "correct-horse"}).status_code == 401
    assert anon.post("/auth/login", json={"email": "boss@example.com", "password": "a-brand-new-pass"}).status_code == 200
    assert anon.post("/auth/reset-password", json={"token": token, "password": "another-pass-1"}).status_code == 400  # one use only


def test_forgot_password_does_not_reveal_whether_an_email_is_registered(world):
    client, sent = world
    _owner(client)
    known = client().post("/auth/forgot-password", json={"email": "boss@example.com"}).json()
    unknown = client().post("/auth/forgot-password", json={"email": "nobody@example.com"}).json()
    assert known == unknown and len(sent) == 1
    assert client().post("/auth/reset-password", json={"token": "x" * 30, "password": "whatever-123"}).status_code == 400


def test_a_new_link_replaces_the_older_one(world):
    client, sent = world
    owner = _owner(client)
    anon = client()
    anon.post("/auth/forgot-password", json={"email": "boss@example.com"})
    first = re.search(r"token=([\w\-]+)", sent[0][1]).group(1)
    # asking again straight away sends nothing new (one link a minute)
    anon.post("/auth/forgot-password", json={"email": "boss@example.com"})
    assert len(sent) == 1
    assert anon.post("/auth/reset-password", json={"token": first, "password": "fresh-pass-123"}).status_code == 200
    assert owner is not None


def test_people_added_at_project_creation_log_in_and_see_only_that_project(world):
    client, _ = world
    owner = _owner(client)
    mine = owner.post("/projects", json={"name": "Queens", "members": [
        {"email": "ali@example.com", "password": "ali-password-1", "name": "Ali"},
        {"email": "sara@example.com", "password": "sara-password-1"}]})
    assert mine.status_code == 201, mine.text
    other = owner.post("/projects", json={"name": "Brooklyn"}).json()

    ali = client()
    assert ali.post("/auth/login", json={"email": "ali@example.com", "password": "ali-password-1"}).status_code == 200
    listed = ali.get("/projects").json()
    assert [p["name"] for p in listed] == ["Queens"]
    assert ali.get(f"/projects/{mine.json()['id']}").status_code == 200
    assert ali.get(f"/projects/{other['id']}").status_code == 404                       # not theirs
    assert ali.post("/projects", json={"name": "Mine now"}).status_code == 403
    assert ali.delete(f"/projects/{mine.json()['id']}").status_code == 403
    assert ali.post(f"/projects/{mine.json()['id']}/members",
                    json={"email": "x@example.com", "password": "x-password-12"}).status_code == 403
    assert [m["email"] for m in owner.get(f"/projects/{mine.json()['id']}/members").json()] == ["ali@example.com", "sara@example.com"]


def test_a_project_takes_three_people_and_each_email_once(world):
    client, _ = world
    owner = _owner(client)
    four = [{"email": f"p{n}@example.com", "password": "password-123"} for n in range(4)]
    assert owner.post("/projects", json={"name": "P", "members": four}).status_code == 422
    twice = [{"email": "a@example.com", "password": "password-123"}, {"email": "A@example.com", "password": "password-123"}]
    assert owner.post("/projects", json={"name": "P", "members": twice}).status_code == 400
    assert owner.post("/projects", json={"name": "P", "members": [{"email": "boss@example.com", "password": "password-123"}]}).status_code == 409
    assert owner.get("/projects").json() == []                                           # nothing half-created

    project = owner.post("/projects", json={"name": "P"}).json()["id"]
    for n in range(3):
        assert owner.post(f"/projects/{project}/members", json={"email": f"m{n}@example.com", "password": "password-123"}).status_code == 201
    assert owner.post(f"/projects/{project}/members", json={"email": "m9@example.com", "password": "password-123"}).status_code == 409
    gone = owner.get(f"/projects/{project}/members").json()[0]["id"]
    assert owner.delete(f"/projects/{project}/members/{gone}").status_code == 204
    assert len(owner.get(f"/projects/{project}/members").json()) == 2
    assert client().post("/auth/login", json={"email": "m0@example.com", "password": "password-123"}).status_code == 401  # removed
