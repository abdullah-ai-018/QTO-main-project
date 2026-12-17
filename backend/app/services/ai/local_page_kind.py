"""Classify a drawing page from its saved text, so Jev is only asked about pages the text cannot settle.

The same page text is stored in the document context, so no model call is needed for the common pages: floor
plans carry a printed drawing title with its scale beside it, wall information pages carry wall or partition type
headings, and finish schedules name themselves. The rules decide only on strong evidence. A page whose evidence is weak
(a "PLAN" mentioned in a note, a roof or mechanical plan, a sheet whose title says it is notes or details) returns None
and Jev decides by looking at the page.
"""

import re

from app.services.ai import wall_pipeline_providers as wp
from app.services.documents.pdf_processing import printed_scales

# "SECOND FLOOR CONSTRUCTION PLAN", "CELLAR PLAN", "1ST FLOOR PLAN", "ENLARGED PARTITION PLAN", "6TH FLOOR PLAN".
# Roof plans are not here: they show no interior walls.
PLAN_TITLE = re.compile(
    r"\b(?:\d+(?:ST|ND|RD|TH)|FIRST|SECOND|THIRD|FOURTH|FIFTH|SIXTH|SEVENTH|EIGHTH|NINTH|TENTH|GROUND|CELLAR|BASEMENT|"
    r"MEZZANINE|LEVEL\s+\w+|TYPICAL|ENLARGED|PARTITION|CONSTRUCTION|DEMOLITION|FLOOR|FINISH|PROPOSED|NEW|EXISTING)"
    r"(?:\s+[A-Z0-9&/.-]+){0,3}\s+PLANS?\b")
# A line that merely mentions a plan, or a plan of another trade, is not a wall plan title.
NOT_A_PLAN = re.compile(r"\b(?:LIGHTING|REFLECTED|CEILING|SITE|AREA|ZONING|KEY\s+PLAN|KEY NOTES|LEGEND|SCHEDULE|"
                        r"EGRESS|LIFE\s+SAFETY|ROOF|FRAMING|STRUCTURAL|FOUNDATION|SLAB|SPRINKLER|SECURITY|CONDUIT|CABLING|HVAC|PIPING|"
                        r"AIR\s+DISTRIBUTION|GRADING|LANDSCAP\w*|EROSION|UTILIT\w*|DRAINAGE|PLUMBING|ELECTRICAL|"
                        r"MECHANICAL|POWER|FIRE\s+ALARM|FIRE\s+PROTECTION|DIAGRAMS?|PHOTOS?)\b")
# Words that make a line a sentence ("SHOWN IN ROOF PLAN", "SEE FLOOR PLAN"), not the title of a drawing.
SENTENCE_WORDS = re.compile(r"\b(?:SEE|REFER|SHOWN|SHOWING|PER|IN|ON|TO|AT|FOR|FROM|ABOVE|BELOW|ALL|ANY|SHALL|WILL|"
                            r"BE|ARE|IS|BY)\b")
WALL_INFORMATION = re.compile(r"\b(?:WALL|PARTITION)(?:\s*&\s*PARTITION)?\s+(?:TYPES?|LEGEND|SCHEDULE|ASSEMBLIES)\b"
                              r"|\bPARTITION\s+TYPE\b|\bWALL\s+TYPES?\b", re.I)
# A wall or partition TYPES table or legend (plural); "NEW PARTITION TYPE TAG" in a plan legend does not count.
WALL_TABLE = re.compile(r"\b(?:WALL|PARTITION)S?(?:\s*&\s*PARTITION)?\s+(?:TYPES|LEGEND|SCHEDULE|ASSEMBLIES)\b", re.I)
# "PERIMETER FURRING PARTITION 7A", "PARTITION TYPE DETAIL 5E - 2 HR RATED": a detail title for one partition type. The
# word alone is not enough (a materials key prints "partition"): the line also says what partition it is.
PARTITION_TITLE = re.compile(r"\bPARTITIONS?\b", re.I)
PARTITION_EVIDENCE = re.compile(r"\b(?:TYPES?|DETAILS?|SCHEDULE|LEGEND|RATED|RATING|\d*\s*HR|HOUR|FURRING|SHAFT|CHASE|INTERIOR|"
                                r"EXTERIOR|TYPICAL|DEMISING|STUDS?|GYP\w*|GWB|CMU|MASONRY|ACOUSTIC\w*|\d{1,2}[A-Z]|[A-Z]-?\d{1,2})\b",
                                re.I)
