"""Wall type tags in every style an architect prints them, in every legend layout, with noise placed around them.

One matrix, no plan set in it: each tag family (numbers, letters, letter+number, number+letter, mixed, separators,
lower case) is laid out in each legend layout, with look-alike noise rows around it (sheet references, phone lines,
door and finish codes, keynotes, detail titles, specification sentences). The legend reader must return exactly the
real types and none of the noise; the tag marker must find the printed callouts on a plan and none of the look-alikes
(dimensions, room numbers, grid bubbles, section bubbles, notes)."""

import pytest
from PIL import Image

from app.services.ai import tag_locator as tl, wall_pipeline_providers as wp

CHAR = 9
TEXT_H = 22
BIG_H = 30
IMAGE = Image.new("RGB", (10, 10))

# Wall descriptions with 1 to 4 lines each (every one reads as a wall: a board, studs, a rating or a masonry unit).
DESCRIPTIONS = [
    ["PARTITION: 5/8\" GYPSUM BOARD EACH SIDE OF 3-5/8\" METAL STUDS"],
    ["1 HOUR RATED PARTITION", "5/8\" TYPE X GWB EACH SIDE"],
    ["2 HOUR RATED PARTITION", "GA FILE: WP 1524", "FIRE TEST: UL R13660"],
    ["3 HOUR RATED PARTITION", "5/8\" TYPE X GWB EACH SIDE", "6\" METAL STUDS @ 16\" O.C.", "BATT INSULATION IN CAVITY"],
    ["8\" CMU WALL", "PAINTED BOTH SIDES"],
    ["SHAFT WALL: 1\" GYPSUM LINER PANEL", "2-1/2\" C-H STUDS"],
]

FAMILIES = {
    "numbers": ["1", "2", "10", "11"],
    "letter+number": ["A1", "B1", "N1", "C2"],
    "dash codes": ["WT-3", "WT-4", "PT-2", "PT-3"],
    "number+letter": ["2A", "3B", "5E", "6A"],
    "mixed 1A2": ["1A2", "1B2", "2A1", "3C2"],
    "spaced": ["WT 3", "WT 4", "WT 5", "WT 6"],
    "dotted": ["WT.3", "WT.4", "LTB. 1", "LTB. 2"],
    "lower case": ["2a", "3b", "5e", "6a"],
    "wall letters W": ["W5", "W6", "W7", "W8"],
    "mixed styles": ["A", "B", "C", "D"],  # replaced by the lettered layouts below
}
LETTER_FAMILY = "mixed styles"


def expected(tags):
    return {tag.upper() for tag in tags}


def text(string, x, y, height=TEXT_H, width=None):
    return {"text": string, "box": [x, y, x + (width or CHAR * len(string)), y + height]}


# ------------------------------------------------------------------ legend layouts
# Each builds the legend lines for `tags` (description i for tag i) starting at (x, y) and returns the lines.

def table_left(tags, descs, x=100, y=100):
    """Tag cell on the left, the description to its right over 1 to 4 lines."""
    lines = []
    for i, tag in enumerate(tags):
        top = y + i * 150
        lines.append(text(tag, x, top, BIG_H))
        lines += [text(line, x + 120, top + k * 26) for k, line in enumerate(descs[i])]
    return lines


def tag_over_description(tags, descs, x=100, y=100):
    """Tag in a column with its description below it."""
    lines = []
    for i, tag in enumerate(tags):
        top = y + i * 190
        lines.append(text(tag, x, top, BIG_H))
        lines += [text(line, x, top + 40 + k * 26) for k, line in enumerate(descs[i])]
    return lines


def same_line(tags, descs, x=100, y=100):
    """The tag starts the first line of its own description ("WT-3 5/8 GYPSUM ...")."""
    lines = []
    for i, tag in enumerate(tags):
        top = y + i * 150
        lines.append(text(f"{tag} {descs[i][0]}", x, top))
        lines += [text(line, x + CHAR * (len(tag) + 1), top + (k + 1) * 26) for k, line in enumerate(descs[i][1:])]
    return lines


def two_columns(tags, descs, x=100, y=100):
    """A legend in two columns: the first half of the rows on the left, the rest on the right."""
    half = (len(tags) + 1) // 2
    return table_left(tags[:half], descs[:half], x, y) + table_left(tags[half:], descs[half:], x + 1500, y)


