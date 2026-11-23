"""Run one floor plan page through the Kreo AI Search API and draw what it returns. Needs KREO_API_KEY. Spends Kreo usage.

This uploads ONE page of the drawing to Kreo's servers (US/UK hosting; retention is not published). It will not
run without --yes. Each run makes 1 upload, 1 project and one search per type, and prints those counts so they can be
compared with the invoice: Kreo bills per launch and does not say whether that means a file, a page or a search.

Usage (inside the backend container):
  python scripts/kreo_probe.py PDF --page 16 --scale-ratio 64 --out /tmp/kreo.png --yes [--types wall,door,space]
  (--scale-ratio is the N of 1:N; 3/16 inch = 1 foot is 64, 1/8 inch = 1 foot is 96)

The result coordinates are assumed to be pixels at --dpi of the single page. Check the overlay: if the lines do not
sit on the drawing, the assumption is wrong and the output JSON still holds the raw response.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.services.detection.kreo_client import DPIS, TYPES, KreoClient, KreoError  # noqa: E402

COLOURS = {"wall": (230, 0, 0), "door": (0, 110, 255), "window": (0, 170, 60), "space": (255, 140, 0)}
FEET_PER_METER = 3.28084
INCHES_PER_METER = 39.37


def one_page_pdf(pdf: str, page: int) -> bytes:
    source = fitz.open(pdf)
    single = fitz.open()
    single.insert_pdf(source, from_page=page - 1, to_page=page - 1)
    return single.tobytes()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf")
    parser.add_argument("--page", type=int, required=True, help="1-based page number")
    parser.add_argument("--scale-ratio", type=float, required=True)
    parser.add_argument("--dpi", type=int, default=300, choices=DPIS)
    parser.add_argument("--types", default="wall,door,window,space")
    parser.add_argument("--confidence", type=float, default=None)
    parser.add_argument("--out", required=True)
    parser.add_argument("--keep", action="store_true", help="keep the project on Kreo's side (default: delete it)")
    parser.add_argument("--yes", action="store_true", help="confirm that this page may be uploaded to Kreo")
    args = parser.parse_args()
    kinds = [t.strip() for t in args.types.split(",") if t.strip()]
    if not set(kinds) <= set(TYPES):
        sys.exit(f"--types must be a subset of {TYPES}")
    if not args.yes:
        sys.exit("Refusing to upload without --yes: this sends one page of the drawing to Kreo's servers.")

    client = KreoClient(settings.kreo_api_key)
    started = time.monotonic()
    project_id = None
    results: dict[str, dict] = {}
    try:
        key = client.upload(f"page{args.page}.pdf", one_page_pdf(args.pdf, args.page))
        project_id = client.create_project(key, page_index=0, scale_ratio=args.scale_ratio)
        client.wait_for_project(project_id)
        for kind in kinds:
            results[kind] = client.search(project_id, kind, dpi=args.dpi, confidence=args.confidence)
    except KreoError as exc:
        print("KREO ERROR:", exc)
    finally:
        if project_id is not None and not args.keep:
            try:
                client.delete_project(project_id)
            except KreoError as exc:
                print("Could not delete the project on Kreo's side:", exc)

    elapsed = time.monotonic() - started
    page = fitz.open(args.pdf)[args.page - 1]
    pixmap = page.get_pixmap(matrix=fitz.Matrix(args.dpi / 72, args.dpi / 72), alpha=False)
    image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    draw = ImageDraw.Draw(image)
    summary = {}
    for kind, data in results.items():
        lines, contours = data.get("lines") or [], data.get("contours") or []
        for line in lines:
            draw.line([tuple(line["p1"]), tuple(line["p2"])], fill=COLOURS[kind], width=7)
        for contour in contours:
            points = [tuple(p) for p in contour["points"]]
            if len(points) > 1:
                draw.line(points + [points[0]], fill=COLOURS[kind], width=5)
        thickness = sorted(line.get("thickness", 0) for line in lines)
        summary[kind] = {"items": len(lines) + len(contours),
                         "total_length_ft": round(sum(line.get("length", 0) for line in lines) * FEET_PER_METER, 1),
                         "median_thickness_in": round(thickness[len(thickness) // 2] * INCHES_PER_METER, 1) if thickness else None}
    image.save(args.out)
    Path(args.out).with_suffix(".json").write_text(json.dumps(
        {"summary": summary, "kreo_calls": client.counts, "seconds": round(elapsed, 1), "raw": results}, indent=1))
    for kind, info in summary.items():
        print(kind, info)
    print("kreo calls (compare with the invoice):", client.counts, f"| {elapsed:.0f}s")
    print("Coordinates are assumed to be pixels at --dpi; check the overlay before trusting any number.")


if __name__ == "__main__":
    main()
