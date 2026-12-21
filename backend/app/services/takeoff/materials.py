"""Drywall material estimates. All rules are rough industry defaults and are editable per project."""

import math
import re
from types import SimpleNamespace

from app.models import DEFAULT_PROJECT_SETTINGS, Classification, TakeoffItem

UNITS = {"linear": "LF", "area": "SF", "count": "EA"}


def _setting(settings: dict, key: str) -> float:
    try:
        return float(settings.get(key, DEFAULT_PROJECT_SETTINGS[key]))
    except (TypeError, ValueError):
        return DEFAULT_PROJECT_SETTINGS[key]


_RATED = r"(?:UL\s+)?TYPE\s*['\"‘’“”]?\s*(?:SC)?X(?![A-Za-z])\s*['\"‘’“”]?"  # TYPE X, TYPE 'X', UL TYPE SCX
# 5/8" GWB, 5/8" TYPE X GYP. BD., 1/2" G.W.B., 5/8" GYPSUM WALLBOARD TYPE 'X', 1/2" CEMENT BOARD / CEMENTITIOUS BACKER
# What a board is called besides its type: "ABUSE, MOLD AND MOISTURE RESISTANT", "FIRE-RESISTANT", "WATER RESISTANT".
_QUALITY = r"(?:abuse|mold|mildew|moisture|water|fire|impact|sound|glass[\s-]?mat|paperless|fiberglass|faced|core|code|resistant|resistance|proof)"
_BOARD = re.compile(
    rf"(?:(?P<t>\d{{1,2}}/\d{{1,2}}|\d{{1,2}}(?=\s*[\"”″]))\s*[\"”″]?\s*)?(?:(?P<r1>{_RATED})[\s,]*)?"
    rf"(?P<q>(?:{_QUALITY}[\s,/&-]*(?:and\s+)?)*)"
    r"(?P<k>GWB|G\.\s?W\.\s?B\.?|GYP(?:SUM)?\.?\s*(?:WALL\s*)?(?:BOARD|BD)\.?|GYPSUM|"
    r"CEMENT(?:ITIOUS)?\s+(?:BACKER\s+)?(?:BOARD|BD\.?|UNITS?)|CEMENT(?:ITIOUS)?\s+BACKER)"
    rf"(?:\s*,?\s*(?P<r2>{_RATED}))?", re.I)


def _board_matches(text: str) -> list[re.Match]:
    """The boards a legend prints. A board with its thickness (5/8" GWB) is a sure reading. A board with no thickness
    ("TYPE X ABUSE, MOLD AND MOISTURE RESISTANT GYPSUM BOARD") counts only when the text prints no thickness at all, so
    a later "GYP. BD." in a note is never taken for one more board."""
    found = list(_BOARD.finditer(text))
    with_thickness = [match for match in found if match.group("t")]
    return with_thickness or found


def has_board(text: str | None) -> bool:
    """Does the text print a board (as opposed to studs, insulation or a liner's framing)?"""
    return bool(_BOARD.search(text or ""))


def _board_name(found: re.Match) -> str:
    thickness, rated, kind = found.group("t"), found.group("r1") or found.group("r2"), found.group("k").upper()
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", found.group("q") or "") if w.lower() != "and"]
    resistant = any(w in ("resistant", "resistance", "proof") for w in words)
    kinds = [w for w in dict.fromkeys(words) if w not in ("resistant", "resistance", "proof")]
    quality = "/".join(kinds) + ("-resistant" if resistant and kinds else "resistant" if resistant else "")
    return (f"{thickness}\" " if thickness else "") + ("Type X " if rated else "") + (f"{quality} " if quality else "") + (
        "cement board" if kind.startswith("CEMENT") else "GWB")


def legend_material(text: str | None) -> str | None:
    """The first board the legend prints for a wall type (for example 5/8" Type X GWB), so a side with no chosen
    material still says what the legend expects there."""
    found = _board_matches(text or "")
    return _board_name(found[0]) if found else None