def heading_numbered(tags, descs, x=100, y=100):
    """A WALL TYPES heading over rows in a table."""
    return [text("WALL TYPES", x, y, BIG_H), *table_left(tags, descs, x, y + 80)]


def letters_row(tags, descs, x=100, y=100):
    """A PARTITION TYPES row of big letters, each with its caption right of it."""
    lines = [text("PARTITION TYPES", x, y, BIG_H)]
    for i, tag in enumerate(tags):
        left = x + i * 620
        lines.append(text(tag, left, y + 90, 40, 28))
        lines += [text(line, left + 50, y + 90 + k * 26) for k, line in enumerate(descs[i])]
    return lines


def letters_captioned_below(tags, descs, x=100, y=100):
    """The same row with the caption under each letter."""
    lines = [text("PARTITION TYPES", x, y, BIG_H)]
    for i, tag in enumerate(tags):
        left = x + i * 620
        lines.append(text(tag, left, y + 90, 40, 28))
        lines += [text(line, left, y + 130 + k * 26) for k, line in enumerate(descs[i])]
    return lines


LAYOUTS = {"table left": table_left, "tag over description": tag_over_description, "same line": same_line,
           "two columns": two_columns, "heading with rows": heading_numbered}
LETTER_LAYOUTS = {"letters row": letters_row, "letters captioned below": letters_captioned_below,
                  "table left under heading": heading_numbered}


# ------------------------------------------------------------------ noise rows (none of these is a wall type)

def noise(x, y):
    """Look-alike rows printed around a legend. Returns lines; none may become a wall type."""
    return [
        text("SEE DETAIL 4/A-6.2 FOR PARTITION HEAD", x, y),
        text("A-6.2", x, y + 40), text("REFER TO A-401 FOR WALL SECTIONS", x, y + 60),
        text("FAX. 201", x, y + 100), text("TEL. 555.123.4567", x, y + 130),
        text("D1A  DOOR TYPE A  HOLLOW METAL", x, y + 170),
        text("J2", x, y + 210), text("SHEET METAL FLASHING", x + 80, y + 210),
        text("P-1  SEMI-GLOSS PAINT", x, y + 250), text("AP-1  ACCESS PANEL 12\" x 12\"", x, y + 290),
        text("H1  LEVER HANDLE HARDWARE SET", x, y + 330),
        text("3 TYPICAL WALL SECTION  3\" = 1'-0\"", x, y + 370),
        text("MASONRY UNITS SHALL BE TYPE N-1 MORTAR, GROUT FULL", x, y + 410),
        text("R-19 BATT INSULATION", x, y + 450),
        text("MAX. 24 O.C.", x, y + 490),
    ]


def keynote_noise(x, y):
    """A numbered keynote next to a partition word ("1 TYP. PLUMBING CHASE"): a note, not a wall type."""
    return [text("7", x, y, BIG_H), text("TYP. PLUMBING CHASE", x + 60, y)]


def run(lines):
    found, _ = wp.extract_wall_types(IMAGE, lines, 1)
    return {item["tag"] for item in found}


# ------------------------------------------------------------------ the legend reader

def combos():
    """(family, layout) pairs. A bare number that starts a sentence ("7 5/8" GYPSUM BOARD ...") is a note number, so
    numbers are never read from the same-line layout."""
    return [(family, layout) for family in FAMILIES if family != LETTER_FAMILY for layout in LAYOUTS
            if not (family == "numbers" and layout == "same line")]


@pytest.mark.parametrize("family, layout", combos())
def test_every_tag_family_is_read_from_every_layout_and_no_noise(family, layout):
    tags = FAMILIES[family]
    descs = [DESCRIPTIONS[i % len(DESCRIPTIONS)] for i in range(len(tags))]
    lines = LAYOUTS[layout](tags, descs) + noise(3600, 100)
    assert run(lines) == expected(tags)


@pytest.mark.parametrize("family, layout", combos())
def test_noise_printed_right_under_the_legend_stays_out(family, layout):
    tags = FAMILIES[family]
    descs = [DESCRIPTIONS[(i + 1) % len(DESCRIPTIONS)] for i in range(len(tags))]
    built = LAYOUTS[layout](tags, descs)
    bottom = max(line["box"][3] for line in built)
    assert run(built + noise(100, bottom + 70)) == expected(tags)


