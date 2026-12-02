"""Wall types drawn as titled details (tag and name under each section drawing, construction in leader notes), and the
junk a legend reader must leave out. Layouts as architects print them; no plan set is needed."""

from PIL import Image

from app.services.ai import wall_pipeline_providers as wp
from app.services.takeoff import materials, wall_runs

IMAGE = Image.new("RGB", (10, 10))


def text(string, x, y, height=22, width=None):
    return {"text": string, "box": [x, y, x + (width or min(9 * len(string), 600)), y + height]}


def note(x, y, *rows):
    return [text(row, x, y + 22 * index) for index, row in enumerate(rows)]


def title(x, y, string, rating=None):
    rows = [text(string, x, y, 60), text('SCALE: 1" = 1\'-0"', x + 40, y + 62, 30)]
    return rows + ([text(rating, x + 40, y + 94, 29)] if rating else [])


def sheet():
    """Four details in a row: a block wall with sheathed studs, a non-rated and a rated partition, a furred wall."""
    lines = [
        *title(100, 900, "2A EXTERIOR CONC. BLOCK W/ PANEL SYSTEM"),
        text("EXTERIOR", 120, 100, 30), text("INTERIOR", 600, 100, 30),
        *note(500, 200, "(2) LAYERS OF 5/8\" GLASS MAT", "SHEATHING"),
        *note(500, 260, "4\" METAL STUDS @ 16\" O.C."),
        *note(500, 400, "(2) LAYERS OF 5/8\" TYPE 'X'", "GYPSUM BOARD"),
        *title(900, 900, "3A=NON RATED INTERIOR PARTITION"),
        *note(1100, 200, "5/8\" GYPSUM BOARD"),
        *note(1100, 300, "3 5/8\", 25 Ga. METAL", "STUDS @ 16\" O.C."),
        *note(1100, 400, "5/8\" GYPSUM BOARD (USE", "CEMENT BOARD AT ALL", "TILE AREAS)"),
        *note(1100, 470, "EXISTING FLOOR", "CONSTRUCTION"),
        *note(1000, 700, "NOTE:", "1. USE CEMENT BOARD AT WET LOCATIONS."),
        *title(1700, 900, "3B - 2-HR RATED INTERIOR WALL"),
        *note(1900, 200, "(2) LAYERS OF 5/8\" TYPE X", "GYPSUM BOARD"),
        *note(1900, 300, "3 5/8\" METAL STUDS"),
        *note(1900, 400, "(2) LAYERS OF 5/8\" TYPE X", "GYPSUM BOARD"),
        *title(2500, 900, "2D INTERIOR FURRED WALL", rating="3 HR FIRE RATED"),
        *note(2700, 200, "8\" CONCRETE BLOCK"),
        *note(2700, 300, "7/8\" METAL FURRING CHANNEL"),
        *note(2700, 400, "5/8\" TYPE X GYPSUM BOARD"),
        text("NYC Dept. of Buildings", 3100, 905, 22), text("Date:", 3100, 928, 20), text("08/26/2026", 3100, 950, 20),
    ]
    return lines + [text("FLEXIBLE SEALANT", 40, 1200 + 30 * index) for index in range(30)]  # ordinary page text


def read():
    records, _ = wp.extract_wall_types(IMAGE, sheet(), 1)
    return {record["tag"]: record for record in records}


def test_every_titled_detail_is_a_wall_type_with_its_own_construction():
    types = read()
    assert sorted(types) == ["2A", "2D", "3A", "3B"]
    for record in types.values():
        assert record["legend_row"] and not record["requires_review"]
        for noise in ("SCALE", "Buildings", "08/26/2026", "CEMENT BOARD", "SEALANT", "EXISTING"):
            assert noise not in record["description"]
    assert types["3A"]["description"].startswith("NON RATED INTERIOR PARTITION")
    assert "TYPE X" not in types["3A"]["description"]  # never a neighbour's notes
    assert types["2D"]["description"].startswith("INTERIOR FURRED WALL\n3 HR FIRE RATED")


def test_the_drawn_construction_gives_category_boards_and_sides():
    types = read()
    assert types["3A"]["category"] == types["3B"]["category"] == "steel-stud drywall partition"
    built = {tag: wall_runs.condition_defaults(record) for tag, record in types.items()}
    assert {tag: (b["sides"], b["layers"], b["is_drywall"]) for tag, b in built.items()} == {
        "2A": (1, 2, True), "3A": (2, 1, True), "3B": (2, 2, True), "2D": (1, 1, True)}
    assert materials.legend_material(types["3B"]["description"]) == '5/8" Type X GWB'


def test_large_headed_rows_without_drawing_scales_are_not_read_as_details():
    lines = [line for line in sheet() if not line["text"].startswith("SCALE")]
    assert wp._detail_legend_candidates(lines) == []


def test_non_rated_is_not_rated_and_other_board_spellings_are_read():
    assert wp.wall_category("NON RATED INTERIOR PARTITION") == "partition (construction not printed)"
    assert wp.wall_category("NON-RATED CHASE; 1 HOUR RATED PARTITION").startswith("rated partition")
    assert materials.legend_material('2 LAYERS OF 5/8" UL TYPE SCX GYPSUM BOARD') == '5/8" Type X GWB'
    assert materials.legend_faces('(2) 5/8" TYPE X GWB ON INTERIOR SIDE') == [{"material": '5/8" Type X GWB', "layers": 2}]
    assert materials.legend_faces('PLUMBING CHASE PARTITION\n5/8" GYPSUM BOARD;') is None  # free standing: both faces
    assert wp.STUDS.search('2 1/2" METAL C-H STUDS')


def test_a_size_and_a_tag_bubble_among_notes_are_not_wall_types():
    """A dimension ("EXG 8\"") and a callout bubble drawn twice beside code notes, on a page with no types heading."""
    lines = [
        text('EXG 8" CMU WALL MORTAR FILLED', 800, 400), text("(UL DESIGN #904) ENCLOSURE", 800, 424),
        text("2C", 500, 600, 24, 20), text("TRASH CHUTE WITH 2-HR FIRE RATED SHAFT WALL", 560, 600),
        text("2C", 100, 900, 24, 20), text("SEPARATED BY FIRE BARRIERS WITH A FIRE RATING", 160, 900),
    ]
    records, _ = wp.extract_wall_types(IMAGE, lines, 1)
    assert records == []


def test_scale_and_stamp_lines_are_left_out_of_a_description():
    item = {"text": "2E PLUMBING CHASE WALL\nSCALE: 1\" = 1'-0\"\nNYC Dept. of Buildings\nDate:\n08/26/2026\n"
                    "5/8\" GWB  SCALE: N.T.S.\nAPPROVED\nWALL TYPE PARTITIONS"}
    assert wp._clean_description(item) == '2E PLUMBING CHASE WALL\n5/8" GWB'