_LAYER_BEFORE = re.compile(r"(one|two|three|single|double|triple|[123])\)?\s+(?:layers?|ply)\s+(?:of\s*)?$"
                           r"|\((one|two|three|[123])\)\s*$", re.I)  # "(2) 5/8\" TYPE X GWB"
_LAYER_N = {"one": 1, "two": 2, "three": 3, "single": 1, "double": 2, "triple": 3, "1": 1, "2": 2, "3": 3}
# "ON EACH SIDE", "BOTH SIDES", "EA. SIDE", "EACH FACE": the board goes on both faces of the wall.
_EACH_SIDE = re.compile(r"\b(?:each|both|either|two|ea\.?)\s+(?:sides?|faces?)\b", re.I)
# One named face: "ONE SIDE", "INTERIOR SIDE", "KITCHENETTE SIDE", "DRY SIDE", "THE OTHER SIDE", "SIDE B".
_NAMED_SIDE = re.compile(r"\b(?:sides?|faces?)\s+([ab])\b|"
                         # "INT. SIDE", "EXT. FACE" as well as "INTERIOR SIDE": the abbreviation may have its full stop
                         r"\b(?!(?:on|of|the|at|to|per|this|that|which|its|a|an|in|by|w)\b)([a-z][a-z\-]*)\.?\s+(?:sides?|faces?)\b|"
                         r"\bone[\s-]sided\b", re.I)
