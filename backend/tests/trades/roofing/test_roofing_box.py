"""The roofing box exists, is mounted, and reports that it is not built yet."""

from fastapi.testclient import TestClient

from app.main import app


def test_roofing_status_route():
    assert TestClient(app).get("/trades/roofing/status").json() == {"trade": "roofing", "status": "planned"}
