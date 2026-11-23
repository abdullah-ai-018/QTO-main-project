"""The one schema for wall-detection stats, so metrics and dashboards don't drift when a key is renamed.

Every detection path (vector `detect`, raster `detect_raster`) ends in `to_result`, which validates
the dict here. Unknown keys or wrong value types raise in dev; in production they are logged and
dropped, so a slip never breaks a user's detection.
"""

import logging
from typing import TypedDict, get_type_hints

from app.core.config import settings

log = logging.getLogger(__name__)
SCHEMA_VERSION = 1


class WallDetectStats(TypedDict, total=False):
    schema_version: int
    source: str  # "vector" | "raster"
    total_lf: float
    walls: int  # walls returned
    pairs: int  # candidates before cleanup
    lines: int  # vector lines read (0 on scans)
    # vector only
    filled_rects: int
    dash_segments_removed: int
    dash_removed_lf: float
    scope_filtered: int  # hairline / grey pens dropped
    tagged: int  # walls given a type from a printed tag (also set by the router on scans, from OCR)
    tag_candidates: int  # words whose text is a wall type tag (vector)
    tag_dropped: int  # of those, dropped by their symbol: grid bubble, callout, other symbol
    tag_dropped_why: str  # e.g. "in_circle:4, callout:2"
    tag_symbol: str  # the sheet's wall-tag symbol learned from lettered tags, "" if none
    tag_scope_removed: int  # untagged walls unlike the sheet's tagged drywall walls (scope_by_tags)
    tag_scope_removed_lf: float
    # raster only
    raster: int
    candidates: int
    faces_rejected: int
    skew_deg: float
    ocr_words: int  # set by the router after detection
    # shared cleanup (clean_walls)
    ladder_removed: int
    ladder_removed_lf: float
    isolated_removed: int
    spans_opening: int
    bridged_walls_lf: float


_TYPES = get_type_hints(WallDetectStats)


def validate_stats(stats: dict) -> dict:
    """Check keys and value types against WallDetectStats; stamps schema_version."""
    stats["schema_version"] = SCHEMA_VERSION
    problems = []
    for k, v in list(stats.items()):
        want = _TYPES.get(k)
        if want is None:
            problems.append(f"unknown key {k!r}")
        elif not isinstance(v, (int, float) if want is float else want) or isinstance(v, bool):
            problems.append(f"{k!r} should be {want.__name__}, got {type(v).__name__}")
    if problems:
        if settings.env != "production":
            raise ValueError("wall detect stats: " + "; ".join(problems))
        log.warning("wall detect stats: %s (dropped)", "; ".join(problems))
        for k in [k for k in stats if k not in _TYPES]:
            del stats[k]
    return stats