_OPPOSITE = {"other", "opposite", "second", "reverse", "b"}
_FIRST = {"one", "single", "1", "first", "a"}
# A board named as the other choice ("... FOR DRY WALL OR ONE LAYER OF 1/2" CEMENT BOARD FOR WET WALL") is an
# alternative, not one more layer; "ON TOP OF THE BASE LAYER OF 5/8" GWB" points back at a board already counted.
_ALTERNATIVE = re.compile(r"\bor\b[^.]{0,30}$", re.I)
_REFERENCE = re.compile(r"\bbase\s+layers?\s+(?:of\s*)?$", re.I)
_ABBREVIATIONS = {"OC", "MAX", "MIN", "MTL", "GA", "EA", "BD", "GYP", "TYP", "NO", "AFF", "EQ", "SIM", "APPROX",
                  "DIA", "FT", "IN", "W", "STL", "CONT", "GALV", "REQ", "INSUL", "FIN", "FL", "EXT", "INT"}


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence around text[start:end]: a side named in another sentence ("... ON EXTERIOR SIDE" of the
    sheathing) is not about this board. Abbreviations such as O.C., MAX. and GYP. BD. do not end a sentence."""
    def ends_at(dot: int) -> bool:
        word = re.search(r"([A-Za-z.]+)$", text[:dot])
        token = (word.group(1) if word else "").replace(".", "").upper()
        return not (token in _ABBREVIATIONS or len(token) == 1)

    stops = [m.start() for m in re.finditer(r"\.(?=\s|$)", text) if ends_at(m.start())]
    stops = sorted(stops + [m.start() for m in re.finditer(r";(?=\n|$)", text)])  # one note or clause per line
    before = max((s + 1 for s in stops if s < start), default=0)
    after = min((s for s in stops if s >= end), default=len(text))
    return before, after


def _layers_before(text: str, start: int) -> int:
    before = _LAYER_BEFORE.search(text[max(0, start - 30):start])
    return _LAYER_N[(before.group(1) or before.group(2)).lower()] if before else 1


def legend_faces(text: str | None) -> list[dict] | None:
    """The faces of a wall type as its legend prints them, or None when the legend does not say which side.

    One entry per face that takes board, {"material", "layers"}: two entries for a wall with board on both faces (the
    same board, or a different one on each face), one entry for a wall with board on one face only. Each board is
    read with the side its own sentence names (after the board, else before it):

    - "5/8" TYPE X GWB EACH SIDE" -> both faces, the same board;
    - "5/8" GWB ON ONE SIDE", "... INTERIOR SIDE", "FURRING ON KITCHENETTE SIDE w/ 5/8" GWB" -> one face;
    - "5/8" GWB ON SIDE A, 1/2" CEMENT BOARD ON SIDE B", "... DRY SIDE ... WET SIDE" -> two faces, different boards;
    - "... FOR DRY WALL OR ONE LAYER OF 1/2" CEMENT BOARD FOR WET WALL" -> the alternative is not counted;
    - "... ON TOP OF THE BASE LAYER OF 5/8" GWB" -> the base layer is not counted twice.
    """
    text = text or ""
    found_all = _board_matches(text)
    boards = []  # the boards that add a layer: not an alternative, not a pointer back at the base layer
    for n, found in enumerate(found_all):
        lead = text[found_all[n - 1].end() if n else 0:found.start()]
        if not (_ALTERNATIVE.search(lead) or _REFERENCE.search(text[max(0, found.start() - 30):found.start()])):
            boards.append(found)
    if not boards:
        return None
    faces: list[list[tuple[str, int]]] = [[], []]
    names: dict[str, int] = {}
    last: int | None = None
    named = False
    for n, found in enumerate(boards):
        previous_end = boards[n - 1].end() if n else 0
        next_start = boards[n + 1].start() if n + 1 < len(boards) else len(text)
        begin, stop = _clause_bounds(text, found.start(), found.end())
        tail = text[found.end():min(next_start, stop, found.end() + 120)]
        head = text[max(begin, previous_end):found.start()]
        board = (_board_name(found), _layers_before(text, found.start()))
        side = _EACH_SIDE.search(tail) or (None if _NAMED_SIDE.search(tail) else _EACH_SIDE.search(head))
        if side:
            faces[0].append(board)
            faces[1].append(board)
            named = True
            continue
        one = _NAMED_SIDE.search(tail) or _NAMED_SIDE.search(head)
        if not one:
            continue  # this sentence names no side: the board is not placed (a label, or a legend that does not say)
        name = (one.group(1) or one.group(2) or "one").lower()
        if name in _OPPOSITE:
            face = 1 - last if last is not None else 1
        elif name in _FIRST and last is None:
            face = 0
        elif name in names:
            face = names[name]
        else:
            face = 0 if 0 not in names.values() and not (name in _FIRST and last == 0) else 1
            names[name] = face
        faces[face].append(board)
        last, named = face, True
    if not named:
        # A chase wall, a furring or a liner with one board and no side named is built against another wall: the
        # board goes on its one open face ("PLUMBING CHASE ... w/ ONE LAYER OF 1/2" CEMENT BOARD ON TOP").
        # A "chase partition", or a chase framed with two rows or pairs of studs, stands free and has two faces.
        if len(boards) == 1 and re.search(r"\b(?:chase|furr(?:ing|ed)|liner)\b", text, re.I) and not re.search(
                r"\bchase\s+partition\b|\b(?:pairs?|double\s+rows?)\s+of\b[^.]{0,30}\bstuds?\b", text, re.I):
            return [{"material": _board_name(boards[0]), "layers": _layers_before(text, boards[0].start())}]
        # Two different boards, one layer of each, and no side named ("(1) LAYER 5/8" GWB AND (1) LAYER 1" GWB"): a wall
        # takes one board a face, so the first board is one face and the second the other.
        if len(boards) == 2 and _board_name(boards[0]) != _board_name(boards[1]) \
                and all(_layers_before(text, b.start()) == 1 for b in boards):
            return [{"material": _board_name(b), "layers": 1} for b in boards]
        return None
    result = []
    for face in faces:
        if face:
            materials = list(dict.fromkeys(material for material, _ in face))
            result.append({"material": " + ".join(materials), "layers": sum(layers for _, layers in face)})
    return result


def legend_sides(text: str | None, count: int) -> list[dict | None]:
    """What the legend prints for each of `count` sides of a wall type: {"material", "layers"}, or None where it says
    nothing. A side the legend leaves bare (a one-sided wall counted with two sides) gets no board."""
    faces = legend_faces(text)
    if faces is None or count < 1:
        return [None] * max(count, 0)
    return (faces + [{"material": None, "layers": 0}] * count)[:count]


# "3-5/8\" METAL STUDS", "2 1/2\" STEEL STUDS", "4\" STUDS": a size with a fraction or an inch mark, then the kind
_STUD_SIZE = re.compile(r"(?:(\d+(?:-\d+/\d+|\s\d+/\d+)|\d+(?=\s*[\"”″]))\s*[\"”″]?\s*)?(METAL|STEEL|WOOD)?\s*STUDS?\b", re.I)


def material_options(texts: list[str | None]) -> dict:
    """The boards, stud sizes and layer counts that a project's wall-type texts print, in the order they are first
    printed. The popup offers only these: nothing is added from a built-in list, and anything else is typed as "other".

    Boards are the names the legend readings use ('5/8" Type X GWB'); a stud size is kept as printed ('3-5/8" metal studs').
    """
    boards: list[str] = []
    studs: list[str] = []
    layers: set[int] = set()
    for text in texts:
        text = text or ""
        for face in legend_faces(text) or []:
            layers.add(face["layers"])
            boards += [name for name in face["material"].split(" + ") if name not in boards]
        printed = legend_material(text)
        if printed and printed not in boards:
            boards.append(printed)
        for found in _STUD_SIZE.finditer(text):
            size, kind = found.group(1), (found.group(2) or "").lower()
            label = (f'{" ".join(size.split())}" ' if size else "") + (f"{kind} studs" if kind else "studs")
            if label not in studs:
                studs.append(label)
    return {"boards": boards, "studs": studs, "layers": sorted(layers)}


def decision_faces(c) -> list[dict] | None:
    """The faces Gemini decided for a wall type whose legend names none, when it was sure of them."""
    from app.services.ai.wall_decision import sure
    decision = (getattr(c, "drywall_proof", None) or {}).get("decision")
    return list(decision["faces"]) if sure(decision) and (decision.get("for") or "") == " ".join(str(getattr(c, "notes", "") or "").split()) else None


def build_of(item, c) -> dict:
    """What goes on each side of a wall run: its own choice, else its wall type's, else the type's layers and sides.

    "explicit" is true when the estimator chose it (layers of zero then mean no board at all on that side).

    A wall whose tag the sheets define differently carries its own sheet's definition (evidence "legend"), which stands
    in for the wall type's description.
    """
    evidence = getattr(item, "evidence", None) or {}
    legend = evidence.get("legend")
    if legend:
        c = SimpleNamespace(notes=legend["text"], build=getattr(c, "build", None), layers=legend["layers"],
                            sides=legend["sides"], include_framing=legend["include_framing"],
                            stud_spacing_in=c.stud_spacing_in)
    printed = legend_material(getattr(c, "notes", None))
    # A board the legend prints for a named face says which face; a board printed with no side named is the wall's, so
    # it may stand in for a face with no material of its own. A face the legend names but prints no board for gets none.
    named = legend_faces(getattr(c, "notes", None)) is not None
    for source in (evidence.get("build"), getattr(c, "build", None)):
        if isinstance(source, dict) and source.get("sides"):
            # A face of a double-traced wall keeps its own build even with no material on it (the bare face of a
            # one-faced wall type): reading the legend there instead would board that one face a second time.
            if printed and not evidence.get("face") and not any(side.get("material") for side in source["sides"][:2]):
                continue  # saved with no material at all: not a real choice, so the legend's reading stands
            framing = source.get("framing") if isinstance(source.get("framing"), dict) else {}
            # A side that takes board but was saved without a material gets the board the legend prints for it, so a
            # wall never shows "material not chosen" when the legend says what it is.
            read = legend_sides(getattr(c, "notes", None), 2)
            return {
                "sides": [{"name": str(side.get("name") or f"Side {chr(65 + n)}"),
                           "material": side.get("material") or (
                               ((read[n] or {}).get("material") or (None if named else printed))
                               if int(side.get("layers") or 0) > 0 else None),
                           "layers": max(0, int(side.get("layers") or 0))} for n, side in enumerate(source["sides"][:2])],
                "include_framing": bool(framing.get("include", c.include_framing)),
                "stud_spacing_in": float(framing.get("spacing_in") or c.stud_spacing_in), "explicit": True,
            }
    read = legend_sides(getattr(c, "notes", None), c.sides)
    decided = decision_faces(c)
    if decided is not None and legend_faces(getattr(c, "notes", None)) is None:
        read = (decided + [{"material": None, "layers": 0}] * 2)[:2]
        return {"sides": [{"name": f"Side {chr(65 + n)}", "material": read[n]["material"], "layers": read[n]["layers"]} for n in range(2)],
                "include_framing": c.include_framing, "stud_spacing_in": c.stud_spacing_in, "explicit": False, "decided": True}
    return {"sides": [{"name": f"Side {chr(65 + n)}", "material": read[n]["material"] if read[n] else printed,
                       "layers": read[n]["layers"] if read[n] else c.layers} for n in range(c.sides)],
            "include_framing": c.include_framing, "stud_spacing_in": c.stud_spacing_in, "explicit": False,
            **({"applies": legend["is_drywall"] is not False} if legend else {})}


def side_status(item, c) -> dict:
    """Whether the sides of a wall carry different boards (so it should be double traced), whether a side that takes
    board still has no material ("missing"), and whether both faces take the wall's board although the legend names no
    side for it ("unnamed": the second face is not printed, so the estimator is asked). Both of the last two mean
    "needs estimator input"."""
    build = build_of(item, c)
    sides = build["sides"]
    notes = ((getattr(item, "evidence", None) or {}).get("legend") or {}).get("text") or getattr(c, "notes", None)
    covered = [s for s in sides if s["layers"] > 0]
    # Only a wall with board on BOTH faces can be "double sided"; a face with no board makes it a one-sided wall.
    return {"differs": len(covered) == 2 and (covered[0]["material"], covered[0]["layers"]) != (covered[1]["material"], covered[1]["layers"]),
            "missing": any(not s["material"] for s in covered),
            "unnamed": (not build["explicit"] and not build.get("decided") and len(covered) == 2 and legend_faces(notes) is None
                        and legend_material(notes) is not None)}


def second_face(item, ids: set) -> bool:
    """True for the second trace of a double-traced wall: it carries one face's board, while its first trace carries
    the wall's length, area and framing (counting them twice would double the wall)."""
    ev = getattr(item, "evidence", None) or {}
    return ev.get("face") == "B" and ev.get("twin_of") in ids


