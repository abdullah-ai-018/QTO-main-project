"""Doors from swing arcs on the demo plan: 12 single 3'-0" doors."""
from app.services.detection.doors import detect_doors
from evals.fixtures import DPI, PPF, demo_page


def test_demo_doors():
    d = detect_doors(demo_page(), DPI, PPF)
    assert d["stats"]["doors"] == 12
    assert all(x["width_in"] == 36 and x["kind"] == "single" and x["leaf_line"] for x in d["doors"])


def test_selection_box_limits_doors():
    # Box around the top row of offices only (doors at y = 30 ft): 6 doors.
    o = 250 * DPI / 72
    d = detect_doors(demo_page(), DPI, PPF, [o - 10, o - 10, o + 121 * PPF, o + 34 * PPF])
    assert d["stats"]["doors"] == 6
