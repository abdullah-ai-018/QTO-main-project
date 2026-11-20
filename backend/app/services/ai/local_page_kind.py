"""Classify a drawing page from its saved text, so Jev is only asked about pages the text cannot settle.

The same page text is stored in the document context, so no model call is needed for the common pages: floor
plans carry a printed drawing title, wall information pages carry wall or partition type headings, and elevations,
sections, details and schedules name themselves. A page this module cannot settle returns None and Jev decides.
"""

import re

from app.services.ai import wall_pipeline_providers as wp

# "SECOND FLOOR CONSTRUCTION PLAN", "CELLAR PLAN", "1ST FLOOR PLAN", "ENLARGED PARTITION PLAN", "6TH FLOOR PLAN".
PLAN_TITLE = re.compile(
    r"\b(?:\d+(?:ST|ND|RD|TH)|FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH|GROUND|CELLAR|BASEMENT|"
    r"MEZZANINE|ROOF|LEVEL\s+\w+|TYPICAL|ENLARGED|PARTITION|CONSTRUCTION|DEMOLITION|FLOOR|FINISH)"
    r"(?:\s+[A-Z0-9&/.-]+){0,3}\s+PLANS?\b")
# A line that merely mentions a plan but is not a plan drawing title.
NOT_A_PLAN = re.compile(r"\b(?:LIGHTING|REFLECTED|CEILING|SITE|AREA|ZONING|KEY\s+PLAN|KEY NOTES|LEGEND|SCHEDULE|"
                        r"ROOF\s+DRAINAGE|PLUMBING|ELECTRICAL|MECHANICAL|POWER|FIRE\s+ALARM|DIAGRAMS?|PHOTOS?)\b")
WALL_INFORMATION = re.compile(r"\b(?:WALL|PARTITION)(?:\s*&\s*PARTITION)?\s+(?:TYPES?|LEGEND|SCHEDULE|ASSEMBLIES)\b"
                              r"|\bPARTITION\s+TYPE\b|\bWALL\s+TYPES?\b", re.I)
# A wall or partition TYPES table or legend (plural); "NEW PARTITION TYPE TAG" in a plan legend does not count.
WALL_TABLE = re.compile(r"\b(?:WALL|PARTITION)S?(?:\s*&\s*PARTITION)?\s+(?:TYPES|LEGEND|SCHEDULE|ASSEMBLIES)\b", re.I)
# "PERIMETER FURRING PARTITION 7A", "PARTITION TYPE DETAIL 5E - 2 HR RATED": a detail title for one partition type.
PARTITION_TITLE = re.compile(r"\bPARTITIONS?\b", re.I)
# Finish schedules and finish legends list material codes (PT-1, WC-2, CT-3) that are not wall types.
FINISH_PAGE = re.compile(r"\bFINISH(?:ES)?\s+(?:SCHEDULE|LEGEND|KEY|NOTES)\b|\bMATERIAL\s+(?:LEGEND|SCHEDULE)\b"
                         r"|\bROOM\s+FINISH\b")
# Index rows ("A-101 CELLAR PLAN") and references ("REFER TO CONSTRUCTION PLANS") are not drawing titles.
NOT_A_TITLE = re.compile(r"^[A-Z]{1,2}-\d{3}|\b(?:REFER|SEE|NOTES?)\b|[():;]")


def classify_page_from_text(lines: list[dict]) -> dict | None:
    """Return a classification shaped like Jev's, or None when the text alone cannot settle the page."""
    if len(lines) < 5:
        return None
    texts = [line["text"].strip() for line in lines if line["text"].strip()]
    upper = [text.upper() for text in texts]
    plan_titles = [text for text in upper if len(text) <= 60 and text.endswith(("PLAN", "PLANS"))
                   and PLAN_TITLE.search(text) and not NOT_A_PLAN.search(text) and not NOT_A_TITLE.search(text)]
    wall_headings = [text for text in texts if len(text) <= 80 and WALL_INFORMATION.search(text)]
    partition_titles = [text for text in texts if len(text) <= 80 and PARTITION_TITLE.search(text)]
    finish_page = any(len(text) <= 80 and FINISH_PAGE.search(text) for text in upper)
    candidates = wp._legend_candidates(lines)
    specified = [item for item in candidates if wp.MATERIAL.search(item["text"])]
    if plan_titles:
        # A plan that also prints a legend or notes stays a floor plan, as in Jev's page categories. Only a printed
        # wall or partition type heading makes it a wall information page too; a finish key is not one.
        kind, reason = "floor_plan", f"Printed drawing title: {plan_titles[0]}"
        has_wall_types = any(len(text) <= 80 and WALL_TABLE.search(text) for text in texts)
    elif wall_headings or ((partition_titles or len(specified) >= 3) and not finish_page):
        kind, reason, has_wall_types = "wall_schedule", "Printed wall or partition type information", True
    elif finish_page:
        kind, reason, has_wall_types = "other", "Printed finish schedule or finish legend", False
    else:
        return None
    return {"kind": kind, "has_wall_types": has_wall_types, "confidence": 0.9, "reason": reason,
            "evidence": {"source": "page_text", "plan_title": plan_titles[:1], "wall_headings": wall_headings[:2],
                         "specified_rows": len(specified)}}