def valid_parts(evidence: dict | None) -> list[dict]:
    """The parts a wall was split into (share of its length and its own height), or [] when it has none or they are
    not usable. Shares are kept instead of feet so a later change of scale keeps the parts consistent."""
    parts = (evidence or {}).get("parts")
    if not isinstance(parts, list) or not parts:
        return []
    clean = []
    for part in parts:
        share, height = (part or {}).get("share"), (part or {}).get("height_ft")
        if not (isinstance(share, (int, float)) and isinstance(height, (int, float)) and share > 0 and height > 0):
            return []
        clean.append({"share": float(share), "height_ft": float(height), "height_label": str(part.get("height_label") or ""),
                      "source": part.get("source") or "estimator"})
    return clean if abs(sum(p["share"] for p in clean) - 1) <= 0.001 else []


def item_parts(item, floor_height: dict, condition) -> list[dict]:
    """The wall as parts: {share, height_ft, height_label, source}. A wall with no parts is one part at its height."""
    parts = valid_parts(getattr(item, "evidence", None))
    if parts:
        return parts
    chosen = (getattr(item, "evidence", None) or {}).get("height_label") or ""
    return [{"share": 1.0, "height_ft": item_height(item, floor_height, condition), "height_label": chosen, "source": "estimator"}]


def item_height(item, floor_height: dict, condition) -> float:
    """The height a traced wall uses: the height chosen for that wall (ceiling, deck, floor to floor, or typed), else
    the floor's saved height, else the wall type's own height. A wall with parts gives the area-weighted height, so
    length x height is exactly the sum of length x share x height of each part."""
    parts = valid_parts(getattr(item, "evidence", None))
    if parts:
        return sum(p["share"] * p["height_ft"] for p in parts)
    chosen = (getattr(item, "evidence", None) or {}).get("height_ft")
    if isinstance(chosen, (int, float)) and chosen > 0:
        return float(chosen)
    return floor_height.get(item.sheet_id) or condition.height_ft


