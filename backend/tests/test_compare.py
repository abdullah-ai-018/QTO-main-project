"""Revision compare: a moved and resized copy still lines up; added and removed work is found where it is."""
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from app.services.documents.compare import affected_items, compare
from evals.fixtures import demo_scan


def shift_scale(img, dx, dy, s):
    h, w = img.shape
    M = np.float32([[s, 0, dx], [0, s, dy]])
    return cv2.warpAffine(img, M, (w, h), borderValue=255)


@pytest.fixture(scope="module")
def old():
    return demo_scan(0.0)


def test_same_drawing_moved_and_resized_shows_no_change(old):
    res = compare(old, shift_scale(old, 40, -25, 0.97))
    assert res["scale"] == pytest.approx(1 / 0.97, abs=0.01)
    assert res["changed_pct"] < 1.0


def test_added_and_removed_walls_are_found_where_they_are(old):
    new = old.copy()
    cv2.rectangle(new, (3000, 2600), (3400, 2615), 0, -1)  # a new wall
    new[505:540, 900:1200] = 255  # 16 ft of the top outside wall (y = 521 px) taken out
    res = compare(old, new)
    boxes = {("added" if g["added_px"] > g["removed_px"] else "removed"): g["box"] for g in res["regions"][:2]}
    ax0, ay0, ax1, ay1 = boxes["added"]
    assert ax0 <= 3000 and ax1 >= 3400 and ay0 <= 2600 and ay1 >= 2615
    rx0, ry0, rx1, ry1 = boxes["removed"]
    assert rx0 <= 1200 and rx1 >= 900 and ry0 <= 540 and ry1 >= 505


def test_different_drawings_are_refused(old):
    rng = np.random.default_rng(3)
    noise = (rng.random(old.shape) > 0.5).astype(np.uint8) * 255
    with pytest.raises(ValueError, match="line the two sheets up"):
        compare(old, cv2.GaussianBlur(noise, (9, 9), 3))


def test_affected_items_are_the_ones_touching_a_change():
    regions = [{"box": [100, 100, 200, 200], "added_px": 50, "removed_px": 0}]
    near = NS(id="near", points=[[205, 150], [400, 150]])
    far = NS(id="far", points=[[500, 500], [600, 500]])
    assert affected_items([near, far], regions, pad_px=10) == ["near"]
