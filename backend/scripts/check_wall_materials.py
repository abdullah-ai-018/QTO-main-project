"""Check each wall type's materials per face on a real PDF, without calling any model. Costs nothing.

Usage (inside the backend container, or anywhere the backend requirements are installed):
  python scripts/check_wall_materials.py PDF [--pages 1-12] [--json out.json]
  python scripts/check_wall_materials.py SAVED.json [--json out.json]

SOURCE is a PDF (read with the same offline text rules as check_page_rules.py) or a saved workflow JSON whose
"wall_types" are the rows the pipeline stored for the project (the wall-type catalog). For every wall type it prints what the
app would count: the faces (one-sided or two-sided), the board on each face, the layers, whether studs are counted,
and where each face's material came from:

  PDF        the legend names the board for that face (a side named, "each side", or one board for a wall with a
             single face)
  PDF wall   the legend prints a board but names no side: the board is the wall's, the face is not named
  missing    the face takes board but the PDF prints no material for it: the estimator is asked

A wall type that needs the estimator is flagged "needs estimator input". Nothing is guessed silently.
"""

import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("JWT_SECRET", "check-wall-materials-offline-run-0123456789abcdef")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fitz  # noqa: E402
from PIL import Image  # noqa: E402

from app.services.ai import wall_pipeline_providers as wp  # noqa: E402
from app.services.ai.local_page_kind import classify_page_from_text, demote_non_wall_sheet  # noqa: E402
from app.services.documents.pdf_processing import guess_sheet_info, sheet_context  # noqa: E402
from app.services.documents.search import page_lines  # noqa: E402
from app.services.takeoff import materials, wall_runs  # noqa: E402
from check_page_rules import page_range  # noqa: E402

DPI = 150
NEEDS_INPUT = "needs estimator input"


def _best_per_tag(records: list[dict]) -> list[dict]:
    """One record per wall tag: the best-read one (a legend row that does not need review, then the most specification
    printed), as the project's catalog keeps it."""
    found: dict[str, dict] = {}
    for record in records:
        key = wp.tag_key(record["tag"])
        rank = (not record.get("requires_review"), bool(record.get("legend_row")), record.get("confidence") or 0,
                len(record.get("description") or ""))
        if key not in found or rank > found[key]["_rank"]:
            found[key] = {**record, "_rank": rank}
    for record in found.values():
        record.pop("_rank", None)
    return sorted(found.values(), key=lambda record: wp.tag_key(record["tag"]))


def wall_types_from_saved(path: str) -> list[dict]:
    """The wall types a saved workflow run stored (its "wall_types" rows, one per printed tag)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data["wall_types"] if isinstance(data, dict) else data
    return _best_per_tag([{**row, "page": (row.get("evidence") or {}).get("page_number")} for row in rows])


def wall_types_from_pdf(pdf: str, pages: str | None = None) -> list[dict]:
    """The wall types the offline text rules read from a PDF, one per tag."""
    blank = Image.new("RGB", (8, 8), "white")
    records: list[dict] = []
    with fitz.open(pdf) as document:
        context = sheet_context(document)
        for index in page_range(pages, document.page_count):
            page = document[index]
            number, title = guess_sheet_info(page, context)
            lines = page_lines(page, DPI)
            outcome = classify_page_from_text(lines, number or None, title or None)
            outcome = demote_non_wall_sheet(outcome, title or None) if outcome else None
            if not (outcome and outcome["has_wall_types"]):
                continue
            found, _ = wp.extract_wall_types(blank, lines, index + 1)
            records += [{**record, "page": index + 1, "number": number or f"Page {index + 1}"} for record in found]
    return _best_per_tag(records)


def face_report(entry: dict) -> dict:
    """What the app counts for one wall type, and where each face's material comes from."""
    text = str(entry.get("description") or "")
    condition = wall_runs.condition_defaults(entry)
    cond = SimpleNamespace(notes=text, build=None, sides=condition["sides"], layers=condition["layers"],
                           include_framing=condition["include_framing"], stud_spacing_in=16.0,
                           is_drywall=condition["is_drywall"], tag=entry["tag"], waste_pct=10.0)
    item = SimpleNamespace(evidence=None)
    build = materials.build_of(item, cond)
    named = materials.legend_faces(text)          # None: the PDF names no side for its board
    printed = materials.legend_material(text)     # the board the PDF prints, whichever side it is on
    status = materials.side_status(item, cond)
    takes_board = condition["is_drywall"] is not False  # concrete and masonry take no board, so no face is asked
    faces, flags = [], []
    for n, side in enumerate(build["sides"]):
        if not takes_board or side["layers"] <= 0:
            source = "no board"
        elif side["material"] is None:
            source = "missing"
        elif named is not None and n < len(named):
            source = "PDF"
        elif named is None and printed:
            source = "PDF wall"  # the PDF prints this board, but no side is named for it
        else:
            source = "missing"
        faces.append({"side": side["name"], "material": side["material"] if takes_board else None,
                      "layers": side["layers"] if takes_board else 0, "source": source})
    if not takes_board and wall_runs.mixed_without_board(condition["category"], text):
        flags.append("masonry with studs: the PDF prints no board, so none is counted")
        flags.append(NEEDS_INPUT)
    if takes_board and condition["is_drywall"] is None:
        flags.append("construction not printed: is this wall drywall?")
    if takes_board and any(face["source"] == "missing" for face in faces):
        flags.append("a face has no material printed in the PDF")
    if takes_board and status["unnamed"]:
        flags.append("the PDF names no side for its board: say which faces take it")
    if status["differs"]:
        flags.append("double sided: different boards on the two faces")
    if takes_board and any(flag != "double sided: different boards on the two faces" for flag in flags):
        flags.append(NEEDS_INPUT)
    return {
        "tag": entry["tag"], "page": entry.get("page"), "sheet": entry.get("number"), "category": condition["category"],
        "description": " ".join(text.split())[:160],
        "drywall": condition["is_drywall"], "studs": condition["include_framing"], "layers": condition["layers"],
        "faces_counted": sum(1 for face in faces if face["layers"] > 0), "faces": faces,
        "flags": flags, NEEDS_INPUT: any(flag == NEEDS_INPUT for flag in flags),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("source", help="a plan PDF, or a saved workflow JSON with its wall_types")
    parser.add_argument("--pages", help="for example 1-12 (default: every page)")
    parser.add_argument("--json", help="also write the result as JSON")
    args = parser.parse_args()

    entries = wall_types_from_saved(args.source) if args.source.lower().endswith(".json") else wall_types_from_pdf(
        args.source, args.pages)
    reports = [face_report(entry) for entry in entries]
    for report in reports:
        faces = "; ".join(
            f"{face['side']} {face['material'] or '-'} x{face['layers']} [{face['source']}]" for face in report["faces"])
        print(f"{report['tag']:<5} {str(report['category'] or '')[:30]:<30} studs={'yes' if report['studs'] else 'no ':<3} "
              f"faces={report['faces_counted']} | {faces}")
        for flag in report["flags"]:
            print(f"      - {flag}")
    flagged = [report["tag"] for report in reports if report[NEEDS_INPUT]]
    print(f"\n{len(reports)} wall types; {len(flagged)} need estimator input: {' '.join(flagged) or 'none'}")
    if args.json:
        Path(args.json).write_text(json.dumps(reports, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
