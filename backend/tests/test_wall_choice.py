"""Wall choice: one cheap Gemini call picks the candidate wall a tag names (provider stubbed, no network)."""

import io

import pytest
from PIL import Image

from app.services.ai import wall_choice
from app.services.ai.llm import AIError

CANDS = [{"boundaries": [], "centerline": [[100, 100], [600, 100]]},
         {"boundaries": [], "centerline": [[100, 400], [100, 1900]]}]
USAGE = {"model": "m", "calls": 1, "input_tokens": 10, "output_tokens": 5}


def run(monkeypatch, answer, size=(3000, 2500)):
    sent = {}

    def fake(system, prompt, schema, images, need="walls", max_output_tokens=None):
        sent.update(images=images, prompt=prompt, need=need, max=max_output_tokens)
        return answer, USAGE

    monkeypatch.setattr(wall_choice.vp, "ask_gemini", fake)
    return wall_choice.choose_wall(Image.new("RGB", size, "white"), [300, 200, 360, 260], "WT-10", CANDS), sent


def test_valid_choice_is_zero_based(monkeypatch):
    (idx, usage), sent = run(monkeypatch, {"choice": 2, "confidence": .9, "reason": "x"})
    assert idx == 1 and usage == USAGE and sent["max"] and sent["need"] is None and "WT-10" in sent["prompt"]


def test_zero_means_none(monkeypatch):
    (idx, usage), _ = run(monkeypatch, {"choice": 0, "confidence": .2, "reason": "x"})
    assert idx is None and usage == USAGE


@pytest.mark.parametrize("answer", [{"choice": 3, "confidence": .5, "reason": ""}, {"choice": -1},
                                    {"choice": "1"}, {"choice": 1.0}, {"choice": True}, {"reason": "x"},
                                    {"choice": 1, "confidence": 5}])
def test_bad_output_raises_with_usage(monkeypatch, answer):
    with pytest.raises(AIError) as exc:
        run(monkeypatch, answer)
    assert exc.value.usage["calls"] == 1


def test_image_is_small_png(monkeypatch):
    _, sent = run(monkeypatch, {"choice": 1, "confidence": 1, "reason": ""})
    assert len(sent["images"]) == 1
    img = Image.open(io.BytesIO(sent["images"][0]))
    assert img.format == "PNG" and max(img.size) <= 900
