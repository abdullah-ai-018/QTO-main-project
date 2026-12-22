"""What a room gets when the drawings do not say it: the flooring estimator's standing rules.

Flooring is read from the FINISH PLAN and the ROOM FINISH SCHEDULE. Those name a floor code, a base code and a wall code
per room (on a real set: `CS-01S` floor, `FTB-01` base, `PT-01` wall). Where a room is missing from the schedule, the
estimator still has to price it, and these are the rules they apply by hand. The rules live here so the tool applies the
same ones, and so changing one is a one-line change reviewed by the estimator.

Nothing here is decided quietly. Every answer carries `source`: PLAN when the drawings said it, DEFAULT when a rule
filled a gap. A DEFAULT is the caller's cue to raise an open question (`trades/flooring/questions.py`), because a
guessed finish that nobody checks is how a bid goes wrong.

Source: the project's civil estimator, December 2026. Unverified points are marked in the constants below."""

from dataclasses import dataclass

PLAN = "plan"        # the finish schedule or the finish plan said it
DEFAULT = "default"  # a rule below filled the gap; the estimator must confirm it

# Rooms the estimator treats as wet: tiled floor, tile up the walls, and no wall base. "Restroom" and "washroom" are the
# same room in this estimator's words. Matched as whole words against the room name, so "STORAGE" never becomes wet.
WET_ROOM_WORDS = ("restroom", "washroom", "toilet", "bathroom", "bath", "wc", "lavatory", "shower", "locker")

# The floor of a wet room, when the schedule is silent.
WET_ROOM_FLOOR = "porcelain tile"

# Any other room the schedule does not cover. NOT a blanket default: a room whose finish IS scheduled keeps its own.
UNSCHEDULED_FLOOR = "sealed concrete"

# Wall base: 4 inches high, everywhere there is flooring except wet rooms. Measured in LF around the room.
WALL_BASE_HEIGHT_IN = 4

# What the schedule most often means when it asks for a 4" base without naming the product. Institutional master specs
# (09 65 13) converge on this. UNVERIFIED as a national default, and thermoset rubber (TS) against thermoplastic vinyl
# (TV) is a real cost difference, so this is always confirmed, never priced quietly. Cove sits against hard flooring;
# carpet usually takes straight base instead, which the estimator decides.
WALL_BASE_DEFAULT_MATERIAL = 'rubber cove base, ASTM F1861 Type TS, 4"'

# A threshold at an exterior door is counted per opening, not measured: one piece is cut to the door, and the labour is
# per opening. It normally sits in the door hardware package, not the flooring bid (a stone saddle is the exception and
# goes with the tile work), so the tool counts them and marks them out of scope until the estimator says otherwise.
EXTERIOR_THRESHOLD_SCOPE = "Division 08 door hardware, unless the specification puts it in flooring"

# Tile up the wall of a wet room. The schedule usually gives the height; when it does not, the estimator picks one of
# these three. The tool offers them and never picks for the estimator.
WALL_TILE_HEIGHTS_FT = ((5.0, "5'-0\""), (6 + 8 / 12, "6'-8\""), (7.0, "7'-0\""))

# How each flooring item is bought and billed. Everything is measured except the threshold, which is counted.
UNITS = {"floor": "SF", "wall_base": "LF", "wall_tile": "SF", "transition_strip": "LF", "exterior_threshold": "EA",
         "porcelain_tile": "SF", "carpet_tile": "SF", "lvt": "SF", "vct": "SF", "sheet_vinyl": "SF",
         "sealed_concrete": "SF", "walk_off_mat": "SF", "floor_prep": "SF", "underlayment": "SF",
         "moisture_mitigation": "SF", "stair_nosing": "LF", "stair_tread": "EA"}

