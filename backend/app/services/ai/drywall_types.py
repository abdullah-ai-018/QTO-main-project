"""Drywall scope per wall type: decided once from the legend line, then kept on the wall type.

Jev answers one yes/no question per wall type with a probability. Above DRYWALL_MIN_PROB (85%) the type
is drywall; below NOT_DRYWALL_MAX_PROB (15%) it is not; in between it stays undecided (is_drywall None)
for the estimator, because a thin legend line should not drop real walls from the takeoff.
The legend line, the probability and the model are saved as proof. A decision made by hand
(is_drywall set in the wall type table) is never overwritten here.
"""

from datetime import datetime, timezone

from app.core.config import settings
from app.models import Classification
from app.services.ai import vision_providers as vp

DRYWALL_MIN_PROB = vp.DRYWALL_MIN_PROB
NOT_DRYWALL_MAX_PROB = 0.15
BOARD_WORDS = ("gwb", "gyp", "drywall", "type x", "sheetrock", "shaft", "board", "furring")
NOT_BOARD_WORDS = ("cmu", "masonry", "concrete", "brick", "block", "glass", "curtain")


def legend_line(c: Classification) -> str:
    return " ".join(x for x in (c.name.strip(), (c.notes or "").strip()) if x)[:400]


def mock_prob(line: str) -> float:
    """AI_MOCK: a keyword guess, so the flow can be tried without a key."""
    t = line.lower()
    if any(w in t for w in BOARD_WORDS):
        return 0.95
    return 0.05 if any(w in t for w in NOT_BOARD_WORDS) else 0.5


def decide(types: list[Classification], by: str) -> dict:
    """Ask Jev about every linear wall type not decided by hand. Updates the rows; the caller commits."""
    todo = [c for c in types if c.kind == "linear" and not (c.drywall_proof or {}).get("manual")]
    manual = sum(1 for c in types if c.kind == "linear" and (c.drywall_proof or {}).get("manual"))
    if not todo:
        return {"decided": 0, "manual": manual, "unanswered": [], "model": None}
    keys = {c.id: (c.tag.strip() or c.name.strip())[:60] for c in todo}
    legend = {keys[c.id]: legend_line(c) for c in todo}
    if settings.ai_mock:
        probs, usage = {k: mock_prob(v) for k, v in legend.items()}, {"model": "mock-jev"}
    else:
        probs, usage = vp.ask_jev_types(legend)
    now = datetime.now(timezone.utc).isoformat()
    unanswered = []
    for c in todo:
        p = probs.get(keys[c.id])
        if p is None:
            unanswered.append(keys[c.id])
            continue
        c.drywall_prob = round(p, 4)
        c.is_drywall = True if p > DRYWALL_MIN_PROB else False if p < NOT_DRYWALL_MAX_PROB else None
        c.drywall_proof = {"legend_line": legend[keys[c.id]], "prob": round(p, 4), "threshold": DRYWALL_MIN_PROB,
                           "model": usage.get("model"), "by": by, "at": now}
    return {"decided": len(todo) - len(unanswered), "manual": manual, "unanswered": unanswered,
            "model": usage.get("model")}
