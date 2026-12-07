"""Where on a sheet a printed wall tag is not on a wall: the title block strip and the lists of notes and legends.

A plan sheet has panels around its drawing (title block, notes, legends, keynotes). Their width and side differ from
one architect to the next, so no fixed share of the page is cut off. The panels are found from what is drawn and
printed:

- ``title_panels``: a ruled line that crosses nearly the whole sheet, with title block fields (sheet number, project,
  drawn by, date ...) between it and the sheet edge. A notes column ruled beside the title block joins it.
- ``list_rows``: under a "NOTES", "KEYNOTES" or "LEGEND" heading, a tag with words beside it is a row of that list.

A sheet with no rule to find keeps, for tags read from text, only a narrow strip at the right edge out
(``EDGE_STRIP``, applied by tag_locator).
"""

import re

import numpy as np
from PIL import Image

Box = list[float]

SCAN_PX = 1600          # the image is shrunk to this long side to look for ruled lines
DARK = 170              # a pixel darker than this belongs to a line
VERTICAL_SHARE = .8     # a panel's rule runs unbroken over at least this much of the sheet's height
HORIZONTAL_SHARE = .75  # ... or of its width, for a title strip along the bottom
EDGE_STRIP = .9         # with no rule found, only what is right of this share of the width is taken as the title block
MAX_PANEL = .38         # a title block with its notes column is never wider than this share of the sheet
MAX_BOTTOM = .22        # nor a bottom strip taller than this share
ANCHORS = 3             # title block fields that make a ruled strip a title block
TITLE_FIELD = re.compile(
    r"\b(?:SHEET\s*(?:NO|NUMBER|TITLE|NAME)|DRAWING\s*(?:NO|NUMBER|TITLE|NAME)|DWG\.?\s*(?:NO|#|TITLE)|PROJECT\s*(?:NO|NUMBER|TITLE|"
    r"NAME|#|SCOPE|ADDRESS)|PROJ\.|JOB\s*(?:NO|TYPE|#)|DRAWN(?:\s*BY)?|CHECKED(?:\s*BY)?|APPROVED|REVISIONS?|ISSUED?|"
    r"DATE|SCALE|ARCHITECTS?|ARCHITECTURE|ENGINEER(?:S|ING)?|CONSULTANTS?|CLIENT|OWNER|SEAL|COPYRIGHT)\b", re.I)
SHEET_ID = re.compile(r"^[A-Z]{1,3}[-\s]?\d{1,3}(?:\.\d{1,2})?$")
LIST_HEADING = re.compile(r"\b(?:NOTES|KEY\s?NOTES?|LEGEND|(?:WALL|PARTITION)\s+(?:TYPES|KEY|SCHEDULE))\b", re.I)
HEADING_CHARS = 50
LIST_GAP = 3.0          # a list ends at a blank run of more than this many heading heights
LIST_WIDTH = 30.0       # ... and its rows start within this many heading heights right of the heading's left edge
ROW_ALIGN = 1.5         # the rows of a list start within this many text heights of the first row's left edge
BESIDE = 12.0          # a list row's words start within this many text heights right of its tag