@pytest.mark.parametrize("layout", LETTER_LAYOUTS)
def test_lettered_partition_types_are_read_with_noise_around(layout):
    tags = ["A", "B", "C", "D", "E", "F"]
    descs = [DESCRIPTIONS[i] for i in range(len(tags))]
    built = LETTER_LAYOUTS[layout](tags, descs)
    bottom = max(line["box"][3] for line in built)
    assert run(built + noise(100, bottom + 70) + noise(4400, 100)) == set(tags)


@pytest.mark.parametrize("layout", ["table left", "tag over description", "two columns"])
def test_a_keynote_with_a_chase_beside_a_numbered_legend_is_not_a_type(layout):
    tags = ["1", "2", "3", "4"]
    descs = [DESCRIPTIONS[i] for i in range(4)]
    lines = LAYOUTS[layout](tags, descs) + keynote_noise(2600, 300)
    assert run(lines) == {"1", "2", "3", "4"}


@pytest.mark.parametrize("label", ["WALL TYPE {}: 2 HOUR RATED PARTITION", "WALL TYPE {} - 2 HOUR RATED PARTITION",
                                   "PARTITION TYPE {}  1 HOUR RATED PARTITION", "Wall Type {}. 5/8\" GWB ON METAL STUDS"])
@pytest.mark.parametrize("tag", ["1", "10", "A", "B", "A1", "2A", "WT-3", "3b"])
def test_a_row_that_labels_its_own_tag_is_read_whatever_the_tag_looks_like(tag, label):
    assert run([text(label.format(tag), 100, 100)]) == {tag.upper()}


def test_a_board_type_or_a_types_heading_is_not_a_tag():
    lines = [text("PARTITION TYPES", 100, 50, BIG_H, 300), text("TYPE X GWB EACH SIDE OF METAL STUDS", 100, 100),
             text("TYPE C GYPSUM BOARD, 2 HOUR RATED PARTITION", 100, 140), text("WALL TYPE LEGEND", 100, 180)]
    assert run(lines) == set()


def test_a_page_of_only_noise_has_no_wall_types():
    assert run(noise(100, 100) + keynote_noise(900, 100)) == set()


def test_a_lone_tag_read_from_general_notes_is_not_a_type():
    """A single tag standing in a block of general notes ("1I" in a sentence list) has no row of its own."""
    notes = [text("GENERAL NOTES", 100, 100, BIG_H), text("1I  ALL WORK SHALL COMPLY WITH THE CODE", 100, 150),
             text("2  CONTRACTOR TO VERIFY ALL DIMENSIONS IN THE FIELD", 100, 180),
             text("3  SEE 1I FOR ADDITIONAL REQUIREMENTS OF DOORS", 100, 210)]
    assert run(notes) == set()


def test_a_revision_tag_row_of_a_symbols_legend_is_not_a_type():
    """Real failure: "1i  REVISION TAG" with an abbreviation list beside it (GWB  Gypsum Wall Board) became type 1I."""
    rows = [text("1i", 100, 100, 22, 14), text("REVISION TAG", 160, 90), text("GWB", 300, 90),
            text("Gypsum Wall Board", 380, 90), text("W/O", 600, 90), text("Without", 660, 90)]
    assert run(rows) == set()


def test_a_nominal_size_is_not_a_tag():
    lines = [text("6x8 L.W. CMU WITH", 668, 1955), text("(2) #4 BAR @ BOTTOM.", 668, 1976),
             text("FILL SOLID WITH CONCRETE.", 668, 1996)]
    assert run(lines) == set()


def test_a_tag_that_ends_in_i_or_o_needs_a_described_wall_but_keeps_one():
    rows = [text("1I", 100, 100, 22, 28), text("2 HOUR RATED PARTITION", 200, 100), text("5/8\" GWB EACH SIDE", 200, 126)]
    assert run(rows + [text("WALL TYPES", 100, 40, BIG_H, 200)]) == {"1I"}


