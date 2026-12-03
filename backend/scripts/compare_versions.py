"""Offline comparison of Protake checkouts on the text rules of the drawing pipeline.

For each PDF and each checkout, the text functions are run in a separate process that imports that checkout's
`app` package: page text lines, sheet number and title (pdf_processing.guess_sheet_info), page classification from
text (local_page_kind.classify_page_from_text) and wall type rows (wall_pipeline_providers.extract_wall_types).
Nothing calls an AI model, no database is touched, and nothing is written except the optional JSON report.

Usage (from the repo, Git Bash or PowerShell):

    python backend/scripts/compare_versions.py
    python backend/scripts/compare_versions.py --baseline-cd42f47 <backend dir> --baseline-4f4efcb <backend dir> --json <file>

Defaults: current = the backend folder this script lives in; baselines = backend folders of worktrees
`baseline-cd42f47` and `baseline-4f4efcb` placed next to the current worktree folder's parent.
JWT_SECRET is set to a random value when it is not in the environment.
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

DPI = 150
PDFS = [
    r"C:\Users\m.abdullah\Downloads\616 Hartman Lane, Approved NB-GC Plans Q01112944.I1 8.26.26.pdf",
    r"C:\Users\m.abdullah\Downloads\2026-09-10 Spark Lake Grove - Permit Set.pdf",
    r"C:\Users\M604D~1.ABD\AppData\Local\Temp\claude\e52fc19a102cbc9c\561c83a8-f2cf-4efe-8173-629147e42d51\scratchpad\plans.pdf",
    r"C:\Users\M604D~1.ABD\AppData\Local\Temp\claude\e52fc19a102cbc9c\561c83a8-f2cf-4efe-8173-629147e42d51\scratchpad\denny.pdf",
]
SCALE_RE = re.compile(r"\bSCALE\b|\d+\s*/\s*\d+\s*\"?\s*=\s*\d|\b1\s*:\s*\d{2,4}\b|\bN\.?\s?T\.?\s?S\.?\b", re.I)
KINDS = ["floor_plan", "wall_schedule", "other", "detail", "undecided"]

# Expected wall tags per drawing set (normalised: upper case, letters and digits only).
QUEENS_TAGS = ["1", "10", "11", "12", "13", "14", "15", "16", "17", "18", "19", "2A", "3A", "3B", "4", "5A", "6A", "6B",
               "7", "8", "9"]
HARTMAN_TAGS = [f"{n}{s}" for n in "123" for s in "ABCDEF"]
SPARK_TAGS = list("ABCDEF")
DENNY_TAGS = ["A1", "A2", "A3", "A4"]  # and TP-1 must not appear (an extra tag counts as wrong)
EXPECTED = {"queens": QUEENS_TAGS, "hartman": HARTMAN_TAGS, "spark": SPARK_TAGS, "denny": DENNY_TAGS}
# Which expectation set a PDF is scored against (matched on the file name).
FILE_KEYS = [("616 Hartman", "hartman"), ("Spark Lake Grove", "spark"), ("denny.pdf", "denny"), ("plans.pdf", "queens")]


def norm(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def collapse(text: str) -> str:
    return " ".join(text.upper().split())


# ---------------------------------------------------------------- worker: runs inside one checkout's interpreter

def worker(backend: str, pdf: str, out: str) -> None:
    os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))
    sys.path.insert(0, backend)
    import fitz
    from PIL import Image

    from app.services.ai import local_page_kind as lpk
    from app.services.ai import wall_pipeline_providers as wpp
    from app.services.documents import pdf_processing as pp
    from app.services.documents import search

    guess_has_context = "context" in inspect.signature(pp.guess_sheet_info).parameters
    classify_has_title = len(inspect.signature(lpk.classify_page_from_text).parameters) >= 3
    blank = Image.new("RGB", (1, 1))  # extract_wall_types reads text only; the image argument is not used
    errors: list[str] = []

    started = time.perf_counter()
    doc = fitz.open(pdf)
    context = pp.sheet_context(doc) if hasattr(pp, "sheet_context") else None
    print(f"[{backend}] sheet context read in {time.perf_counter() - started:.1f}s", file=sys.stderr, flush=True)
    pages = []
    for index in range(doc.page_count):
        page = doc[index]
        lines = search.page_lines(page, DPI)
        if guess_has_context:
            number, title = pp.guess_sheet_info(page, context)
        else:
            number, title = pp.guess_sheet_info(page)
        if classify_has_title:
            verdict = lpk.classify_page_from_text(lines, number, title)
        else:
            verdict = lpk.classify_page_from_text(lines)
        pages.append({
            "index": index + 1, "lines": lines, "number": number, "title": title,
            "kind": verdict["kind"] if verdict else "undecided",
            "reason": verdict.get("reason") if verdict else None,
            "scale": [line["text"] for line in lines if SCALE_RE.search(line["text"])][:20],
            "a20_text": bool(re.search(r"\bA\s?2\.0\b", " ".join(line["text"] for line in lines))),
        })
    doc.close()

    wall_tags: list[str] = []
    seen: set[str] = set()
    tag_pages: list[list] = []
    rows = review = 0
    info = [page for page in pages if page["kind"] == "wall_schedule"]
    for page in info:
        try:
            types, _usage = wpp.extract_wall_types(blank, page["lines"], page["index"])
        except Exception as exc:  # noqa: BLE001 - a failing page is a result, not a crash
            errors.append(f"page {page['index']}: {str(exc)[:160]}")
            continue
        for entry in types:
            rows += 1
            review += bool(entry.get("requires_review"))
            tag = str(entry["tag"]).strip()
            tag_pages.append([tag, page["index"]])
            if norm(tag) not in seen:
                seen.add(norm(tag))
                wall_tags.append(tag)
    elapsed = time.perf_counter() - started

    result = {
        "backend": backend, "pdf": pdf, "pages": len(pages),
        "no_text": sum(1 for page in pages if not page["lines"]),
        "kinds": dict(Counter(page["kind"] for page in pages)),
        "pages_detail": [{key: value for key, value in page.items() if key != "lines"} for page in pages],
        "wall_tags": wall_tags, "wall_rows": rows, "wall_review_rows": review,
        "info_pages": [page["index"] for page in info], "tag_pages": tag_pages,
        "errors": errors, "seconds": round(elapsed, 2),
        "guess_has_context": guess_has_context, "classify_has_title": classify_has_title,
    }
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False)


# ---------------------------------------------------------------- driver

def expectation_key(pdf: str) -> str | None:
    for fragment, key in FILE_KEYS:
        if fragment.lower() in Path(pdf).name.lower():
            return key
    return None


def run_worker(label: str, backend: str, pdf: str, workdir: str, env: dict) -> dict:
    out = os.path.join(workdir, f"{label}_{Path(pdf).stem[:20].replace(' ', '_')}_{norm(Path(pdf).name)[:12]}.json")
    if os.path.exists(out):
        os.remove(out)
    proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", backend, "--pdf", pdf, "--out", out],
                          cwd=backend, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=3600)
    if proc.returncode != 0 or not os.path.exists(out):
        return {"error": (proc.stderr or proc.stdout)[-600:].strip() or "worker failed"}
    with open(out, encoding="utf-8") as fh:
        return json.load(fh)


def score(pdf: str, result: dict) -> list[tuple[str, str, str]]:
    """(item, status, detail) with status correct, wrong or missing."""
    if "error" in result:
        return [("run", "missing", result["error"][:200])]
    items: list[tuple[str, str, str]] = []
    key = expectation_key(pdf)
    found = {norm(tag): tag for tag in result["wall_tags"]}
    if key:
        expected = EXPECTED[key]
        for tag in expected:
            items.append((f"wall tag {tag}", "correct" if norm(tag) in found else "missing", ""))
        for tag in result["wall_tags"]:
            if norm(tag) not in {norm(e) for e in expected}:
                items.append((f"extra wall tag {tag}", "wrong", "not in the expected set"))
    pages = result["pages_detail"]
    bad = [p["index"] for p in pages if collapse(p["title"]) == "616 HARTMAN LANE"]
    items.append(("no title '616 HARTMAN LANE'", "correct" if not bad else "wrong",
                  f"{len(bad)} page(s) " + str(bad[:5]) if bad else ""))
    if key == "hartman":
        a100 = [p for p in pages if norm(p["number"]) == "A100"]
        if not a100:
            items.append(("A-100 title PROPOSED CELLAR FLOOR", "missing", "no A-100 sheet read"))
            items.append(("A-100 scale 1/8", "missing", "no A-100 sheet read"))
        else:
            page = a100[0]
            title_ok = "PROPOSED CELLAR FLOOR" in collapse(page["title"])
            items.append(("A-100 title PROPOSED CELLAR FLOOR", "correct" if title_ok else "wrong",
                          f"read as '{page['title'][:60]}'"))
            scale_ok = any("1/8" in line for line in page["scale"])
            items.append(("A-100 scale 1/8", "correct" if scale_ok else "wrong",
                          f"scale lines: {page['scale'][:2]}"))
    if key == "spark":
        # Sheet numbers read on the pages whose printed text names A2.0
        a2_read = [norm(p["number"]) for p in pages if p.get("a20_text")]
        if "EX1" in a2_read:
            items.append(("sheet A2.0 not read as EX1", "wrong", f"numbers read: {a2_read[:6]}"))
        elif "A20" in a2_read:
            items.append(("sheet A2.0 not read as EX1", "correct", f"numbers read: {a2_read[:6]}"))
        else:
            items.append(("sheet A2.0 not read as EX1", "missing", f"numbers read: {a2_read[:6]}"))
    return items


def table_line(cells: list, widths: list[int]) -> str:
    return "  ".join(str(cell).ljust(width) for cell, width in zip(cells, widths))


def main() -> None:
    here = Path(__file__).resolve()
    root = here.parents[2]
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    parser.add_argument("--pdf", help=argparse.SUPPRESS)
    parser.add_argument("--out", help=argparse.SUPPRESS)
    parser.add_argument("--current", default=str(here.parents[1]))
    parser.add_argument("--baseline-cd42f47", default=str(root / "baseline-cd42f47" / "backend"))
    parser.add_argument("--baseline-4f4efcb", default=str(root / "baseline-4f4efcb" / "backend"))
    parser.add_argument("--json", help="also write all raw results and scores to this file")
    args = parser.parse_args()
    if args.worker:
        worker(args.worker, args.pdf, args.out)
        return

    versions = [("current", args.current), ("cd42f47", args.baseline_cd42f47), ("4f4efcb", args.baseline_4f4efcb)]
    env = dict(os.environ)
    env.setdefault("JWT_SECRET", secrets.token_hex(32))
    workdir = tempfile.mkdtemp(prefix="compare_versions_")
    report: dict = {}
    totals = {label: Counter() for label, _ in versions}
    for pdf in PDFS:
        name = Path(pdf).name
        print(f"\n== {name}  (expectation set: {expectation_key(pdf) or 'none'})", flush=True)
        widths = [9, 6, 7, 6, 6, 6, 6, 5, 4, 7, 5, 4, 4, 4, 22]
        print(table_line(["version", "pages", "noText", "floor", "wallS", "other", "undec", "WTs", "rows",
                          "seconds", "ok", "bad", "miss", "", "floor plans with scale text"], widths))
        report[name] = {}
        per_version_items = {}
        for label, backend in versions:
            result = run_worker(label, backend, pdf, workdir, env)
            items = score(pdf, result)
            per_version_items[label] = items
            counts = Counter(status for _, status, _ in items)
            for status, value in counts.items():
                totals[label][status] += value
            report[name][label] = {"result": result, "items": items}
            if "error" in result:
                print(table_line([label, "ERROR", result["error"][:120]], [9, 6, 120]), flush=True)
                continue
            kinds = result["kinds"]
            floor_plans = [p for p in result["pages_detail"] if p["kind"] == "floor_plan"]
            with_scale = sum(1 for p in floor_plans if p["scale"])
            print(table_line([label, result["pages"], result["no_text"], kinds.get("floor_plan", 0),
                              kinds.get("wall_schedule", 0), kinds.get("other", 0), kinds.get("undecided", 0),
                              len(result["wall_tags"]), result["wall_rows"], result["seconds"],
                              counts.get("correct", 0), counts.get("wrong", 0), counts.get("missing", 0), "",
                              f"{with_scale}/{len(floor_plans)}"], widths), flush=True)
        for label, _ in versions:
            result = report[name][label]["result"]
            if "error" in result:
                continue
            print(f"  [{label}] wall tags ({len(result['wall_tags'])}): {', '.join(result['wall_tags'])}")
            if result["errors"]:
                print(f"  [{label}] extraction errors: {result['errors'][:3]}")
            for item, status, detail in per_version_items[label]:
                if status != "correct":
                    print(f"  [{label}] {status.upper()}: {item}" + (f" ({detail})" if detail else ""))
        for label, _ in versions:
            print(f"  [{label}] kinds: {report[name][label]['result'].get('kinds', {})}")

    print("\n== Totals over all PDFs (checks scored: correct / wrong / missing)")
    for label, _ in versions:
        counts = totals[label]
        print(f"  {label}: correct {counts['correct']}, wrong {counts['wrong']}, missing {counts['missing']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=1)
        print(f"raw results written to {args.json}")


if __name__ == "__main__":
    main()