def item_height_is_set(item, floor_height: dict) -> bool:
    chosen = (getattr(item, "evidence", None) or {}).get("height_ft")
    return bool(chosen) or bool(valid_parts(getattr(item, "evidence", None))) or bool(floor_height.get(item.sheet_id))


# Faces that are not finished with drywall tape and mud.
_NOT_TAPED = re.compile(r"cement|backer|plywood|plaster|concrete|masonry|cmu|tile", re.I)


def sheet_groups(c, detail: list[dict], settings: dict) -> list[dict]:
    """Group board by material and purchase size so different products are rounded separately."""
    cement = (_setting(settings, "cement_board_width_ft"), _setting(settings, "cement_board_length_ft"))
    groups: dict[tuple, dict] = {}
    for d in detail:
        material = " ".join((d.get("material") or "").split())
        w, length = cement if re.search(r"cement|backer", material, re.I) else (c.board_width_ft, c.board_length_ft)
        group = groups.setdefault((material.casefold(), w, length),
                                  {"material": material, "size": f"{w:g}x{length:g}", "area": w * length, "sqft": 0.0})
        group["sqft"] += d["sqft"]
    return [{**group, "sqft": round(group["sqft"], 2)} for group in groups.values()]


def _material_variants(counted: list) -> list[dict]:
    """Count physical walls with the same effective face materials and layers together."""
    by_wall: dict[str | int, tuple[float, list]] = {}
    for _, wall, height, build, _, applies in counted:
        _, faces = by_wall.setdefault(getattr(wall, "id", None) or id(wall), (wall.quantity * height, []))
        if applies:
            faces.extend(side for side in build["sides"] if side["layers"])
    groups: dict[tuple, dict] = {}
    for area, faces in by_wall.values():
        faces.sort(key=lambda side: (side["name"], side["material"] or "", side["layers"]))
        key = tuple((side["name"], " ".join((side["material"] or "").casefold().split()), side["layers"]) for side in faces)
        group = groups.setdefault(key, {"item_count": 0, "wall_sqft": 0.0, "faces": faces})
        group["item_count"] += 1
        group["wall_sqft"] += area
    return [{**group, "wall_sqft": round(group["wall_sqft"], 2)} for group in groups.values()]