def test_rows_under_an_access_panel_or_toilet_partition_schedule_are_not_wall_types():
    """Real failure: "AP-1  STORAGE  CHASE  /UF-5500" (a room named chase) and "TP-1  PARTITIONS  BRADLEY"."""
    lines = [text("PARTITION TYPES", 100, 100, BIG_H, 300),
             text("A1", 100, 160, 30, 28), text("1 HOUR RATED PARTITION", 200, 160), text("5/8\" TYPE X GWB EACH SIDE", 200, 186),
             text("ACCESS PANEL SCHEDULE", 2700, 100, BIG_H, 300),
             text("AP-1", 2776, 226, TEXT_H, 44), text("STORAGE", 2918, 235), text("CHASE", 3158, 225), text("/UF-5500", 3333, 235),
             text("AP-2", 2778, 285, TEXT_H, 44), text("UTILITY ROOM", 2896, 285), text("CHASE", 3158, 285), text("ACUDOR", 3331, 274),
             text("TOILET PARTITION SCHEDULE", 2700, 500, BIG_H, 300),
             text("TP-1", 2776, 560, TEXT_H, 44), text("PARTITIONS", 2918, 560), text("BRADLEY", 3100, 560)]
    assert run(lines) == {"A1"}


def test_a_schedule_row_left_of_a_centred_schedule_title_is_still_that_schedules_row():
    """Real failure: the title "TOILET PARTITION SCHEDULE" is centred over its table, so "TP-1 PARTITIONS BRADLEY"
    starts a whole title width to the left of it and became a wall type."""
    lines = [text("PARTITION TYPES", 2600, 100, BIG_H, 300),
             text("A1", 2600, 160, 30, 28), text("1 HOUR RATED PARTITION", 2700, 160), text("5/8\" TYPE X GWB EACH SIDE", 2700, 186),
             text("TOILET ACCESSORY SCHEDULE", 738, 240, BIG_H, 415),
             text("TOILET PARTITION SCHEDULE", 751, 1529, BIG_H, 390),
             text("TP-1", 352, 1660, TEXT_H, 44), text("PARTITIONS", 546, 1660), text("BRADLEY", 900, 1660)]
    assert run(lines) == {"A1"}


def test_a_wall_legend_row_left_of_another_schedules_title_is_kept_under_its_own_heading():
    lines = [text("WALL TYPES", 100, 100, BIG_H, 200),
             text("WT-1", 100, 600, TEXT_H, 44), text("1 HOUR RATED PARTITION", 300, 600),
             text("DOOR SCHEDULE", 450, 400, BIG_H, 300)]
    assert run(lines) == {"WT-1"}


def test_a_sample_symbol_of_a_symbol_legend_is_not_a_wall_type():
    """Real failure: a cover sheet's symbol key shows "P-1" beside FINISH NUMBER and "1a" beside PARTITION KEY, and
    both became wall types because a "PARTITION TYPES" heading is on the same sheet."""
    samples = [text("SECTION NUMBER", 4140, 240), text("DOOR MARK", 4160, 660),
               text("P-1", 4434, 297, 19, 27), text("FINISH NUMBER", 4657, 243),
               text("1a", 4497, 640, 19, 20), text("PARTITION KEY", 4674, 658),
               text("PARTITION TYPES", 4538, 769, 19, 158)]
    assert run(samples) == set()


def test_a_lone_tag_near_a_types_heading_on_an_ordinary_sheet_is_still_kept():
    lines = [text("PARTITION TYPES", 100, 40, BIG_H, 300), text("2A", 100, 160, 30, 30), text("PARTITION KEY", 300, 160)]
    assert run(lines) == {"2A"}  # one caption alone does not make a symbol legend


def test_a_row_of_a_wall_legend_below_another_schedule_heading_is_kept_when_it_prints_a_wall():
    lines = [text("DOOR SCHEDULE", 100, 100, BIG_H, 300),
             text("WT-1", 100, 600, TEXT_H, 44), text("5/8\" GWB EACH SIDE OF 3-5/8\" METAL STUDS", 300, 600)]
    assert run(lines) == {"WT-1"}


def test_door_and_access_panel_schedule_rows_are_not_wall_types():
    rows = [text("DOOR SCHEDULE", 100, 100, BIG_H)]
    for i, (code, what) in enumerate([("AP-1", "ACCESS PANEL, GYPSUM BOARD CEILING"), ("J2", "DOOR JAMB, HOLLOW METAL"),
                                      ("H1", "HARDWARE SET, LEVER"), ("AP-2", "ACCESS PANEL, 24 x 24")]):
        rows += [text(code, 100, 160 + i * 40), text(what, 300, 160 + i * 40)]
    assert run(rows) == set()


# ------------------------------------------------------------------ the tag marker

