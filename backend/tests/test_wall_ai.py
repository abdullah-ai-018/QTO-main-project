"""AI wall check, offline parts: how votes become a verdict, how walls are tiled for the models,
and how loose model JSON is read. No API calls."""
import pytest

from app.services.ai.vision_providers import AIError, _conf, _json_from_text
from app.services.ai.wall_ai import combine, plan_tiles


def vote(is_wall=True, drywall=True, tag=None, conf="high", provider="p1"):
    return {"is_wall": is_wall, "is_drywall": drywall, "type_tag": tag, "confidence": conf, "reason": "r"}, provider


def decide(votes, geo_type=None, tags=None):
    answers = {}
    for a, p in votes:
        answers.setdefault(p, {})[0] = a
    w = {"points": [[0, 0], [100, 0]], "classification_id": geo_type}
    return combine([w], answers, {}, tags or {"a1": "id-a1", "b1": "id-b1"}, [0])[0]


@pytest.mark.parametrize("votes,verdict", [
    ([], "review"),  # nobody answered
    ([vote(provider="a"), vote(provider="b")], "wall"),
    ([vote(provider="a"), vote(is_wall=False, provider="b")], "review"),  # disagree on wall
    ([vote(is_wall=False, provider="a"), vote(is_wall=False, provider="b")], "not_wall"),
    ([vote(is_wall=False, conf="medium")], "review"),  # one model, not high: a person decides
    ([vote(is_wall=False, conf="high")], "not_wall"),
    ([vote(drywall=False, provider="a"), vote(drywall=False, provider="b")], "not_drywall"),
    ([vote(provider="a"), vote(drywall=False, provider="b")], "review"),  # disagree on scope
    ([vote(conf="low", provider="a"), vote(provider="b")], "review"),  # someone unsure
])
def test_votes_to_verdict(votes, verdict):
    assert decide(votes)["verdict"] == verdict


def test_type_from_ai_tag_and_conflicts():
    assert decide([vote(tag="A1", provider="a"), vote(tag="a1", provider="b")])["classification_id"] == "id-a1"
    assert decide([vote(tag="A1", provider="a"), vote(tag="B1", provider="b")])["verdict"] == "review"
    d = decide([vote(tag="B1", provider="a"), vote(tag="B1", provider="b")], geo_type="id-a1")
    assert d["verdict"] == "review" and d["classification_id"] == "id-a1"  # printed tag beats the AI


def test_not_wall_drops_the_type():
    assert decide([vote(is_wall=False, provider="a"), vote(is_wall=False, provider="b")], geo_type="id-a1")[
        "classification_id"] is None


def test_tiles_cover_every_wall_once_inside_the_sheet():
    walls = [{"points": [[x, y], [x + 150, y]]} for x in range(0, 5000, 400) for y in range(0, 3000, 500)]
    tiles = plan_tiles(walls, list(range(len(walls))), None, (5400, 3600))
    ids = [i for _, chunk in tiles for i in chunk]
    assert sorted(ids) == list(range(len(walls)))
    for (x0, y0, x1, y1), chunk in tiles:
        assert 0 <= x0 < x1 <= 5400 and 0 <= y0 < y1 <= 3600
        for i in chunk:
            (ax, ay), (bx, by) = walls[i]["points"]
            assert x0 <= min(ax, bx) and max(ax, bx) <= x1 and y0 <= ay <= y1


def test_model_json_in_prose_or_fence_is_read():
    assert _json_from_text('Sure!\n```json\n{"walls": [{"n": 1}]}\n```', "X")["walls"] == [{"n": 1}]
    with pytest.raises(AIError, match="invalid JSON"):
        _json_from_text("no json here", "X")
    with pytest.raises(AIError, match="wrong shape"):
        _json_from_text('{"answer": 1}', "X")


@pytest.mark.parametrize("p,c", [(0.95, "high"), (0.05, "high"), (0.8, "medium"), (0.6, "low")])
def test_probability_to_confidence(p, c):
    assert _conf(p) == c


def test_jev_splits_walls_into_small_batches(monkeypatch):
    from app.services.ai import vision_providers as vp
    seen = []

    def fake(context, ids, tags, images):
        seen.append(list(ids))
        return {"walls": [{"n": i} for i in ids]}, {"model": "m", "input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(vp, "_ask_jev_batch", fake)
    out, usage = vp.ask_jev("ctx", list(range(20)), [], [b""])
    assert all(len(b) <= vp.JEV_BATCH for b in seen)
    assert sorted(i for b in seen for i in b) == list(range(20))
    assert [w["n"] for w in out["walls"]] == list(range(20))
    assert usage["input_tokens"] == len(seen)


def test_cut_off_answer_is_retried_on_each_half():
    from app.services.ai import llm
    from app.services.ai.wall_ai import ask_split

    asked = []

    def ask_ids(ids):
        asked.append(list(ids))
        if len(ids) > 10:  # the model runs out of output room on big tiles
            raise llm.AnswerCutOff("cut off")
        return {"walls": [{"n": i} for i in ids]}, {"model": "m", "input_tokens": 10, "output_tokens": len(ids)}

    out, usage = ask_split(ask_ids, list(range(30)))
    assert sorted(w["n"] for w in out["walls"]) == list(range(30))
    assert asked[0] == list(range(30)) and all(len(a) <= 10 for a in asked if a not in (list(range(30)), list(range(15)), list(range(15, 30))))
    assert usage["output_tokens"] == 30


def test_cut_off_on_a_tiny_tile_is_still_an_error():
    import pytest

    from app.services.ai import llm
    from app.services.ai.wall_ai import ask_split

    def ask_ids(ids):
        raise llm.AnswerCutOff("cut off")

    with pytest.raises(llm.AnswerCutOff):
        ask_split(ask_ids, [1, 2, 3])


def test_confident_second_look_settles_a_split_vote():
    from app.services.ai.wall_ai import _checker_decides

    w = {"classification_id": "t1"}
    claude = lambda **k: {"is_wall": True, "is_drywall": True, "type_id": None, "confidence": "medium", **k}  # noqa: E731
    assert _checker_decides(w, claude(is_wall=False), "review", "x", "t1")[0] == "not_wall"
    assert _checker_decides(w, claude(is_drywall=False, confidence="high"), "review", "x", "t1")[0] == "not_drywall"
    assert _checker_decides(w, claude(), "review", "x", "t1") == ("wall", "checker is sure it is a drywall wall", "t1")
    assert _checker_decides(w, claude(confidence="low", is_wall=False), "review", "x", "t1")[0] == "review"
    assert _checker_decides(w, claude(type_id="t2"), "review", "x", "t1")[0] == "review"  # contradicts the tag
