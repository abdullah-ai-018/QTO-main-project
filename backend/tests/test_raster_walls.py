"""Raster (scanned sheet) wall detection on synthetic images. Asserts in feet and inches."""
import numpy as np
import pytest

from app.services.detection.raster_walls import detect_raster, estimate_skew, refine_skew
from evals.fixtures import PPF, demo_scan


def sheet(*bands):
    """White 60x40 ft sheet with dark bands: (x0_ft, y_ft, x1_ft, thickness_in), horizontal."""
    g = np.full((int(40 * PPF), int(60 * PPF)), 255, np.uint8)
    for x0, y, x1, t in bands:
        top, rows = round(y * PPF - t / 24 * PPF), round(t / 12 * PPF)
        g[top:top + rows, round(x0 * PPF):round(x1 * PPF)] = 0  # exactly t inches of dark rows
    return g


def test_five_inch_band_is_one_wall():
    walls = detect_raster(sheet((10, 20, 40, 5)), PPF)["walls"]
    assert len(walls) == 1
    assert walls[0]["thickness_in"] == pytest.approx(5, abs=0.5)
    assert walls[0]["length_ft"] == pytest.approx(30, rel=0.02)


def test_one_inch_dimension_line_is_not_a_wall():
    assert detect_raster(sheet((10, 20, 40, 1)), PPF)["walls"] == []


def test_band_with_door_gap_is_two_walls():
    walls = detect_raster(sheet((10, 20, 25, 6), (28, 20, 45, 6)), PPF)["walls"]
    assert sorted(round(w["length_ft"]) for w in walls) == [15, 17]


def test_skew_of_two_degree_scan():
    g = demo_scan(2.0)
    assert abs(refine_skew(g, estimate_skew(g)) - 2.0) < 0.1
