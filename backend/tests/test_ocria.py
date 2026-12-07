"""OCRia-nano-1 engine: coordinate mapping, engine choice and PaddleOCR fallback, and the cache. The real engine and
its weights are never used here: the LiteParse parser is stubbed, and the PaddleOCR call is replaced by a marker."""

import json
import logging
import sys
import types
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app.core.config import Settings
from app.services.documents import ocr, ocria


def item(text, x, y, w, h, confidence=None):
    return SimpleNamespace(text=text, x=x, y=y, width=w, height=h, confidence=confidence)


def result(width, height, items, pages=1):
    page = SimpleNamespace(width=width, height=height, text_items=items)
    return SimpleNamespace(pages=[page] * pages, page_errors=[])


class FakeEngine:
    """Stands in for LiteParse: records the image it was given and returns a canned result."""

    def __init__(self, answer):
        self.answer = answer
        self.seen_paths = []
        self.seen_sizes = []

    def parse(self, path):
        self.seen_paths.append(path)
        from PIL import Image

        with Image.open(path) as im:
            self.seen_sizes.append(im.size)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def engine(monkeypatch):
    """Make the OCRia engine ready without the package: a fake engine is returned by _get_engine."""
    holder = {}

    def use(answer):
        fake = FakeEngine(answer)
        holder["engine"] = fake
        monkeypatch.setattr(ocria, "_get_engine", lambda: fake)
        return fake

    return use


# ------------------------------------------------------------------ coordinate mapping

def test_boxes_scale_from_liteparse_page_space_to_image_pixels():
    # A 612 x 792 pt page read from a 1224 x 1584 px image: every coordinate doubles.
    res = result(612, 792, [item("A1", 100, 50, 20, 10, confidence=0.9)])
    words = ocria.words_from_result(res, 1224, 1584)
    assert words == [{"text": "A1", "score": 0.9, "box": [200.0, 100.0, 240.0, 120.0]}]


def test_mapping_uses_the_page_size_not_a_dpi_guess():
    # The same page read at a different resolution: pixel boxes still follow the image size.
    res = result(500, 250, [item("WT-3", 50, 25, 100, 50, confidence=0.8)])
    words = ocria.words_from_result(res, 1000, 500)
    assert words[0]["box"] == [100.0, 50.0, 300.0, 150.0]


def test_native_text_without_confidence_scores_one_and_low_scores_drop():
    res = result(100, 100, [item("B", 0, 0, 5, 5), item("junk", 0, 10, 5, 5, confidence=0.3)])
    words = ocria.words_from_result(res, 100, 100)
    assert [w["text"] for w in words] == ["B"]
    assert words[0]["score"] == 1.0


def test_blank_and_missing_pages_give_no_words():
    assert ocria.words_from_result(SimpleNamespace(pages=[]), 10, 10) == []
    res = result(100, 100, [item("   ", 0, 0, 5, 5)])
    assert ocria.words_from_result(res, 100, 100) == []


def test_page_without_size_is_an_error():
    with pytest.raises(ValueError):
        ocria.words_from_result(result(0, 0, []), 10, 10)


def test_ocr_image_returns_pixel_boxes_and_removes_its_temp_file(engine):
    fake = engine(result(100, 80, [item("1A", 10, 8, 10, 8, confidence=0.95)]))
    img = np.full((160, 200, 3), 255, np.uint8)
    words = ocria.ocr_image(img)
    assert fake.seen_sizes == [(200, 160)]
    assert words == [{"text": "1A", "score": 0.95, "box": [20.0, 16.0, 40.0, 32.0]}]
    import os

    assert not any(os.path.exists(p) for p in fake.seen_paths)


def test_grey_image_is_read_as_rgb(engine):
    fake = engine(result(10, 10, []))
    ocria.ocr_image(np.zeros((10, 10), np.uint8))
    assert fake.seen_sizes == [(10, 10)]


# ------------------------------------------------------------------ readiness and lazy loading

def test_missing_package_is_reported_as_unavailable(monkeypatch):
    monkeypatch.setattr(ocria, "_engine", None)
    monkeypatch.setitem(sys.modules, "liteparse", None)  # import raises ImportError
    with pytest.raises(ocria.OcriaUnavailable, match="not installed"):
        ocria.ocr_image(np.zeros((10, 10, 3), np.uint8))