# Finish schedules and finish legends list material codes (PT-1, WC-2, CT-3) that are not wall types.
FINISH_PAGE = re.compile(r"\bFINISH(?:ES)?\s+(?:SCHEDULE|LEGEND|KEY|NOTES)\b|\bMATERIAL\s+(?:LEGEND|SCHEDULE)\b"
                         r"|\bROOM\s+FINISH\b"
                         r"|\b(?:DOOR|WINDOW|HARDWARE|LOUVER|FIXTURE|EQUIPMENT|ACCESS\s+PANEL)S?(?:\s*(?:&|AND)\s*\w+)?\s+"
                         r"(?:SCHEDULE|LEGEND|KEY)S?\b")  # door, window, hardware and access panel schedules list codes, not walls
# A sheet titled notes, symbols or abbreviations lists revision tags, symbols and abbreviations: the codes on it are
# not wall types unless the page prints a wall types heading.
NOTES_SHEET = re.compile(r"\b(?:GENERAL\s+NOTES|SYMBOLS?|ABBREVIATIONS?)\b", re.I)
# Index rows ("A-101 CELLAR PLAN") and references ("REFER TO CONSTRUCTION PLANS") are not drawing titles.
NOT_A_TITLE = re.compile(r"^[A-Z]{1,2}-\d{3}|\b(?:REFER|SEE|NOTES?)\b|[():;,]")
# A drawing title has its scale printed beside it: 1/8" = 1'-0", SCALE: ..., N.T.S., 1:100.
SCALE_TEXT = re.compile(r"\bSCALE\b|\d\s*\"?\s*=\s*\d+\s*['’]|\bN\.?T\.?S\b|\bNOT\s+TO\s+SCALE\b|\b1\s*:\s*\d{2,4}\b", re.I)
# Sheets of other trades: a plan on them is a mechanical, electrical, plumbing, structural or site plan.
OTHER_TRADE_SHEET = re.compile(r"^(?:FAD|FA|FP|E|M|P|S|F|C|L|G|T|LP|EL|ME|PL|MP|EG|LS)[-.\s]?\d", re.I)  # EG: egress,
# LS: life safety, FA/FAD: fire alarm (and fire alarm drawings), FP: fire protection
# The title block says the sheet is notes, details, sections, schedules ...: a "plan" named on it is a mention.
NOT_A_PLAN_SHEET = re.compile(r"\b(?:NOTES?|DETAILS?|SECTIONS?|ELEVATIONS?|SCHEDULES?|SPECIFICATIONS?|ANALYSIS|DIAGRAMS?|"
                              r"LEGEND|INDEX|COVER|MATRIX|SYMBOLS|ABBREVIATIONS)\b", re.I)
PLAN_MAX_INCHES_PER_FOOT = 1.0  # 1" = 1'-0": a larger scale belongs to a detail, not to a floor plan
MAX_TITLE_CHARS = 60
MAX_TITLE_WORDS = 7


def has_printed_plan_scale(lines: list[dict]) -> bool:
    """Is a scale a floor plan can be drawn at (1/4" = 1'-0", 1:100 ...) printed anywhere on the page? A plan with no
    printed scale cannot be measured, so it is not treated as a floor plan."""
    return any(ratio <= PLAN_MAX_INCHES_PER_FOOT for line in lines for _, ratio in printed_scales(line["text"]))


def require_printed_scale(classification: dict, lines: list[dict]) -> dict:
    """The rule for every way a page can be classified (text rules, Gemini or Jev): a floor plan has a scale printed on
    it, or it cannot be measured. A page with too little text to tell (a picture) is left as it was."""
    if classification.get("kind") != "floor_plan" or len(lines) < 5 or has_printed_plan_scale(lines):
        return classification
    return {**classification, "kind": "other", "has_wall_types": False,
            "reason": "No scale is printed on this page, so it cannot be measured as a floor plan.",
            "evidence": {**(classification.get("evidence") or {}), "printed_scale": False,
                         "was": "floor_plan", "was_decided_by": classification.get("model") or "page text"}}


# A sheet whose title block names an egress or life safety drawing: its plans show exit paths, not the walls to be built.
SAFETY_SHEET = re.compile(r"\b(?:EGRESS|LIFE\s+SAFETY)\b", re.I)


