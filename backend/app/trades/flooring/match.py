"""Step 8: give each room its floor, base and wall finish, and say how sure that is.

The drawings win. A standing rule of the estimator's fills a gap only, is marked "default" and is flagged, so nothing
assumed ever reads as something printed."""

import re

from app.trades.flooring import rules
from app.trades.flooring.contract import Room, RoomFinish, ScheduleResult, ScheduleRow
from app.trades.flooring.estimating import room_kind

PLAN, DEFAULT, NONE = "plan", "default", "none"


def _number(text: str) -> str:
    """A room number as it can be compared: "007A", "7a" and "07-A" are the same room."""
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper()).lstrip("0")


def _name(text: str) -> str:
    text = re.sub("['\u2019`]", "", (text or "").upper())  # "JANITOR'S" and "JANITORS" are one room
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", text).split())


SAME_WORDS = {"BATHROOM": "BATH", "BEDRM": "BEDROOM", "BR": "BEDROOM", "VEST": "VESTIBULE", "CORR": "CORRIDOR",
              "STAIRS": "STAIR", "TOILETS": "TOILET", "CLOS": "CLOSET", "ELEC": "ELECTRICAL", "MECH": "MECHANICAL"}


def _kinds(name: str) -> set[str]:
    """The kinds of room a name stands for: "VESTIBULE/ LOBBY" is two, "BEDROOM #1" is a bedroom."""
    out = set()
    for part in re.split(r"[/,&]| AND ", (name or "").upper()):
        words = [SAME_WORDS.get(w, w) for w in _name(part).split() if not w.isdigit()]
        if words:
            out.add(" ".join(words))
    return out


def _row_for(room: Room, rows: list[ScheduleRow]) -> tuple[ScheduleRow | None, str]:
    """The schedule row of a room: by its number, else by its name when only one row (or identical rows) carry it."""
    number, name = _number(room.number), _name(room.name)
    if number:
        mine = [r for r in rows if _number(r.room_number) == number]
        if mine:
            named = [r for r in mine if _name(r.room_name) == name]
            picked = named or mine
            if len({(r.floor, r.base, r.wall) for r in picked}) == 1:
                return picked[0], ""
            return None, f"Room number {room.number} is scheduled more than once with different finishes."
    if name:
        mine = [r for r in rows if _name(r.room_name) == name]
        # A schedule by kind of room has no numbers: "BATH" covers every bathroom.
        mine = mine or [r for r in rows if not _number(r.room_number) and _kinds(r.room_name) & _kinds(room.name)]
        if mine and len({(r.floor, r.base, r.wall) for r in mine}) == 1:
            return mine[0], ""
        if mine:
            return None, f"Several scheduled rooms are called {room.name}, with different finishes."
    return None, ""


NO_FINISH = re.compile(r"^(?:-+|N/?A|NONE|NOT APPLICABLE)\.?$", re.I)
UNDECIDED = re.compile(r"^(?:T\.?B\.?D\.?|TO BE DETERMINED)$", re.I)
EXISTING = re.compile(r"^(?:ETR|EXIST(?:ING)?(?: TO REMAIN)?|EXIST\.?)\.?$", re.I)


def _cell(text: str) -> tuple[str, str]:
    """(finish, why there is none): "none" when the drawings say there is none, "existing" when it stays as it is."""
    text = text.strip()
    if NO_FINISH.match(text):
        return "", "none"
    if UNDECIDED.match(text):
        return "", "undecided"
    if EXISTING.match(text):
        return "", "existing"
    return text, ""


def _is_wall_finish(text: str, legend: dict[str, str]) -> bool:
    """True when every code printed is one the legend calls wall work and not a base."""
    meanings = [legend.get(re.sub(r"\s+", "", code.upper()), "").upper() for code in re.split(r"[/,&+]", text)]
    return all("WALL" in m and "BASE" not in m for m in meanings)


def match_rooms(rooms: list[Room], schedule: ScheduleResult) -> list[RoomFinish]:
    out = []
    for room in rooms:
        kind = room_kind(room.name)
        row, problem = _row_for(room, schedule.rows)
        flags = list(room.flags)
        if problem:
            flags.append(problem)
        elif row is None and schedule.rows:
            flags.append("This room is not in the finish schedule.")
        elif not schedule.rows:
            flags.append("No finish schedule or room tags were read on this set.")

        scheduled_floor, no_floor = _cell(row.floor) if row else ("", "")
        scheduled_base, no_base = _cell(row.base) if row else ("", "")
        sure = 1.0
        mine, theirs = _name(room.name), _name(row.room_name) if row else ""
        if mine and theirs and mine not in theirs and theirs not in mine:
            flags.append(f"The schedule calls room {room.number} {row.room_name}: check it is the same room.")
            sure = 0.5

        if no_floor:
            floor, floor_source = "", PLAN
            flags.append({"existing": "Existing floor to remain: nothing is priced for it.",
                          "undecided": "The floor finish is not decided yet (TBD): ask before pricing it."}
                         .get(no_floor, "The drawings give no floor finish for this room."))
        elif scheduled_floor:
            floor, floor_source = scheduled_floor, PLAN
        elif kind == "locker":
            floor, floor_source, sure = "", NONE, min(sure, 0.3)
            flags.append("Locker room with no floor finish given: choose it from its own details.")
        else:
            floor, floor_source = rules.floor_finish(room.name).value, DEFAULT
            sure = min(sure, 0.7 if kind == "restroom" else 0.5)
            flags.append(f"No floor finish given: {floor} assumed, confirm it.")

        if kind == "restroom":
            # A restroom takes no base unless the drawings specify one. Some tags print the wall tile where the base
            # goes, and that is wall work, not a base.
            base, base_source = "", NONE
            if scheduled_base and _is_wall_finish(scheduled_base, schedule.legend):
                flags.append(f"{scheduled_base} is printed for the base, but it is a wall finish: no wall base counted.")
            elif scheduled_base:
                base, base_source = scheduled_base, PLAN
        elif no_base:
            base, base_source = "", PLAN
        elif scheduled_base:
            base, base_source = scheduled_base, PLAN
        elif floor:
            base, base_source = rules.WALL_BASE_DEFAULT_MATERIAL, DEFAULT
            flags.append('No base given: 4" base assumed, confirm it.')
        else:
            base, base_source = "", NONE

        if row and row.source == "ai":
            flags.append("The finishes of this room were read by AI: check them against the drawing.")
            sure = min(sure, 0.8)
        confidence = round(room.confidence * sure * (row.confidence if row else 1.0), 2)
        out.append(RoomFinish(room=room, kind=kind, floor=floor, base=base, wall=_cell(row.wall)[0] if row else "",
                              floor_source=floor_source, base_source=base_source, confidence=confidence, flags=flags))
    return out
