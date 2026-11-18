"""Every wall-detection path returns stats that match WallDetectStats (Task 2)."""
import fitz
import numpy as np
import pytest

from app.core.config import settings
from app.seed import sample_plan_pdf
from app.services.detection.detect_stats import SCHEMA_VERSION, WallDetectStats, validate_stats
from app.services.detection.raster_walls import detect_raster
from app.services.detection.wall_detect import detect

PPF = 150 * 0.125


@pytest.fixture(scope="module")
def page():
    return fitz.open(stream=sample_plan_pdf(), filetype="pdf")[0]


def check(stats):
    keys = WallDetectStats.__annotations__
    assert stats["schema_version"] == SCHEMA_VERSION
    assert set(stats) <= set(keys), set(stats) - set(keys)
    assert stats["walls"] >= 0 and stats["total_lf"] >= 0


def test_vector_path_validates(page):
    s = detect(page, 150, PPF)["stats"]
    check(s)
    assert s["source"] == "vector" and s["lines"] > 0


def test_raster_path_validates(page):
    pix = page.get_pixmap(dpi=150, colorspace=fitz.csGRAY)
    gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy()
    s = detect_raster(gray, PPF)["stats"]
    check(s)
    assert s["source"] == "raster" and s["walls"] > 0 and "skew_deg" in s


def test_empty_raster_validates():
    check(detect_raster(np.full((400, 400), 255, np.uint8), PPF, [500, 500, 600, 600])["stats"])


def test_misspelled_key_raises_in_dev(monkeypatch):
    monkeypatch.setattr(settings, "env", "dev")
    with pytest.raises(ValueError, match="unknown key 'ladders_removed'"):
        validate_stats({"walls": 1, "ladders_removed": 2})


def test_wrong_type_raises_in_dev(monkeypatch):
    monkeypatch.setattr(settings, "env", "dev")
    with pytest.raises(ValueError, match="'walls' should be int"):
        validate_stats({"walls": "3"})


def test_production_drops_unknown_keys(monkeypatch, caplog):
    monkeypatch.setattr(settings, "env", "production")
    s = validate_stats({"walls": 1, "ladders_removed": 2})
    assert s == {"walls": 1, "schema_version": SCHEMA_VERSION}
    assert "ladders_removed" in caplog.text