def demote_other_trade_sheet(classification: dict, number: str | None) -> dict:
    """The rule for every way a page can be classified: the sheet's own number says what trade it belongs to.

    An electrical, fire alarm, mechanical, plumbing or structural sheet (E-102, FA-101, FAD-101, M-100 ...) is not an
    architectural floor plan of walls, whoever (Jev, Gemini or a text rule) decided it was. These sheets are read for
    their own content, not a wall layout, so a vision model that is fooled by their plan-like line work is overruled
    by the sheet number itself, which is printed evidence and never ambiguous."""
    if classification.get("kind") != "floor_plan" or not number or not OTHER_TRADE_SHEET.match(number.strip()):
        return classification
    return {**classification, "kind": "other", "has_wall_types": False,
            "reason": f"The sheet number ({number.strip()}) names another trade, not an architectural floor plan.",
            "evidence": {**(classification.get("evidence") or {}), "was": "floor_plan",
                         "was_decided_by": classification.get("model") or "page text", "sheet_number": number.strip()[:20]}}


# What a sheet title names when its plan is not the plan of the walls: a finish plan, or a drawing of an object that
# stands on the site or in a room.
OBJECT_DRAWING = re.compile(r"\b(?:CANOPY|CANOPIES|KIOSKS?|PAY\s+STATIONS?|EQUIPMENT|FURNITURE|SIGNAGE|SIGNS?)\b")
FINISH_WORD = re.compile(r"\bFINISH(?:ES)?\b")
TITLE_PARTS = re.compile(r"[,;&/+()]|\bAND\b|\s[-–—]\s")
NAMED_WALL_PLAN = re.compile(r"(?<!FINISH )(?<!FINISHES )\b(?:FLOOR|CONSTRUCTION|PARTITION|DEMOLITION|DIMENSION(?:ED)?|WALL)"
                             r"\s+PLANS?\b")
# "FLOOR AND FINISH PLAN": the part before "and" names the floor plan, the word PLAN is shared.
SHARED_PLAN = re.compile(r"\b(?:FLOOR|CONSTRUCTION|PARTITION|DEMOLITION|DIMENSION)$")


def other_drawing_title(title: str) -> str | None:
    """Why this sheet title is not that of a wall plan (a finish plan, a canopy or equipment drawing), or None. A title
    that also names a wall plan ("FLOOR PLAN & FINISH PLAN", "ENLARGED RESTROOM PLAN, EQUIPMENT SCHEDULE") keeps it."""
    parts = [part.strip() for part in TITLE_PARTS.split(" ".join(title.upper().split())) if part.strip()]
    finish = any(FINISH_WORD.search(part) and re.search(r"\bPLANS?\b", part) for part in parts)
    if not finish and not any(OBJECT_DRAWING.search(part) for part in parts):
        return None
    for part in parts:
        if NAMED_WALL_PLAN.search(part) or SHARED_PLAN.search(part) or (
                re.search(r"\bPLANS?\b", part) and not FINISH_WORD.search(part) and not OBJECT_DRAWING.search(part)
                and not NOT_A_PLAN.search(part)):
            return None
    return "a finish plan" if finish else "a drawing of a canopy, kiosk, equipment, furniture or signs"


def demote_non_wall_sheet(classification: dict, title: str | None) -> dict:
    """The rule for every way a page can be classified: the sheet's own title says what its plans are.

    - An egress or life safety sheet ("CELLAR TO ROOF EGRESS PLANS") is not a wall plan, whoever decided it.
    - A finish plan, or a canopy, kiosk, equipment, furniture or sign drawing, is not one either (`other_drawing_title`).
    - A sheet titled details, sections, elevations, notes or schedules, with no "plan" in the title, is not a floor plan
      when only a model read it (a plan title with its scale printed beside it, found in the text, is stronger evidence).
    The page keeps its wall-types flag (a legend may still be printed on it). Only the page kind changes."""
    if classification.get("kind") != "floor_plan" or not title:
        return classification
    source = (classification.get("evidence") or {}).get("source")
    if SAFETY_SHEET.search(title):
        kind, why = "other", "an egress or life safety sheet"
    elif other := other_drawing_title(title):
        kind, why = "other", other
    elif source != "page_text" and NOT_A_PLAN_SHEET.search(title) and not re.search(r"\bPLANS?\b", title, re.I):
        kind, why = "detail", "a sheet of details, sections, elevations, notes or schedules"
    else:
        return classification
    return {**classification, "kind": kind,
            "reason": f"The sheet title ({title.strip()[:60]}) says this is {why}, not a floor plan of walls.",
            "evidence": {**(classification.get("evidence") or {}), "was": "floor_plan",
                         "was_decided_by": classification.get("model") or "page text", "sheet_title": title.strip()[:80]}}


