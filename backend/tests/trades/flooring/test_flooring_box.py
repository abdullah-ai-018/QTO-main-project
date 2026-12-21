"""The flooring box exists, is mounted, and reports that it is not built yet."""

from fastapi.testclient import TestClient

from app.main import app


def test_flooring_status_route():
    assert TestClient(app).get("/trades/flooring/status").json() == {"trade": "flooring", "status": "planned"}
