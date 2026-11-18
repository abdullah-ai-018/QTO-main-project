"""Rooms from the demo plan's true wall centrelines: 13 enclosed rooms, door gaps closed."""
import pytest

from app.services.detection.rooms import detect_rooms
from evals.fixtures import PPF, demo_walls_px

OFFICE_SF = 19.5 * (30 - 7 / 12)  # 20' grid minus 6" partitions; 30' minus half 8" ext + half 6" corridor wall
CORRIDOR_SF = (120 - 8 / 12) * (10 - 0.5)


def test_demo_rooms_and_areas():
    r = detect_rooms(demo_walls_px(), (5400, 3600), PPF)
    rooms = sorted(r["rooms"], key=lambda x: x["area_sqft"])
    assert len(rooms) == 13
    assert all(x["area_sqft"] == pytest.approx(OFFICE_SF, rel=0.02) for x in rooms[:12])
    assert rooms[-1]["area_sqft"] == pytest.approx(CORRIDOR_SF, rel=0.02)  # the 12 doorways are closed off


def test_no_walls_no_rooms():
    assert detect_rooms([], (100, 100), PPF)["rooms"] == []