def plan_title(text: str) -> bool:
    """A line that is the title of a floor plan drawing, not a sentence that names one."""
    upper = text.strip().upper()
    upper = re.sub(r"^\(?\d{1,2}[A-Z]?\)?[.\s]+", "", upper)  # the detail number printed before a title
    return (len(upper) <= MAX_TITLE_CHARS and len(upper.split()) <= MAX_TITLE_WORDS
            and upper.endswith(("PLAN", "PLANS")) and bool(PLAN_TITLE.search(upper))
            and not NOT_A_PLAN.search(upper) and not NOT_A_TITLE.search(upper) and not SENTENCE_WORDS.search(upper))


def scale_beside(line: dict, lines: list[dict]) -> bool:
    """Is a scale printed under or next to this title?"""
    x0, y0, x1, y1 = line["box"]
    height = max(y1 - y0, 1)
    return any(other is not line and SCALE_TEXT.search(other["text"]) and x0 - 2 * height <= other["box"][0] <= x1 + 40 * height
               and y0 - height <= other["box"][1] <= y1 + 5 * height for other in lines)


def heading(text: str) -> bool:
    """A short heading line (not a sentence of notes)."""
    return len(text) <= MAX_TITLE_CHARS and not SENTENCE_WORDS.search(text.upper()) and not NOT_A_TITLE.search(text.upper())


def classify_page_from_text(lines: list[dict], number: str | None = None, title: str | None = None) -> dict | None:
    """Return a classification shaped like Jev's, or None when the text alone cannot settle the page.

    `number` and `title` are the sheet number and title read from the title block, when known.
    """
    if len(lines) < 5:
        return None
    texts = [line["text"].strip() for line in lines if line["text"].strip()]
    upper = [text.upper() for text in texts]
    titles = [line for line in lines if len(line["text"].strip()) <= MAX_TITLE_CHARS and plan_title(line["text"])]
    strong = [line for line in titles if scale_beside(line, lines)]
    other_trade = bool(number and OTHER_TRADE_SHEET.match(number.strip()))
    plan_sheet = bool(title and re.search(r"\bPLANS?\b", title, re.I) and not NOT_A_PLAN_SHEET.search(title))
    # A plan title with its scale beside it is a drawing. A title alone counts only when the sheet itself is named a plan.
    plan_line = strong[0] if strong else (titles[0] if titles and plan_sheet else None)
    if plan_line and not has_printed_plan_scale(lines):
        plan_line = None  # no scale is printed on the page: it cannot be a measurable floor plan
    if other_trade:
        plan_line = None  # a plan on an electrical, mechanical, plumbing or structural sheet: Jev looks at it
    wall_headings = [text for text in texts if len(text) <= 80 and WALL_INFORMATION.search(text) and heading(text.upper())]
    partition_titles = [text for text in texts if len(text) <= 80 and PARTITION_TITLE.search(text) and heading(text.upper())
                        and PARTITION_EVIDENCE.search(text)]
    finish_page = any(len(text) <= 80 and FINISH_PAGE.search(text) for text in upper) or bool(
        title and FINISH_PAGE.search(title.upper()) and not wall_headings)
    candidates = wp._legend_candidates(lines)
    specified = [item for item in candidates if wp.MATERIAL.search(item["text"])]
    if plan_line:
        # A plan that also prints a legend or notes stays a floor plan, as in Jev's page categories. Only a printed
        # wall or partition type heading makes it a wall information page too; a finish key is not one.
        kind, reason = "floor_plan", f"Printed drawing title: {plan_line['text'].strip()}"
        has_wall_types = any(len(text) <= 80 and WALL_TABLE.search(text) for text in texts)
    elif not wall_headings and title and NOTES_SHEET.search(title) and not finish_page:
        return None  # a notes or symbols sheet without a wall types heading: its codes are not wall types, Jev looks
    elif wall_headings or ((partition_titles or len(specified) >= 3) and not finish_page):
        kind, reason, has_wall_types = "wall_schedule", "Printed wall or partition type information", True
    elif finish_page:
        kind, reason, has_wall_types = "other", "Printed finish schedule or finish legend", False
    else:
        return None
    return {"kind": kind, "has_wall_types": has_wall_types, "confidence": 0.9, "reason": reason,
            "evidence": {"source": "page_text", "plan_title": [plan_line["text"].strip()] if plan_line else [],
                         "wall_headings": wall_headings[:2], "specified_rows": len(specified)}}
