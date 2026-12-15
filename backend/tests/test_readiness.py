from contextlib import contextmanager
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from redis.exceptions import ConnectionError

from app import main
from app.core import db


def test_readiness_checks_dependencies_and_does_not_leak_connection_details(monkeypatch):
    monkeypatch.setattr(main.settings, "context_database_url", "")
    @contextmanager
    def connected():
        yield SimpleNamespace(execute=lambda statement: None)
    @contextmanager
    def redis(*a, **kw):
        yield SimpleNamespace(ping=lambda: True)
    monkeypatch.setattr(db, "engine", SimpleNamespace(connect=connected))
    monkeypatch.setattr(main.Redis, "from_url", redis)
    client = TestClient(main.app)
    assert client.get("/ready").json() == {"ok": True, "checks": {"database": True, "redis": True}}
    @contextmanager
    def broken():
        raise SQLAlchemyError("postgres://user:SECRET@private-host")
        yield
    monkeypatch.setattr(db, "engine", SimpleNamespace(connect=broken))
    response = client.get("/ready")
    assert response.status_code == 503 and not response.json()["checks"]["database"]
    assert "SECRET" not in response.text and "private-host" not in response.text
    assert client.get("/health").json() == {"ok": True}
    @contextmanager
    def redis_down(*a, **kw):
        raise ConnectionError("redis://SECRET@private-host")
        yield
    monkeypatch.setattr(main.Redis, "from_url", redis_down)
    assert client.get("/ready").json()["checks"]["redis"] is False
