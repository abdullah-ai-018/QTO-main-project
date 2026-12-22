"""Waste, attic stock and room kind for flooring quantities.

Every number here, its source URL and whether it is sourced or assumed is listed in
docs/FLOORING_ESTIMATING_RULES.md. These are starting values: the project specification wins, and the estimator confirms
them. The estimator's standing rules stay in rules.py; this module does not change them."""

import re

# Percent added to the net quantity for cuts and breakage, keyed by every key of rules.UNITS.
# 0 for counted items, and for surface treatments measured in SF (their coverage allowance belongs to pricing).
WASTE_PCT: dict[str, float] = {
    "floor": 10,              # material not known yet
    "porcelain_tile": 10,     # straight lay; diagonal or patterned layouts run higher
    "wall_tile": 10,
    "carpet_tile": 5,
    "walk_off_mat": 5,        # treated as carpet tile
    "lvt": 8,
    "vct": 7,
    "sheet_vinyl": 10,        # check against a roll and seam layout
    "wall_base": 10,
    "transition_strip": 10,
    "stair_nosing": 10,
    "underlayment": 5,
    "sealed_concrete": 0,
    "floor_prep": 0,
    "moisture_mitigation": 0,
    "exterior_threshold": 0,
    "stair_tread": 0,
}

# Percent of the net (installed) quantity handed to the owner as spare material. It is its own line, with no waste on it.
ATTIC_STOCK_PCT: dict[str, float] = {
    "floor": 0,
    "porcelain_tile": 3,
    "wall_tile": 3,
    "carpet_tile": 5,
    "walk_off_mat": 5,
    "lvt": 2,
    "vct": 2,
    "sheet_vinyl": 2,
    "wall_base": 2,
    "transition_strip": 0,
    "stair_nosing": 0,
    "underlayment": 0,
    "sealed_concrete": 0,
    "floor_prep": 0,
    "moisture_mitigation": 0,
    "exterior_threshold": 0,
    "stair_tread": 0,
}

# Width to take off the wall base for a door whose width is not known: the common 3'-0" commercial leaf.
DOOR_WIDTH_DEFAULT_FT = 3.0

_RESTROOM_WORDS = frozenset({"restroom", "washroom", "toilet", "bathroom", "bath", "wc", "lavatory", "shower"})
_STORAGE_WORDS = frozenset({"storage"})


def _words(name: str) -> set[str]:
    """The room name as lowercase whole words, with plurals made singular and "rest room" joined."""
    text = (name or "").lower().replace("w.c.", " wc ")
    joined = " ".join(re.findall(r"[a-z]+", text)).replace("rest room", "restroom").replace("wash room", "washroom")
    singular = _RESTROOM_WORDS | {"locker"}
    return {w[:-1] if w.endswith("s") and w[:-1] in singular else w for w in joined.split()}


def room_kind(name: str) -> str:
    """"locker", "restroom" or "other". Locker is checked first: a locker room is counted on its own, not as a
    restroom, even when its name also says toilet or shower. A storage room is neither."""
    words = _words(name)
    if words & _STORAGE_WORDS:
        return "other"
    if "locker" in words:
        return "locker"
    if words & _RESTROOM_WORDS or words >= {"room"} and words & {"men", "mens", "women", "womens"}:
        return "restroom"
    return "other"


def order_quantity(key: str, net: float) -> tuple[float, float]:
    """(quantity with waste, attic stock) for one condition key, in that key's unit.

    Apply it to the project total of one material, then round up to cartons or rolls; rounding is not done here. An
    unknown key raises KeyError so a new condition cannot silently get no waste."""
    if net < 0:
        raise ValueError("a net quantity cannot be negative")
    with_waste = net * (100 + WASTE_PCT[key]) / 100
    attic_stock = net * ATTIC_STOCK_PCT[key] / 100
    return round(with_waste, 2), round(attic_stock, 2)