def test_missing_weights_are_reported_and_nothing_is_downloaded(monkeypatch):
    fake_models = types.SimpleNamespace(list=lambda: [])
    constructed = []
    fake_pkg = types.SimpleNamespace(
        LiteParse=lambda **kw: constructed.append(kw), models=fake_models)
    monkeypatch.setattr(ocria, "_engine", None)
    monkeypatch.setitem(sys.modules, "liteparse", fake_pkg)
    with pytest.raises(ocria.OcriaUnavailable, match="weights are not pulled"):
        ocria._get_engine()
    assert constructed == []


def test_engine_loads_once_per_process(monkeypatch):
    built = []
    fake_models = types.SimpleNamespace(list=lambda: [SimpleNamespace(name="ocria-nano", complete=True)])
    fake_pkg = types.SimpleNamespace(
        LiteParse=lambda **kw: built.append(kw) or object(), models=fake_models)
    monkeypatch.setattr(ocria, "_engine", None)
    monkeypatch.setitem(sys.modules, "liteparse", fake_pkg)
    first = ocria._get_engine()
    second = ocria._get_engine()
    assert first is second
    assert built == [{"ocr_backend": "ocria-nano", "output_format": "json", "quiet": True, "pool_size": 1,
                      "parse_timeout": ocria.settings.ocr_ocria_timeout_s}]
    monkeypatch.setattr(ocria, "_engine", None)


class ParseTimeoutError(Exception):
    """Same name as LiteParse's, which is how ocria recognises it."""


@pytest.mark.parametrize("raised, expected", [(ParseTimeoutError(), ocr.OcrTimeout), (RuntimeError("x"), RuntimeError)])
def test_a_parse_that_does_not_finish_stops_the_parser(monkeypatch, raised, expected):
    closed = []
    fake = FakeEngine(raised)
    fake.close = lambda: closed.append(True)
    monkeypatch.setattr(ocria, "_engine", fake)
    with pytest.raises(expected):
        ocria.ocr_image(np.zeros((10, 10, 3), np.uint8))
    assert closed == [True] and ocria._engine is None  # the next page gets a new parser


# ------------------------------------------------------------------ engine choice and fallback

PADDLE_WORDS = [{"text": "PADDLE", "score": 0.9, "box": [1.0, 1.0, 9.0, 9.0]}]
OCRIA_WORDS = [{"text": "OCRIA", "score": 0.9, "box": [2.0, 2.0, 8.0, 8.0]}]
IMG = np.full((20, 20, 3), 255, np.uint8)


@pytest.fixture
def dispatch(monkeypatch):
    """Replace both engines with markers and record which one ran."""
    calls = []
    monkeypatch.setattr(ocr, "paddle_image", lambda img: calls.append("paddle") or list(PADDLE_WORDS))

    def set_ocria(behaviour):
        def run(img):
            calls.append("ocria")
            if isinstance(behaviour, Exception):
                raise behaviour
            return list(behaviour)

        monkeypatch.setattr(ocria, "ocr_image", run)

    def set_engine(name):
        monkeypatch.setattr(ocr.settings, "ocr_engine", name)

    return SimpleNamespace(calls=calls, ocria=set_ocria, engine=set_engine)


def test_paddle_alone_does_not_call_ocria(dispatch):
    dispatch.ocria(OCRIA_WORDS)
    dispatch.engine("paddle")
    assert ocr.ocr_image(IMG) == PADDLE_WORDS
    assert dispatch.calls == ["paddle"]


def test_ocria_result_is_used_when_it_has_words(dispatch):
    dispatch.ocria(OCRIA_WORDS)
    dispatch.engine("ocria")
    assert ocr.ocr_image(IMG) == OCRIA_WORDS
    assert dispatch.calls == ["ocria"]


@pytest.mark.parametrize("engine_name", ["ocria", "auto"])
def test_paddle_takes_over_when_ocria_raises(dispatch, engine_name, caplog):
    dispatch.ocria(RuntimeError("model crashed"))
    dispatch.engine(engine_name)
    with caplog.at_level(logging.WARNING):
        assert ocr.ocr_image(IMG) == PADDLE_WORDS
    assert dispatch.calls == ["ocria", "paddle"]
    assert "model crashed" in caplog.text