# What a flooring estimator draws on a plan. Each one is one of the three shapes the viewer already knows, so flooring
# needs no new drawing tool: an area is filled or traced, a run is traced along a wall or along the transition line the
# finish plan draws, and a threshold is clicked once per door. The screen offers these when a condition is created.
CONDITION_TYPES = (
    {"key": "floor", "label": "Floor finish", "kind": "area", "unit": UNITS["floor"], "color": "#16a34a",
     "hint": "The floor of one room or area. Fill the room or trace it."},
    {"key": "porcelain_tile", "label": "Porcelain tile", "kind": "area", "unit": UNITS["porcelain_tile"], "color": "#0d9488",
     "hint": "Porcelain or ceramic floor tile. Restroom floors use this."},
    {"key": "carpet_tile", "label": "Carpet tile", "kind": "area", "unit": UNITS["carpet_tile"], "color": "#2563eb",
     "hint": "Carpet tile rooms."},
    {"key": "lvt", "label": "LVT / LVP", "kind": "area", "unit": UNITS["lvt"], "color": "#b45309",
     "hint": "Luxury vinyl tile or plank."},
    {"key": "vct", "label": "VCT", "kind": "area", "unit": UNITS["vct"], "color": "#65a30d",
     "hint": "Vinyl composition tile."},
    {"key": "sheet_vinyl", "label": "Sheet vinyl", "kind": "area", "unit": UNITS["sheet_vinyl"], "color": "#0284c7",
     "hint": "Sheet vinyl or linoleum."},
    {"key": "sealed_concrete", "label": "Sealed concrete", "kind": "area", "unit": UNITS["sealed_concrete"], "color": "#64748b",
     "hint": "Only where no floor finish is scheduled."},
    {"key": "walk_off_mat", "label": "Walk-off mat", "kind": "area", "unit": UNITS["walk_off_mat"], "color": "#7c2d12",
     "hint": "Entrance mat or carpet at a door."},
    {"key": "wall_base", "label": "Wall base", "kind": "linear", "unit": UNITS["wall_base"], "color": "#0891b2",
     "hint": f'{WALL_BASE_HEIGHT_IN}" base around the room, minus door openings. Not used in restrooms.'},
    {"key": "transition_strip", "label": "Transition strip", "kind": "linear", "unit": UNITS["transition_strip"],
     "color": "#f59e0b", "hint": "Where two floor materials meet: trace the transition line on the finish plan."},
    # Traced along the wall like a base, then multiplied by the tile height: a plan shows a wall from above, so filling
    # an area here would measure the floor and call it tile.
    {"key": "wall_tile", "label": "Wall tile", "kind": "linear", "unit": UNITS["wall_tile"], "color": "#7c3aed",
     "hint": "Trace along the tiled walls. The length times the tile height you pick gives the square feet."},
    {"key": "exterior_threshold", "label": "Exterior threshold", "kind": "count",
     "unit": UNITS["exterior_threshold"], "color": "#dc2626",
     "hint": "One per exterior door. Usually door hardware scope, so confirm before pricing it."},
    {"key": "stair_tread", "label": "Stair tread", "kind": "count", "unit": UNITS["stair_tread"], "color": "#9333ea",
     "hint": "One per tread."},
    {"key": "stair_nosing", "label": "Stair nosing", "kind": "linear", "unit": UNITS["stair_nosing"], "color": "#c026d3",
     "hint": "Trace the front edge of the treads."},
    {"key": "floor_prep", "label": "Floor prep", "kind": "area", "unit": UNITS["floor_prep"], "color": "#a16207",
     "hint": "Patching or levelling under a finish."},
    {"key": "underlayment", "label": "Underlayment", "kind": "area", "unit": UNITS["underlayment"], "color": "#475569",
     "hint": "Sound or crack-isolation layer under a finish."},
    {"key": "moisture_mitigation", "label": "Moisture mitigation", "kind": "area", "unit": UNITS["moisture_mitigation"], "color": "#1d4ed8",
     "hint": "Moisture barrier on the slab."},
)


@dataclass(frozen=True)
class Finish:
    """One decision about one room: what it is, where it came from, and why."""

    value: str | float
    source: str
    why: str

    @property
    def from_plan(self) -> bool:
        return self.source == PLAN

    @property
    def needs_confirming(self) -> bool:
        """A default is a question for the estimator, not an answer."""
        return self.source == DEFAULT