def summarize(classifications: list[Classification], items: list[TakeoffItem], settings: dict,
              ppf_by_sheet: dict[str, float | None] | None = None,
              height_by_sheet: dict[str, float | None] | None = None) -> dict:
    """The quantities of every wall type. ppf_by_sheet is accepted for older callers and no longer used: doors and
    windows are not cut out of the board.

    height_by_sheet (sheet id -> wall height in feet) is the height entered for each floor. A wall traced on a floor
    with a saved height uses that height; any other wall falls back to its condition's own height."""
    screws_per_sqft = _setting(settings, "screws_per_sqft")
    tape_per_1000 = _setting(settings, "tape_ft_per_1000_sqft")
    mud_per_1000 = _setting(settings, "mud_buckets_per_1000_sqft")

    by_class: dict[str, list[TakeoffItem]] = {}
    for it in items:
        by_class.setdefault(it.classification_id, []).append(it)

    # Doors and windows are counted, but never cut out of the wall board: the estimator's rule is to take the wall
    # area whole (the board saved at an opening is used up as waste and at the header).
    opening_qty: dict[str, int] = {}
    for c in classifications:
        if c.kind == "count" and c.opening_width_ft and c.opening_height_ft:
            counted = int(sum(i.quantity or 0 for i in by_class.get(c.id, [])))
            opening_qty[c.id] = counted or (c.schedule_qty or 0)

    rows = []
    totals = {"board_sqft": 0.0, "board_sheets": 0, "studs": 0, "track_lf": 0.0,
              "screws": 0, "tape_lf": 0.0, "mud_buckets": 0.0}

    for c in classifications:
        all_its = by_class.get(c.id, [])
        ids = {getattr(i, "id", None) for i in all_its}
        its = [i for i in all_its if not second_face(i, ids)]
        qty = sum(i.quantity or 0.0 for i in its)
        missing_scale = any(i.quantity is None for i in its)
        row = {
            "classification_id": c.id,
            "name": c.name,
            "kind": c.kind,
            "color": c.color,
            "unit": UNITS[c.kind],
            "quantity": round(qty, 2),
            "item_count": len(its),
            "missing_scale": missing_scale,
            "wall_sqft": 0.0,
            "board_sqft": 0.0,
            "board_sheets": 0,
            "board_size": f"{c.board_width_ft:g}x{c.board_length_ft:g}",
            "studs": 0,
            "track_lf": 0.0,
            "screws": 0,
            "tape_lf": 0.0,
            "mud_buckets": 0.0,
            "openings_deducted_sqft": 0.0,
            "headers_added_sqft": 0.0,  # board above doors where the wall stops at the door
            "openings_in_wall_gaps": 0,  # doors not deducted: their wall already stops there
            "opening_qty": opening_qty.get(c.id),
            "height_ft": None,          # the one height used, when every run of this wall type uses the same
            "heights_ft": [],           # every height used
            "height_from_floor": True,  # false when some run fell back to the condition's own height
            "board_applies": getattr(c, "is_drywall", None) is not False,  # concrete and masonry walls are measured but take no board
            "sides_detail": [],         # per side: the material, its layers and the square feet of it
            "material_variants": [],
        }

        board = 0.0
        if c.kind == "linear":
            floor_height = height_by_sheet or {}
            # The second face of a double-traced wall takes its length and height from the first trace: its own line is
            # drawn a little way off, so it is not exactly as long as the wall.
            first = {getattr(i, "id", None): i for i in all_its}
            walls = [(i, first[i.evidence["twin_of"]] if second_face(i, ids) else i) for i in all_its]
            heights = [(i, wall, item_height(wall, floor_height, c)) for i, wall in walls if wall.quantity]
            wall_area = sum(wall.quantity * height for i, wall, height in heights if not second_face(i, ids))
            used = sorted({round(p["height_ft"], 2) for _, wall, _ in heights for p in item_parts(wall, floor_height, c)})
            row["heights_ft"] = used
            row["height_ft"] = used[0] if len(used) == 1 else None
            row["height_from_floor"] = all(item_height_is_set(wall, floor_height) for _, wall, _ in heights)
            # Each run counts its own build when it has one, else its wall type's: per side, the layers of board.
            gross, studs, track, detail, applies_any = 0.0, 0, 0.0, {}, False
            counted = []
            for i, wall, height in heights:
                build = build_of(i, c)
                faces = sum(side["layers"] for side in build["sides"])
                counted.append((i, wall, height, build, faces, faces > 0 if build["explicit"] else build.get("applies", row["board_applies"])))
            # A wall boarded only on its second face is still a boarded wall: its first trace carries the framing.
            boarded_behind = {i.evidence["twin_of"] for i, *_, applies in counted if applies and second_face(i, ids)}
            for i, wall, height, build, faces, applies in counted:
                if not applies and getattr(i, "id", None) not in boarded_behind:
                    continue
                applies_any, area = True, wall.quantity * height
                # The board is exactly what the sides carry (the same numbers the per-side detail shows), so a
                # one-sided wall counts one face and a wall with board on both faces counts two.
                gross += area * faces
                for side in build["sides"]:
                    if side["layers"]:
                        key = (side["name"], side["material"], side["layers"])
                        detail[key] = detail.get(key, 0.0) + area * side["layers"]
                if build["include_framing"] and not second_face(i, ids):
                    studs += math.ceil(i.quantity * 12 / build["stud_spacing_in"]) + 1  # one a spacing, plus the closing stud
                    track += i.quantity * 2  # top + bottom track
            if heights:
                row["board_applies"] = applies_any
            row["material_variants"] = _material_variants(counted)
            row["sides_detail"] = [{"side": side, "material": material, "layers": layers, "sqft": round(sqft, 2)}
                                   for (side, material, layers), sqft in sorted(detail.items(), key=lambda kv: str(kv[0][0]))]
            board = gross  # no door or window is cut out (see above)
            row["wall_sqft"] = round(wall_area, 2)
            row["studs"] = studs
            row["track_lf"] = round(track, 2)
        elif c.kind == "area":
            board = qty * c.layers

        if board > 0:
            # Tape and joint compound are for gypsum faces: cement board, plywood or plaster are not taped and mudded.
            taped = board
            if c.kind == "linear" and row.get("sides_detail"):
                taped = sum(d["sqft"] for d in row["sides_detail"] if not _NOT_TAPED.search(d["material"] or ""))
            groups = sheet_groups(c, row["sides_detail"], settings) if c.kind == "linear" and row.get("sides_detail") else []
            if groups:
                row["board_sheets"] = sum(math.ceil(g["sqft"] * (1 + c.waste_pct / 100) / g["area"]) for g in groups)
                row["board_size"] = " + ".join(dict.fromkeys(g["size"] for g in groups))
            else:
                row["board_sheets"] = math.ceil(board * (1 + c.waste_pct / 100) / (c.board_width_ft * c.board_length_ft))
            row["board_sqft"] = round(board, 2)
            row["screws"] = math.ceil(board * screws_per_sqft)
            row["tape_lf"] = round(taped / 1000 * tape_per_1000, 1)
            row["mud_buckets"] = round(taped / 1000 * mud_per_1000, 1)

        if c.kind == "count" and opening_qty.get(c.id) is not None and not its:
            row["quantity"] = opening_qty[c.id]  # nothing counted yet: show the schedule quantity
        for k in totals:
            totals[k] += row[k]
        rows.append(row)

    totals = {k: round(v, 2) if isinstance(v, float) else v for k, v in totals.items()}
    return {"rows": rows, "totals": totals, "settings": {**DEFAULT_PROJECT_SETTINGS, **settings}}


def summarize_by_sheet(classifications: list[Classification], items: list[TakeoffItem], settings: dict,
                       sheets: list, height_by_sheet: dict[str, float | None] | None = None) -> list[dict]:
    """The quantities of every floor plan that has takeoff on it, in plan order: for each, one row per wall type
    (or area, or count) that has something on that plan, counted the same way as the project summary."""
    by_sheet: dict[str, list[TakeoffItem]] = {}
    for it in items:
        by_sheet.setdefault(it.sheet_id, []).append(it)
    tags = {c.id: getattr(c, "tag", "") or "" for c in classifications}
    out = []
    for sheet in sheets:
        if sheet.id not in by_sheet:
            continue
        rows = summarize(classifications, by_sheet[sheet.id], settings, None, height_by_sheet)["rows"]
        rows = [{**row, "tag": tags[row["classification_id"]]} for row in rows if row["item_count"]]
        if rows:
            out.append({"sheet_id": sheet.id, "number": sheet.number, "title": sheet.title, "rows": rows})
    return out
