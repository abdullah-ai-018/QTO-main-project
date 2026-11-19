"""Drywall types from the legend and tag traces: the offline rules. No API calls."""
from types import SimpleNamespace

from app.services.ai import drywall_types
from app.services.ai.wall_trace import apply_traces, settle


def wall(cid=None, tag=None, length=10.0):
    return {"points": [[0, 0], [100, 0]], "length_ft": length, "classification_id": cid, "tag": tag,
            "tag_at": [50, 10] if tag else None}


def decision(i, verdict="wall", cid=None):
    return {"index": i, "verdict": verdict, "why": "round 1", "classification_id": cid, "votes": []}


def test_gemini_audit_confirms_claude_trace():
    walls = [wall("t2", "2", 8), wall(length=5), wall(length=3)]
    t = settle(walls, 0, {"segments": [0, 1, 9], "confidence": "high"},
               {"agree": True, "door_opening_respected": True, "confidence": "high"},
               {0, 1, 2}, "c", "g")
    assert t["verdict"] == "wall"
    assert t["segments"] == [0, 1]  # 9 is not on the image: dropped
    assert t["length_ft"] == 13  # from the vector segments, never from the model
    assert "audit confirmed" in t["why"]


def test_gemini_audit_correction_wins_and_seed_always_included():
    walls = [wall("t2", "2"), wall(), wall()]
    t = settle(walls, 0, {"segments": [0, 1]},
               {"agree": False, "segments": [2], "confidence": "high", "audit_reason": "segment 1 crosses door"},
               {0, 1, 2}, "c", "g")
    assert t["verdict"] == "wall" and t["segments"] == [0, 2]
    assert "corrected" in t["why"]


def test_unsure_or_missing_check_goes_to_review():
    walls = [wall("t2", "2"), wall()]
    unsure = settle(walls, 0, {"segments": [0, 1], "confidence": "low"}, {"agree": True, "confidence": "low"}, {0, 1}, "c", "g")
    missing = settle(walls, 0, {"segments": [0, 1], "confidence": "medium"}, None, {0, 1}, "c", "g")
    assert unsure["verdict"] == missing["verdict"] == "review"


def test_apply_traces_sets_type_and_keeps_first_round_doubts():
    walls = [wall("t2", "2"), wall(), wall()]
    decisions = [decision(0), decision(1, "not_wall"), decision(2)]
    t = settle(walls, 0, {"segments": [0, 1, 2], "confidence": "high"},
               {"agree": True, "confidence": "high"}, {0, 1, 2}, "c", "g")
    apply_traces(decisions, [t], walls, {})
    assert decisions[0]["verdict"] == "wall" and decisions[0]["classification_id"] == "t2"
    assert decisions[1]["verdict"] == "review"  # round 1 said not a wall: a person decides
    assert decisions[2]["verdict"] == "wall" and decisions[2]["trace"][0]["tag"] == "2"


def test_segment_claimed_by_two_types_goes_to_review():
    walls = [wall("a", "1"), wall(), wall("b", "3")]
    ok = {"agree": True, "confidence": "high"}
    t1 = settle(walls, 0, {"segments": [0, 1]}, ok, {0, 1, 2}, "c", "g")
    t2 = settle(walls, 2, {"segments": [1, 2]}, ok, {0, 1, 2}, "c", "g")
    decisions = [decision(i) for i in range(3)]
    apply_traces(decisions, [t1, t2], walls, {})
    assert decisions[1]["verdict"] == "review"


def test_tag_of_non_drywall_type_becomes_not_drywall():
    walls = [wall("cmu", "3"), wall()]
    decisions = [decision(0), decision(1)]
    apply_traces(decisions, [], walls, {"cmu": ("3", 0.06)})
    assert decisions[0]["verdict"] == "not_drywall" and "6%" in decisions[0]["why"]
    assert decisions[1]["verdict"] == "wall"


def test_drywall_types_threshold_and_manual_kept(monkeypatch):
    monkeypatch.setattr(drywall_types.settings, "ai_mock", True)
    gwb = SimpleNamespace(id="1", kind="linear", tag="1", name="Wall 1", notes='5/8" Type X GWB each side',
                          drywall_proof=None, is_drywall=None, drywall_prob=None)
    cmu = SimpleNamespace(id="2", kind="linear", tag="3", name="Wall 3", notes="8in CMU", drywall_proof=None,
                          is_drywall=None, drywall_prob=None)
    hand = SimpleNamespace(id="3", kind="linear", tag="4", name="Wall 4", notes="CMU", drywall_proof={"manual": True},
                           is_drywall=True, drywall_prob=None)
    out = drywall_types.decide([gwb, cmu, hand], "me@example.com")
    assert gwb.is_drywall is True and gwb.drywall_proof["legend_line"].endswith("GWB each side")
    assert cmu.is_drywall is False
    assert hand.is_drywall is True and out["manual"] == 1  # a hand decision is never overwritten


def test_drywall_types_middle_probability_stays_undecided(monkeypatch):
    monkeypatch.setattr(drywall_types.settings, "ai_mock", True)
    vague = SimpleNamespace(id="5", kind="linear", tag="A1", name="A1 partition", notes="", drywall_proof=None,
                            is_drywall=None, drywall_prob=None)
    drywall_types.decide([vague], "me@example.com")  # mock gives 0.5: no board words, no masonry words
    assert vague.is_drywall is None and vague.drywall_prob == 0.5


def test_gemini_gets_a_thinking_level(monkeypatch):
    """Without one, Gemini spent the whole output budget thinking and returned no audit."""
    from app.services.ai import vision_providers as vp

    monkeypatch.setattr(vp.settings, "gemini_thinking_level", "low")
    assert vp.gemini_generation_config() == {"max_output_tokens": 16000, "thinking_level": "low"}
    monkeypatch.setattr(vp.settings, "gemini_thinking_level", "")
    assert "thinking_level" not in vp.gemini_generation_config()
