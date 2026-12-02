"""Check the page-type and wall-type rules on a real PDF without calling any model. Costs nothing.

Usage (inside the backend container, or anywhere the backend requirements are installed):
  python scripts/check_page_rules.py PDF [--pages 1-12] [--json out.json]

For every page it prints the sheet number and title read from the title block, what the text rules decide (a floor
plan, a wall information page, or "Jev" when the text cannot settle it and the model would look at the page), and the
wall types the text rules read from the pages that carry them. Use it on a new plan set before trusting a run: the
page kinds and wall tags it prints are the ones the workflow starts from.
"""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

os.environ.setdefault("JWT_SECRET", "check-page-rules-offline-run-0123456789abcdef")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402
from PIL import Image  # noqa: E402

from app.services.ai import wall_pipeline_providers as wp  # noqa: E402
from app.services.ai.local_page_kind import classify_page_from_text, demote_non_wall_sheet  # noqa: E402
from app.services.documents.pdf_processing import guess_sheet_info, sheet_context  # noqa: E402
from app.services.documents.search import page_lines  # noqa: E402

DPI = 150


def page_range(text: str | None, count: int) -> list[int]:
    if not text:
        return list(range(count))
    first, _, last = text.partition("-")
    return list(range(max(int(first) - 1, 0), min(int(last or first), count)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("pdf")
    parser.add_argument("--pages", help="for example 1-12 (default: every page)")
    parser.add_argument("--json", help="also write the result as JSON")
    args = parser.parse_args()

    blank = Image.new("RGB", (8, 8), "white")
    rows, tags = [], Counter()
    with fitz.open(args.pdf) as document:
        context = sheet_context(document)
        for index in page_range(args.pages, document.page_count):
            page = document[index]
            number, title = guess_sheet_info(page, context)
            lines = page_lines(page, DPI)
            outcome = classify_page_from_text(lines, number or None, title or None)
            outcome = demote_non_wall_sheet(outcome, title or None) if outcome else None  # as the workflow does
            kind = outcome["kind"] if outcome else "Jev"
            types = []
            if outcome and outcome["has_wall_types"]:
                found, _ = wp.extract_wall_types(blank, lines, index + 1)
                types = [record["tag"] for record in found]
                tags.update(types)
            rows.append({"page": index + 1, "number": number or f"Page {index + 1}", "title": title, "kind": kind,
                         "reason": outcome["reason"] if outcome else "", "wall_types": types})
            print(f"{index + 1:>3} {rows[-1]['number']:<10} {title[:34]:<34} {kind:<13} {' '.join(types)[:60]}")
    kinds = Counter(row["kind"] for row in rows)
    print(f"\n{len(rows)} pages: " + ", ".join(f"{count} {kind}" for kind, count in kinds.most_common()))
    print(f"wall types read by the text rules: {len(tags)} distinct tags: {' '.join(sorted(tags))}")
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