def plan_lines():
    """A floor plan's ordinary text (room names, dimensions) so the page has a normal text height."""
    rooms = [text(name, 300 + 260 * (i % 5), 300 + 220 * (i // 5), 12, 12) for i, name in enumerate(
        ["OFFICE", "CORRIDOR", "STORAGE", "LOBBY", "TOILET", "MECH", "CONF", "BREAK", "SERVER", "ELEC"])]
    return rooms


LOOK_ALIKES = [
    text("10'-0\"", 700, 500, 12, 40), text("101", 800, 520, 12, 20), text("RM 11", 900, 540, 12, 40),
    text("SEE 2/A-501", 1000, 560, 12, 60), text("12'-6\" x 14'-0\"", 1100, 580, 12, 90),
    text("SEE NOTE 2", 1200, 600, 12, 70), text("TYP. @ ALL 8\" CMU", 1300, 620, 12, 110),
]


def locate(lines, tags, size=(4000, 3000), regions=None):
    coverage = {"excluded": {"note_text": 0, "definition_rows": 0, "notes_or_legend_block": 0, "side_panel": 0}}
    found = tl._from_lines(lines, tags, size, regions or [], "text", coverage)
    return sorted((item["tag"], tuple(item["detection_box"][:2])) for item in found)


@pytest.mark.parametrize("family", list(FAMILIES))
def test_printed_callouts_are_marked_and_look_alikes_are_not(family):
    tags = FAMILIES[family] if family != LETTER_FAMILY else ["A", "B", "C", "D"]
    callouts = [text(tag, 400 + 450 * i, 900, 12, 30 if family != LETTER_FAMILY else 12) for i, tag in enumerate(tags)]
    lines = plan_lines() + LOOK_ALIKES + callouts
    assert locate(lines, tags) == sorted((tag, (400 + 450 * i, 900)) for i, tag in enumerate(tags))


@pytest.mark.parametrize("wrap", ["({})", "TYPE {}", "#{}", "{} TYP."])
@pytest.mark.parametrize("family", [name for name in FAMILIES if name != LETTER_FAMILY])
def test_a_callout_in_a_balloon_or_with_type_is_still_marked(family, wrap):
    tag = FAMILIES[family][0]
    shown = wrap.format(tag)
    found = locate(plan_lines() + [text(shown, 600, 900, 12, 12 * len(shown) // 2)], [tag])
    assert [item[0] for item in found] == [tag]


@pytest.mark.parametrize("family", [name for name in FAMILIES if name != LETTER_FAMILY])
def test_a_note_or_reference_that_mentions_the_tag_is_not_a_callout(family):
    tag = FAMILIES[family][0]
    mentions = [text(f"SEE {tag}", 600, 900, 12), text(f"REFER TO WALL TYPE {tag} ON A-601", 600, 960, 12, 300),
                text(f"{tag}/A-501", 600, 1020, 12), text(f"{tag}-1", 600, 1080, 12),
                text(f"{tag}.5", 600, 1140, 12)]
    assert locate(plan_lines() + mentions, [tag]) == []


def test_a_grid_bubble_letter_taller_than_the_text_is_not_a_tag():
    bubbles = [text(letter, 100 + 400 * i, 60, 40, 28) for i, letter in enumerate("ABCD")]
    plain = text("C", 1500, 1500, 12, 12)
    assert locate(plan_lines() + bubbles + [plain], ["A", "B", "C", "D"]) == [("C", (1500, 1500))]


def test_a_section_bubble_number_over_a_sheet_number_is_not_a_tag():
    lines = plan_lines() + [text("3", 1800, 1500, 14, 18), text("A-302", 1790, 1520, 14, 40), text("3", 600, 900, 12, 12)]
    assert locate(lines, ["3"]) == [("3", (600, 900))]


def test_a_tag_printed_inside_this_sheets_legend_is_a_definition_not_a_callout():
    lines = plan_lines() + [text("A1", 100, 2200, 12, 30), text("A1", 900, 900, 12, 30)]
    assert locate(lines, ["A1"], regions=[[90, 2190, 150, 2240]]) == [("A1", (900, 900))]


def test_the_right_hand_column_is_not_marked():
    # With no title block to find, the right-hand strip (10% of the width) is left out; a tag left of it stays.
    assert locate(plan_lines() + [text("2A", 3700, 900, 12, 30)], ["2A"]) == []
    assert locate(plan_lines() + [text("2A", 3500, 900, 12, 30)], ["2A"]) == [("2A", (3500, 900))]