def _words(room_name: str) -> set[str]:
    """The room name as lowercase words, so "RESTROOM-102", "Rest Rooms" and "W.C." all read as a restroom."""
    text = (room_name or "").lower().replace("w.c.", " wc ")
    words = "".join(c if c.isalpha() else " " for c in text).split()
    joined = " ".join(words).replace("rest room", "restroom").replace("wash room", "washroom").split()
    return {w[:-1] if w.endswith("s") and w[:-1] in WET_ROOM_WORDS else w for w in joined}


def is_wet_room(room_name: str) -> bool:
    """True for a restroom, washroom or similar: tiled floor, tiled walls, no wall base. A store room for restroom
    supplies is not one."""
    words = _words(room_name)
    return bool(words & set(WET_ROOM_WORDS)) and "storage" not in words


def floor_finish(room_name: str, scheduled: str | None = None) -> Finish:
    """The floor of one room. The schedule wins; otherwise a wet room is tiled and anything else is sealed concrete."""
    if scheduled and scheduled.strip():
        return Finish(scheduled.strip(), PLAN, "from the room finish schedule")
    if is_wet_room(room_name):
        return Finish(WET_ROOM_FLOOR, DEFAULT, "restroom with no scheduled floor finish")
    return Finish(UNSCHEDULED_FLOOR, DEFAULT, "no floor finish scheduled for this room")


def wall_base(room_name: str, scheduled: str | None = None) -> Finish | None:
    """The wall base of one room in LF, or None where the estimator uses none at all (wet rooms: tile goes up the wall).

    The height is 4 in unless the schedule says otherwise; the material comes from the schedule, and a missing material
    is a question, never a guess."""
    if is_wet_room(room_name):
        return None
    if scheduled and scheduled.strip():
        return Finish(scheduled.strip(), PLAN, "from the room finish schedule")
    return Finish(WALL_BASE_DEFAULT_MATERIAL, DEFAULT,
                  "every floor gets a base; the schedule does not name the material, and rubber against vinyl is a "
                  "price difference the estimator decides")


def wall_tile_height_ft(room_name: str, scheduled_ft: float | None = None) -> Finish | None:
    """How far tile runs up a wet room's wall, in feet. None outside wet rooms.

    With no height on the drawings the estimator chooses one of WALL_TILE_HEIGHTS_FT, so the tool returns the first as a
    starting point and marks it DEFAULT: the review screen offers all three."""
    if not is_wet_room(room_name):
        return None
    if scheduled_ft:
        return Finish(float(scheduled_ft), PLAN, "height given on the drawings")
    height, label = WALL_TILE_HEIGHTS_FT[0]
    choices = ", ".join(text for _, text in WALL_TILE_HEIGHTS_FT)
    return Finish(height, DEFAULT, f"no tile height on the drawings; estimator picks {choices} (showing {label})")


def exterior_threshold(shown_on_finish_plan: bool = False) -> Finish:
    """The saddle at one exterior door, counted per opening.

    Shown on the finish plan it is the flooring contractor's; otherwise it belongs to the door hardware package and
    pricing it here would double-count the job, so the tool counts it and leaves it out until the estimator rules."""
    if shown_on_finish_plan:
        return Finish("exterior threshold", PLAN, "drawn on the finish plan, so it is in the flooring scope")
    return Finish("exterior threshold", DEFAULT, f"counted but left out of the bid: {EXTERIOR_THRESHOLD_SCOPE}")


def needs_transition(floor_a: str | None, floor_b: str | None) -> bool:
    """True where two different floor materials meet, which is where a transition strip is measured (LF).

    Transitions sit at door openings and at the room breaks the finish plan draws as a transition line. Two rooms with
    the same finish need none, and a room next to an unknown finish is left for the estimator rather than assumed."""
    if not floor_a or not floor_b:
        return False
    return floor_a.strip().casefold() != floor_b.strip().casefold()