def _center(box: Box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _long_runs(dark: np.ndarray, share: float) -> list[int]:
    """The columns of `dark` that hold an unbroken run of dark pixels over `share` of their length."""
    run = np.zeros(dark.shape[1], dtype=np.int32)
    best = np.zeros(dark.shape[1], dtype=np.int32)
    for row in dark:
        run = (run + 1) * row
        np.maximum(best, run, out=best)
    return [int(x) for x in np.nonzero(best >= share * dark.shape[0])[0]]


def ruled_lines(image: Image.Image) -> tuple[list[float], list[float]]:
    """(x of the long vertical rules, y of the long horizontal rules), as shares of the sheet's width and height."""
    small = image.convert("L")
    small.thumbnail((SCAN_PX, SCAN_PX), Image.BOX)
    dark = np.asarray(small) < DARK
    # A rule one pixel wide can fall between two pixels of the shrunk copy: neighbouring columns are read together.
    thick = dark.copy()
    thick[:, 1:] |= dark[:, :-1]
    flat = dark.copy()
    flat[1:, :] |= dark[:-1, :]
    return ([(x + .5) / small.width for x in _long_runs(thick, VERTICAL_SHARE)],
            [(y + .5) / small.height for y in _long_runs(flat.T, HORIZONTAL_SHARE)])


def _fields(lines: list[dict], area: Box) -> tuple[int, bool]:
    """How many different title block fields are printed in the area, and whether a sheet number is."""
    found, number = set(), False
    for line in lines:
        x, y = _center(line["box"])
        if not (area[0] <= x <= area[2] and area[1] <= y <= area[3]):
            continue
        text = " ".join(str(line.get("text") or "").split())
        match = TITLE_FIELD.search(text) if len(text) <= 60 else None
        if match:
            found.add(match.group().upper())
        number = number or bool(SHEET_ID.match(text.upper()))
    return len(found) + number, number


def _headed(lines: list[dict], area: Box) -> bool:
    return any(area[0] <= _center(line["box"])[0] <= area[2] and area[1] <= _center(line["box"])[1] <= area[3]
               and len(str(line.get("text") or "").strip()) <= HEADING_CHARS
               and LIST_HEADING.search(str(line.get("text") or "")) for line in lines)


def title_panels(image: Image.Image, lines: list[dict]) -> list[Box]:
    """The title block strips of a sheet (right, left or bottom), in image pixels."""
    width, height = image.size
    lines = [line for line in lines if line.get("box")]
    verticals, horizontals = ruled_lines(image)
    panels: list[Box] = []

    # Right: the narrowest ruled strip that holds title block fields is the title block; a rule further left joins it
    # only when what lies between is a headed list (a notes or legend column), never on the rule alone.
    rules = sorted((x * width for x in verticals if 1 - MAX_PANEL <= x <= .985), reverse=True)
    edge = next((x for x in rules if _fields(lines, [x, 0, width, height])[0] >= ANCHORS), None)
    if edge is not None:
        for x in rules:
            between = [x, 0, edge, height]  # a title block ruled in two columns, or a list column beside it
            if x < edge and edge - x <= .2 * width and (_headed(lines, between) or _fields(lines, between)[0] >= ANCHORS):
                edge = x
        panels.append([edge, 0, width, height])

    left = sorted(x * width for x in verticals if .015 <= x <= MAX_PANEL / 2)
    for x in reversed(left):
        count, number = _fields(lines, [0, 0, x, height])
        if number and count >= ANCHORS:
            panels.append([0, 0, x, height])
            break

    for y in sorted((y * height for y in horizontals if 1 - MAX_BOTTOM <= y <= .985), reverse=True):
        count, number = _fields(lines, [0, y, width, height])
        if number and count >= ANCHORS:
            panels.append([0, y, width, height])
            break
    return panels


def list_blocks(lines: list[dict]) -> list[Box]:
    """The areas under the "NOTES", "KEYNOTES" and "LEGEND" headings of a sheet, wherever they are printed."""
    usable = [line for line in lines if line.get("box") and str(line.get("text") or "").strip()]
    blocks = []
    for head in usable:
        label = head["text"].strip()
        if len(label) > HEADING_CHARS or not LIST_HEADING.search(label):
            continue
        x0, y0, x1, y1 = head["box"]
        height = max(y1 - y0, 1)
        left = x0 - max(4 * height, x1 - x0)  # a centred title can start well right of its rows
        under = sorted((line for line in usable if line is not head and left <= line["box"][0] <= x0 + LIST_WIDTH * height
                        and line["box"][1] >= y1 - .5 * height), key=lambda line: line["box"][1])
        # The rows of a list start at one left edge (the first row under the heading sets it): text of the drawing
        # that happens to lie under a heading is not at that edge, so it neither joins the list nor lengthens it.
        bottom, column = y1, None
        for line in under:
            if line["box"][1] - bottom > LIST_GAP * height:
                break
            row = max(line["box"][3] - line["box"][1], 1)
            if column is None:
                column = line["box"][0]
            elif abs(line["box"][0] - column) > ROW_ALIGN * row:
                continue
            bottom = max(bottom, line["box"][3])
        if column is not None:
            blocks.append([column - ROW_ALIGN * height, y0, column + ROW_ALIGN * height + BESIDE * height, bottom + .5 * height])
    return blocks


def list_row(spot: Box, blocks: list[Box], lines: list[dict]) -> bool:
    """Is this tag a row of a headed list: inside its block, with words printed right of it on the same line?
    A callout on the drawing that happens to sit under a heading has no such words, so it stays."""
    x, y = _center(spot)
    if not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in blocks):
        return False
    height = max(spot[3] - spot[1], 1)
    for line in lines:
        box, text = line.get("box"), str(line.get("text") or "")
        if (box and len(re.findall(r"[A-Za-z]{2,}", text)) >= 2 and -.2 * height <= box[0] - spot[2] <= BESIDE * height
                and abs(_center(box)[1] - y) <= .8 * height):
            return True
    return False


def in_panel(spot: Box, panels: list[Box]) -> bool:
    x, y = _center(spot)
    return any(p[0] <= x <= p[2] and p[1] <= y <= p[3] for p in panels)
