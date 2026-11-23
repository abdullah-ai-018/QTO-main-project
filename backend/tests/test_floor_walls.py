"""Floor plan style groups and the Gemini judge, on a generated vector page. Gemini is stubbed: no network."""

import fitz
import pytest
from PIL import Image

from app.services.ai import llm, wall_judge
from app.services.detection import floor_walls

DPI, PPF, K = 150, 28.125, 150 / 72


def _page() -> fitz.Page:
    """Two heavy 22 ft walls (6 in thick), plus two thin 4 ft double lines that stand for fixtures."""
    page = fitz.open().new_page(width=600, height=400)
    shape = page.new_shape()
    for y in (100, 106.75, 300, 306.75):
        shape.draw_line((50, y), (450, y))
    shape.finish(width=1.3, color=(0, 0, 0))
    shape.commit()
    thin = page.new_shape()
    for y in (200, 203.5):
        thin.draw_line((100, y), (160, y))
        thin.draw_line((300, y), (360, y))
    thin.finish(width=0.3, color=(0, 0, 0))
    thin.commit()
    return page


def test_styles_separate_heavy_long_walls_from_thin_short_pieces():
    walls = floor_walls.candidate_walls(_page(), DPI, PPF)
    groups = floor_walls.style_groups(walls, PPF)
    assert len(groups) >= 2
    assert groups[0].key[0] >= 1.2 and groups[0].key[3] == "long"        # the biggest group is the heavy pen
    assert any(g.key[0] <= 0.4 and g.key[3] == "short" for g in groups)  # the fixtures sit in their own group
    assert groups[0].total_ft > 20


def test_region_keeps_only_walls_inside_the_box():
    inside = [0, 0, 600 * K, 150 * K]  # the top wall pair only
    walls = floor_walls.candidate_walls(_page(), DPI, PPF, inside)
    assert walls and all(w.endpoints()[0][1] < 150 * K for w in walls)


def test_outline_and_boundary_cover_the_walls():
    walls = floor_walls.candidate_walls(_page(), DPI, PPF)
    shape, hull = floor_walls.outline(walls), floor_walls.boundary(walls, PPF)
    assert shape is not None and hull.contains(shape.centroid)
    assert floor_walls.outline([]) is None and floor_walls.boundary([], PPF) is None


def test_montage_is_numbered_close_ups():
    walls = floor_walls.candidate_walls(_page(), DPI, PPF)
    group = floor_walls.style_groups(walls, PPF)[0]
    with Image.new("RGB", (int(600 * K), int(400 * K)), "white") as image:
        sheet = floor_walls.montage(image, floor_walls.examples(group))
    assert sheet.height == floor_walls.TILE_PX and sheet.width >= floor_walls.TILE_PX


def _stub(monkeypatch, verdicts, box=None, tokens=(1000, 50)):
    """Gemini stand-in: the first call returns the floor plan box, later ones the next verdict (True or False)."""
    verdicts = list(verdicts)
    seen = []

    def fake(system, prompt, schema, images, need=None, max_output_tokens=None):
        seen.append(schema)
        usage = {"model": "stub", "input_tokens": tokens[0], "output_tokens": tokens[1], "calls": 1}
        if schema is wall_judge.BOX_SCHEMA:
            return box or {"x0": 0, "y0": 0, "x1": 1000, "y1": 1000, "reason": "whole page"}, usage
        flag = verdicts.pop(0)
        return {"crops": [{"n": n, "is_wall": flag, "what": "wall" if flag else "counter"} for n in (1, 2, 3, 4)]}, usage

    monkeypatch.setattr(wall_judge.vp, "ask_gemini", fake)
    return seen


def test_only_accepted_style_groups_become_walls(monkeypatch):
    seen = _stub(monkeypatch, [True, False, False])
    page = _page()
    with Image.new("RGB", (int(600 * K), int(400 * K)), "white") as image:
        result = wall_judge.trace_floor_walls(page, image, DPI, PPF)
    accepted = [g for g in result.groups if g["accepted"]]
    assert len(accepted) == 1 and 0 < len(result.walls) <= accepted[0]["walls"]  # then only the main building remains
    assert result.budget.calls == len(seen) == 1 + len(result.groups)
    assert not result.stopped_early


def test_run_stops_cleanly_at_the_budget_cap(monkeypatch):
    seen = _stub(monkeypatch, [True] * 5, tokens=(200_000, 1_000))  # one call already costs more than the cap
    page = _page()
    with Image.new("RGB", (int(600 * K), int(400 * K)), "white") as image:
        result = wall_judge.trace_floor_walls(page, image, DPI, PPF, wall_judge.Budget(cap_usd=0.05))
    assert result.stopped_early and "cap" in result.stopped_early
    assert len(seen) == 1  # no call after the cap was reached


def test_an_invalid_floor_plan_box_is_rejected(monkeypatch):
    _stub(monkeypatch, [], box={"x0": 900, "y0": 0, "x1": 100, "y1": 500, "reason": "backwards"})
    with Image.new("RGB", (800, 600), "white") as image:
        with pytest.raises(llm.AIError):
            wall_judge.locate_floor_plan(image, wall_judge.Budget())


def test_a_group_with_a_single_wall_can_be_accepted(monkeypatch):
    def fake(system, prompt, schema, images, need=None, max_output_tokens=None):
        return {"crops": [{"n": 1, "is_wall": True, "what": "wall"}]}, {"model": "stub", "input_tokens": 10, "output_tokens": 5}

    monkeypatch.setattr(wall_judge.vp, "ask_gemini", fake)
    walls = floor_walls.candidate_walls(_page(), DPI, PPF)
    group = floor_walls.StyleGroup(key=("x",) * 4, walls=walls[:1], ppf=PPF)
    with Image.new("RGB", (int(600 * K), int(400 * K)), "white") as image:
        assert wall_judge.judge_group(image, group, wall_judge.Budget())["accepted"]


def test_main_body_drops_a_separate_far_piece():
    page = _page()
    shape = page.new_shape()
    for y in (20, 26.75):  # a wall pair far above the building, like a railing detail
        shape.draw_line((500, y), (580, y))
    shape.finish(width=1.3, color=(0, 0, 0))
    shape.commit()
    walls = floor_walls.candidate_walls(page, DPI, PPF)
    body = floor_walls.main_body(walls, PPF)
    assert 0 < len(body) < len(walls)
    assert all(w.endpoints()[0][1] > 60 * K for w in body)


def test_lines_on_printed_text_are_not_walls():
    page = _page()
    page.insert_text((240, 106), "ROOM", fontsize=8)  # printed on the middle of the top wall
    walls = floor_walls.candidate_walls(page, DPI, PPF)
    kept = floor_walls.drop_text_frames(walls, floor_walls.text_boxes(page, DPI))
    assert len(kept) < len(walls)
