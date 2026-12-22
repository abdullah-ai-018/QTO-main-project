"""The shapes the flooring steps hand to each other, so each step can be built and tested on its own.

    pages.py     find_pages(document)                          -> list[PageInfo]        (step 2)
    rooms.py     find_rooms(page, dpi, ppf)                    -> RoomsResult           (steps 4, 5, 6)
    schedule.py  read_schedule(page, ask_ai=None)              -> ScheduleResult        (step 7)
    match.py     match_rooms(rooms, schedule)                  -> list[RoomFinish]      (step 8)

`page` and `document` are PyMuPDF objects. Points are sheet image pixels: PDF points as displayed (rotation applied)
times dpi / 72, the same coordinates the viewer draws in."""

from dataclasses import dataclass, field

FINISH_PLAN = "finish_plan"
FLOOR_PLAN = "floor_plan"
FINISH_SCHEDULE = "finish_schedule"


@dataclass(frozen=True)
class PageInfo:
    page_index: int
    kinds: tuple[str, ...]   # any of FINISH_PLAN, FLOOR_PLAN, FINISH_SCHEDULE; one page can be several
    title: str
    reason: str              # what on the page said so, in words an estimator can check


@dataclass
class Room:
    number: str                       # "" when no number is printed inside it
    name: str                         # "" when no name is printed inside it
    points: list[list[float]]         # closed outline, sheet image pixels
    area_sf: float
    perimeter_lf: float
    door_width_lf: float = 0.0        # total width of the door openings on the outline, to take off the wall base
    door_count: int = 0
    confidence: float = 0.0           # 0..1: how far the outline and label can be trusted
    flags: list[str] = field(default_factory=list)   # plain sentences for the estimator


@dataclass
class RoomsResult:
    rooms: list[Room]
    unplaced_labels: list[str] = field(default_factory=list)  # room names printed on the plan with no outline found
    warnings: list[str] = field(default_factory=list)


@dataclass
class ScheduleRow:
    room_number: str
    room_name: str
    floor: str          # as printed, usually a code such as "CPT-1"; "" when the cell is empty
    base: str
    wall: str
    notes: str = ""
    source: str = "pdf_text"   # "pdf_text" or "ai"
    confidence: float = 1.0


@dataclass
class ScheduleResult:
    rows: list[ScheduleRow]
    legend: dict[str, str] = field(default_factory=dict)  # finish code -> what the drawings say it is
    warnings: list[str] = field(default_factory=list)
    usage: dict | None = None   # the AI usage of the one call made, when `ask_ai` was used


@dataclass
class RoomFinish:
    room: Room
    kind: str                  # "restroom", "locker", "other"
    floor: str                 # "" when nothing could be decided
    base: str                  # "" when the room takes no base
    wall: str
    floor_source: str          # "plan" (scheduled) or "default" (a standing rule the estimator must confirm)
    base_source: str
    confidence: float = 0.0
    flags: list[str] = field(default_factory=list)