@pytest.mark.parametrize("engine_name", ["ocria", "auto"])
def test_paddle_takes_over_when_ocria_returns_nothing(dispatch, engine_name):
    dispatch.ocria([])
    dispatch.engine(engine_name)
    assert ocr.ocr_image(IMG) == PADDLE_WORDS
    assert dispatch.calls == ["ocria", "paddle"]


def test_auto_falls_back_quietly_when_ocria_is_not_installed(dispatch, caplog):
    dispatch.ocria(ocria.OcriaUnavailable("not installed"))
    dispatch.engine("auto")
    with caplog.at_level(logging.WARNING):
        assert ocr.ocr_image(IMG) == PADDLE_WORDS
    assert "not ready" not in caplog.text  # auto is quiet about a missing optional engine


def test_ocria_warns_when_it_is_not_ready(dispatch, caplog):
    dispatch.ocria(ocria.OcriaUnavailable("weights not pulled"))
    dispatch.engine("ocria")
    with caplog.at_level(logging.WARNING):
        assert ocr.ocr_image(IMG) == PADDLE_WORDS
    assert "not ready" in caplog.text


def test_timeout_is_not_swallowed_by_the_fallback(dispatch):
    dispatch.ocria(ocr.OcrTimeout("ran out of time"))
    dispatch.engine("ocria")
    with pytest.raises(ocr.OcrTimeout):
        ocr.ocr_image(IMG)
    assert dispatch.calls == ["ocria"]


def test_unknown_engine_name_means_the_default_order(dispatch, caplog):
    dispatch.ocria(OCRIA_WORDS)
    dispatch.engine("tesseract")
    with caplog.at_level(logging.WARNING):
        assert ocr.ocr_image(IMG) == PADDLE_WORDS
    assert dispatch.calls == ["paddle"]
    assert "OCR_ENGINE='tesseract'" in caplog.text


def test_engine_name_is_case_and_space_tolerant(dispatch):
    dispatch.engine("  OCRia ")
    assert ocr.ocr_engine_name() == "ocria"


def test_ocr_engine_setting_reads_from_environment(monkeypatch):
    monkeypatch.setenv("OCR_ENGINE", "auto")
    assert Settings().ocr_engine == "auto"


# ------------------------------------------------------------------ cache

def test_cache_file_name_and_contents_are_unchanged(tmp_path, monkeypatch):
    image = tmp_path / "sheet.png"
    cv2.imwrite(str(image), np.full((30, 40, 3), 255, np.uint8))
    monkeypatch.setattr(ocr.settings, "ocr_engine", "ocria")
    monkeypatch.setattr(ocria, "ocr_image", lambda img: list(OCRIA_WORDS))
    words = ocr.sheet_ocr(str(image))
    cache = tmp_path / "sheet_ocr.json"
    assert ocr.cache_path(str(image)) == str(cache)
    assert json.loads(cache.read_text()) == OCRIA_WORDS == words


def test_cached_words_are_read_without_running_any_engine(tmp_path, monkeypatch):
    image = tmp_path / "sheet.png"
    cv2.imwrite(str(image), np.full((30, 40, 3), 255, np.uint8))
    (tmp_path / "sheet_ocr.json").write_text(json.dumps(PADDLE_WORDS))

    def boom(*a, **k):
        raise AssertionError("an engine ran although the cache holds the sheet")

    monkeypatch.setattr(ocria, "ocr_image", boom)
    monkeypatch.setattr(ocr, "paddle_image", boom)
    monkeypatch.setattr(ocr.settings, "ocr_engine", "ocria")
    assert ocr.sheet_ocr(str(image)) == PADDLE_WORDS


def test_paddle_cache_written_by_the_default_engine_keeps_its_shape(tmp_path, monkeypatch):
    image = tmp_path / "scan.png"
    cv2.imwrite(str(image), np.full((30, 40, 3), 255, np.uint8))
    monkeypatch.setattr(ocr, "paddle_image", lambda img: list(PADDLE_WORDS))
    monkeypatch.setattr(ocr.settings, "ocr_engine", "paddle")
    assert ocr.sheet_ocr(str(image)) == PADDLE_WORDS
    assert json.loads((tmp_path / "scan_ocr.json").read_text()) == PADDLE_WORDS
