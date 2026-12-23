"""The roofing box exists, is mounted, and reports that it is ready."""

from fastapi.testclient import TestClient

from app.main import app


def test_roofing_status_route():
    data = TestClient(app).get("/trades/roofing/status").json()
    assert data["trade"] == "roofing"
    assert data["status"] == "ready"
    assert data["manual_takeoff"] is True
    assert data["boq_export"] is True
