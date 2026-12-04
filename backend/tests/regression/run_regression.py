"""Regression check of the offline text rules on the known plan sets. Costs nothing: no AI model is called, no database
is written, and the model keys are blanked so that any attempt to call one fails at once.

Usage (from the backend folder, Git Bash or PowerShell):

  PLAN_DIR="/c/Users/you/Downloads" python tests/regression/run_regression.py
  PLAN_DIR="C:\\Users\\you\\Downloads" python tests/regression/run_regression.py

PLAN_DIR is the folder that holds the PDFs named in expected.json. Entries whose PDF is not in that folder are listed as
not run. Without PLAN_DIR the script says so and exits 1. Exit code 0 when every check of every PDF found passes, 1
otherwise (also when the run takes 10 minutes or more).

The text rules are the ones backend/scripts/check_page_rules.py uses: page text lines, sheet number and title from the
title block, page classification from text, and wall types read from the legend pages. Expectations are in
expected.json next to this file, each with its source.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve()
BACKEND = HERE.parents[2]
EXPECTED = HERE.with_name("expected.json")
TIME_LIMIT_S = 600
DPI = 150
SCALE_RE = re.compile(r"\bSCALE\b|\d+\s*/\s*\d+\s*\"?\s*=\s*\d|\b1\s*:\s*\d{2,4}\b|\bN\.?\s?T\.?\s?S\.?\b", re.I)

# No model may be reached from this run: the keys are blanked before the app is imported. Setting them to an empty
# string overrides any value in .env.
for _key in ("TYPESAFE_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "KREO_API_KEY"):
    os.environ[_key] = ""
os.environ.setdefault("JWT_SECRET", "regression-offline-run-0123456789abcdef0123456789")
sys.path.insert(0, str(BACKEND))


def norm(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(text).upper())


def collapse(text: str) -> str:
    return " ".join(str(text).upper().split())


def read_pdf(path: Path) -> dict:
    """Run the offline text rules over every page, as check_page_rules.py does. Returns the pages and the wall types."""
    import fitz  # noqa: PLC0415 - imported after the environment is set
    from PIL import Image  # noqa: PLC0415

    from app.services.ai import wall_pipeline_providers as wp  # noqa: PLC0415
    from app.services.ai.local_page_kind import classify_page_from_text, demote_non_wall_sheet  # noqa: PLC0415
    from app.services.documents.pdf_processing import PageRead, guess_sheet_info, sheet_context  # noqa: PLC0415
    from app.services.documents.search import page_lines  # noqa: PLC0415

    blank = Image.new("RGB", (8, 8), "white")  # the text rules read the text lines; the image is not used
    pages: list[dict] = []
    tags: list[str] = []
    with fitz.open(str(path)) as document:
        # Each page is read once, as the upload does.
        reads = {index: PageRead.from_page(document[index]) for index in range(document.page_count)}
        context = sheet_context(reads)
        for index in range(document.page_count):
            page = reads[index]
            number, title = guess_sheet_info(page, context)
            lines = page_lines(page, DPI)
            outcome = classify_page_from_text(lines, number or None, title or None)
            outcome = demote_non_wall_sheet(outcome, title or None) if outcome else None  # as the workflow does
            kind = outcome["kind"] if outcome else "Jev"
            page_tags: list[str] = []
            if outcome and outcome["has_wall_types"]:
                found, _usage = wp.extract_wall_types(blank, lines, index + 1)
                page_tags = [str(record["tag"]).strip() for record in found]
                tags += page_tags
            pages.append({
                "page": index + 1, "number": number or "", "title": title or "", "kind": kind,
                "scale": [line["text"] for line in lines if SCALE_RE.search(line["text"])][:10],
                "tags": page_tags,
            })
    return {"pages": pages, "tags": tags}


def check_set(entry: dict, result: dict) -> list[tuple[str, bool, str]]:
    """(check, passed, exact difference or note) for one plan set."""
    checks: list[tuple[str, bool, str]] = []
    pages = result["pages"]
    found_norm = {norm(tag): tag for tag in result["tags"]}

    expected = entry["wall_tags"]["expected"]
    expected_norm = {norm(tag) for tag in expected}
    missing = [tag for tag in expected if norm(tag) not in found_norm]
    extra = sorted({tag for n, tag in found_norm.items() if n not in expected_norm})
    if expected or extra:
        diff = []
        if missing:
            diff.append("missing: " + " ".join(missing))
        if extra:
            diff.append("extra: " + " ".join(extra))
        checks.append((f"wall tags ({len(expected)} expected, {len(found_norm)} read)", not diff, "; ".join(diff) or "exact"))
    else:
        checks.append((f"wall tags (0 expected, {len(found_norm)} read)", not found_norm,
                       "read: " + " ".join(sorted(found_norm.values())) if found_norm else "none"))

    for tag in entry.get("forbidden_tags", []):
        present = norm(tag["value"]) in found_norm
        checks.append((f"tag {tag['value']} must not appear", not present,
                       f"read as a wall tag ({tag['source']})" if present else "not read"))

    for sheet in entry.get("sheets", []):
        match = [p for p in pages if norm(p["number"]) == norm(sheet["number"])]
        label = f"sheet {sheet['number']}"
        if not match:
            numbers = sorted({p["number"] for p in pages if p["number"]})
            checks.append((label, False, f"no page read as {sheet['number']}; numbers read: {', '.join(numbers[:12])}"))
            continue
        page = match[0]
        if "title" in sheet:
            ok = collapse(sheet["title"]) in collapse(page["title"])
            checks.append((f"{label} title '{sheet['title']}'", ok,
                           "" if ok else f"read as '{page['title'][:60]}' (page {page['page']})"))
        if "scale" in sheet:
            ok = any(sheet["scale"] in line for line in page["scale"])
            checks.append((f"{label} scale {sheet['scale']}", ok,
                           "" if ok else f"scale lines: {page['scale'][:2]} (page {page['page']})"))
        if "title" not in sheet and "scale" not in sheet:
            checks.append((f"{label} read", True, f"page {page['page']}"))

    for forbidden in entry.get("forbidden_numbers", []):
        hits = [p["page"] for p in pages if norm(p["number"]) == norm(forbidden["value"])]
        checks.append((f"no sheet read as {forbidden['value']}", not hits,
                       f"pages {hits[:8]} ({forbidden['source']})" if hits else ""))

    for forbidden in entry.get("forbidden_titles", []):
        hits = [p["page"] for p in pages if collapse(p["title"]) == collapse(forbidden["value"])]
        checks.append((f"no title '{forbidden['value']}'", not hits,
                       f"{len(hits)} page(s) {hits[:8]} ({forbidden['source']})" if hits else ""))

    for sheet in entry.get("not_floor_plans", []):
        # Whatever a classifier answers, the sheet's title must keep it out of the floor plans.
        from app.services.ai.local_page_kind import demote_non_wall_sheet  # noqa: PLC0415

        match = [p for p in pages if norm(p["number"]) == norm(sheet["number"])]
        kept = [p["page"] for p in match
                if demote_non_wall_sheet({"kind": "floor_plan", "evidence": {}}, p["title"])["kind"] == "floor_plan"]
        checks.append((f"sheet {sheet['number']} is not a floor plan", bool(match) and not kept,
                       f"kept as floor_plan: pages {kept}" if kept else "" if match else "sheet not found"))

    limit = entry.get("max_wall_schedule_pages")
    if limit is not None:
        schedules = [p["page"] for p in pages if p["kind"] == "wall_schedule"]
        checks.append((f"wall_schedule pages <= {limit['value']}", len(schedules) <= limit["value"],
                       f"{len(schedules)} pages {schedules[:8]} ({limit['source']})"))
    return checks


def main() -> int:
    plan_dir = os.environ.get("PLAN_DIR", "").strip()
    if not plan_dir:
        print("Set PLAN_DIR to the folder that holds the plan PDFs, for example:")
        print('  PLAN_DIR="/c/Users/you/Downloads" python tests/regression/run_regression.py')
        print("Nothing was checked.")
        return 1
    folder = Path(plan_dir)
    spec = json.loads(EXPECTED.read_text(encoding="utf-8"))

    started = time.perf_counter()
    rows: list[tuple[str, str, str, str]] = []
    not_run: list[str] = []
    counts = Counter()
    for entry in spec["sets"]:
        pdf = folder / entry["file"]
        if not pdf.is_file():
            not_run.append(f"{entry['name']}: {entry['file']} not in PLAN_DIR")
            continue
        set_started = time.perf_counter()
        try:
            result = read_pdf(pdf)
            checks = check_set(entry, result)
        except Exception as exc:  # noqa: BLE001 - a crash is a failed set, not a crash of the run
            checks = [("run", False, f"{type(exc).__name__}: {str(exc)[:200]}")]
        seconds = time.perf_counter() - set_started
        rows.append((entry["name"], f"{seconds:.1f}s", "", ""))
        for check, passed, detail in checks:
            counts["pass" if passed else "fail"] += 1
            rows.append((entry["name"], check, "PASS" if passed else "FAIL", detail))

    total = time.perf_counter() - started
    print()
    print(f"{'set':<16} {'check':<56} {'result':<6} difference")
    print("-" * 110)
    for name, check, status, detail in rows:
        if status == "":
            print(f"{name:<16} {'(set time ' + check + ')':<56}")
            continue
        print(f"{name:<16} {check[:56]:<56} {status:<6} {detail}")
    print("-" * 110)
    for line in not_run:
        print(f"NOT RUN  {line}")
    print(f"checks: {counts['pass']} pass, {counts['fail']} fail; total time {total:.1f}s "
          f"(limit {TIME_LIMIT_S}s, {'within' if total < TIME_LIMIT_S else 'OVER'} the limit)")
    if not rows:
        print("No plan PDF from expected.json was found in PLAN_DIR. Nothing was checked.")
        return 1
    return 0 if counts["fail"] == 0 and total < TIME_LIMIT_S else 1


if __name__ == "__main__":
    sys.exit(main())
