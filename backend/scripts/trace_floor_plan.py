"""Trace the walls of one vector floor plan page with the Gemini-guided pipeline and draw the result. Spends money.

Usage (inside the backend container):
  python scripts/trace_floor_plan.py PDF --page 16 --ppf 28.125 --out /tmp/plan.png [--max-usd 0.30]
                                     [--tags 2A,3A,5A,6B --lowercase-tags]

Gemini is called about 20 times per page (one floor plan box, one judgement per wall style group). The run stops at
--max-usd (an estimate from token counts) and prints the tokens used. Tags are optional: with --tags, the walls that
tag leader lines touch are drawn in one colour per tag, the other accepted walls in red. The blue line is the
floor plan boundary.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app.services.ai import wall_judge  # noqa: E402
from app.services.detection import floor_walls, tag_walls  # noqa: E402

PALETTE = [(160, 0, 200), (0, 150, 60), (255, 140, 0), (0, 110, 255), (0, 170, 170), (220, 0, 140), (120, 80, 0)]


def tag_boxes(page: fitz.Page, scale: float, tags: set[str], lowercase_only: bool) -> list[dict]:
    matrix = (page.rotation_matrix if page.rotation else fitz.Identity) * fitz.Matrix(scale, scale)
    found = []
    for word in page.get_text("words"):
        text = word[4]
        if text.upper() in tags and (not lowercase_only or text == text.lower()):
            rect = fitz.Rect(word[:4]) * matrix
            found.append({"id": str(len(found)), "tag": text.upper(), "box": [rect.x0, rect.y0, rect.x1, rect.y1]})
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf")
    parser.add_argument("--page", type=int, required=True, help="1-based page number")
    parser.add_argument("--ppf", type=float, required=True, help="pixels per foot at --dpi (from the sheet scale)")
    parser.add_argument("--dpi", type=float, default=150)
    parser.add_argument("--out", required=True)
    parser.add_argument("--max-usd", type=float, default=wall_judge.DEFAULT_CAP_USD)
    parser.add_argument("--tags", default="")
    parser.add_argument("--lowercase-tags", action="store_true")
    args = parser.parse_args()

    page = fitz.open(args.pdf)[args.page - 1]
    scale = args.dpi / 72
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)

    result = wall_judge.trace_floor_walls(page, image, args.dpi, args.ppf, wall_judge.Budget(cap_usd=args.max_usd))
    for group in result.groups:
        print("KEEP" if group["accepted"] else "DROP", group["label"], group["walls"], f"{group['length_ft']}ft",
              group["share"], "|", "; ".join(group["what"]))
    budget = result.budget
    print(f"walls kept {len(result.walls)} | gemini calls {budget.calls} | tokens in/out {budget.input_tokens}/"
          f"{budget.output_tokens} | model {budget.model} | estimated spend ${budget.estimated_usd:.3f}")
    if result.stopped_early:
        print("STOPPED:", result.stopped_early)

    draw = ImageDraw.Draw(image)
    shape = floor_walls.outline(result.walls)
    for geometry in getattr(shape, "geoms", [shape] if shape is not None else []):
        draw.line(list(geometry.exterior.coords), fill=(230, 0, 0), width=5)
        for hole in geometry.interiors:
            draw.line(list(hole.coords), fill=(230, 0, 0), width=5)
    tags = {t.strip().upper() for t in args.tags.split(",") if t.strip()}
    if tags:
        boxes = tag_boxes(page, scale, tags, args.lowercase_tags)
        traced = tag_walls.trace_tags(page, args.dpi, args.ppf, boxes)
        colours = {tag: PALETTE[i % len(PALETTE)] for i, tag in enumerate(sorted(tags))}
        for item in boxes:
            hit = traced[item["id"]]
            if hit and hit["method"] != "nearest":
                for face in hit["boundaries"]:
                    draw.line([tuple(p) for p in face], fill=colours[item["tag"]], width=8)
                draw.rectangle(item["box"], outline=colours[item["tag"]], width=5)
        print("tag colours:", {tag: "#%02x%02x%02x" % rgb for tag, rgb in colours.items()})
    hull = floor_walls.boundary(result.walls, args.ppf)
    if hull is not None:
        draw.line(list(hull.exterior.coords), fill=(0, 90, 255), width=10)
        x0, y0, x1, y1 = (int(v) for v in hull.bounds)
        image = image.crop((max(0, x0 - 120), max(0, y0 - 120), x1 + 120, y1 + 120))
    image.save(args.out)
    Path(args.out).with_suffix(".json").write_text(json.dumps({
        "region": result.region, "groups": result.groups, "walls": [floor_walls.wall_json(w, args.ppf) for w in result.walls],
        "gemini": {"calls": budget.calls, "input_tokens": budget.input_tokens, "output_tokens": budget.output_tokens,
                   "model": budget.model, "estimated_usd": round(budget.estimated_usd, 4)}}, indent=1))


if __name__ == "__main__":
    main()
