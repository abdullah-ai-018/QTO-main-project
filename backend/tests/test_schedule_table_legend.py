"""Wall types printed as a schedule table (a header row of column names, one row per type), and the two things that
are not wall types: the number of a note, and the layer count of a board ("2x 5/8\" GYPSUM BOARD")."""

from PIL import Image

from app.services.ai import wall_pipeline_providers as wp

IMAGE = Image.new("RGB", (10, 10))


def line(text, x, y, width=None, height=20):
    return {"text": text, "box": [x, y, x + (width or 11 * len(text)), y + height]}


def table(left=300, top=880, tags=("1A", "1C", "2C"), title="SLAB TO SLAB PARTITION"):
    columns = [("STUD SIZE", 78), ("GWB", 177), ("STUD GAUGE", 248), ('24" O.C.', 388), ('16" O.C.', 498), ("FIRE RATING", 600), ("STC", 724), ("INSUL THK", 780)]
    rows = [line(title, left + 40, top - 60), line("LIMITING HEIGHT:", left + 390, top - 75)]
    rows += [line(name, left + dx, top) for name, dx in columns]
    for index, tag in enumerate(tags):
        y = top + 46 + 56 * index
        rows += [line(tag, left + 38, y), line('3-5/8"', left + 94, y), line('5/8"', left + 182, y),
                 line("(25GA)", left + 268, y - 14), line("(20GA)", left + 268, y + 14), line("47", left + 729, y)]
    return rows


def tags(lines, **kwargs):
    types, _ = wp.extract_wall_types(IMAGE, lines, 5, **kwargs)
    return {item["tag"]: item for item in types}


def test_every_row_of_a_schedule_table_is_a_wall_type_with_its_columns():
    found = tags(table())
    assert set(found) == {"1A", "1C", "2C"}
    text = found["2C"]["description"]
    assert "SLAB TO SLAB PARTITION" in text and 'STUD SIZE 3-5/8"' in text and 'GWB 5/8"' in text and "STC 47" in text


def test_code_compliance_table_reads_single_letter_and_alphanumeric_wall_tags():
    rows = [line("FIRE RATING", 100, 100), line("STC", 260, 100), line("GA FILE NO.", 330, 100)]
    for index, (tag, fire, sound, file_no) in enumerate((
        ("D", "1 HR", "45", "UL U419"), ("F", "2 HR", "55", "GA WP 1234"), ("E1", "1 HR", "50", "UL U465")
    )):
        y = 146 + 56 * index
        rows.extend((line(tag, 60, y), line(fire, 100, y), line(sound, 260, y), line(file_no, 330, y)))

    found = tags(rows)
    assert set(found) == {"D", "F", "E1"}
    assert "GA FILE NO." in found["D"]["description"]


def test_tables_side_by_side_keep_their_own_rows():
    found = tags(table() + table(left=1300, tags=("9B", "10C"), title="GLASS PARTITION"))
    assert set(found) == {"1A", "1C", "2C", "9B", "10C"}
    assert "GLASS PARTITION" in found["10C"]["description"] and "SLAB TO SLAB" not in found["10C"]["description"]


def test_a_numbered_note_about_partitions_is_not_a_wall_type():
    notes = [line("PARTITION TYPES", 100, 40),
             line("11", 100, 200), line("ALL PARTITIONS TO BE TYPE 1C UNLESS OTHERWISE NOTED. FOR PARTITION DETAILS REFER TO SHEET G-201.", 140, 200),
             line("3", 100, 400), line("REFER TO THE LATEST EDITION OF THE DIRECTORY FOR ADDITIONAL REQUIREMENTS FOR RATED PARTITIONS.", 140, 400)]
    assert not {"11", "3"} & set(tags(notes))  # 1C, named by the note itself, may still be listed


def test_a_numbered_wall_type_row_is_still_read():
    rows = [line("PARTITION TYPES", 100, 40), line("3", 100, 200), line("1 HR RATED INTERIOR PARTITION, 5/8\" GYPSUM BOARD", 140, 200)]
    assert set(tags(rows)) == {"3"}


def test_a_board_layer_count_is_not_a_wall_tag():
    rows = [line("WALL TYPES", 100, 40), line('2x 5/8" Gypsum Board', 100, 200), line('1x 5/8"  Gypsum Board Type X', 100, 300)]
    assert tags(rows) == {}
