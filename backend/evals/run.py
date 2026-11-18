"""Eval runner. Offline and free: no network, no API keys.

    python -m evals.run --suite all            # unit tests + golden sheets
    python -m evals.run --suite golden --json  # machine-readable

Prints `case | metric | value | threshold | pass`, writes evals/report.json, exits 1 on any failure.
Golden sheets: evals/golden/*.json (synthetic, committed) plus data/benchmark/golden/*.json (real client
sheets, git-ignored, only on machines that have them).
"""

import argparse
import datetime
import glob
import json
import math
import os
import subprocess
import sys

import fitz

from app.services.detection.raster_walls import detect_raster
from app.services.detection.wall_detect import detect
from evals import fixtures

HERE = os.path.dirname(__file__)
GOLDEN_DIRS = [os.path.join(HERE, "golden"), "/app/data/benchmark/golden"]
THRESHOLDS = json.load(open(os.path.join(HERE, "thresholds.json")))


# ---- wall-level matching ---------------------------------------------------------------------
def _seg(w):
    (x1, y1), (x2, y2) = w["points"]
    L = math.hypot(x2 - x1, y2 - y1) or 1e-9
    return x1, y1, (x2 - x1) / L, (y2 - y1) / L, L


def pair_iou(a, b, ppf, max_dist_ft=1.0, max_angle_deg=5.0):
    """1-D overlap IoU of two centrelines on the same line, else 0. Same line = within max_angle and
    b's midpoint within max_dist of a's line."""
    ax, ay, aux, auy, aL = _seg(a)
    bx, by, bux, buy, bL = _seg(b)
    if math.degrees(math.acos(min(1.0, abs(aux * bux + auy * buy)))) > max_angle_deg:
        return 0.0
    mx, my = bx + bux * bL / 2, by + buy * bL / 2
    if abs((mx - ax) * -auy + (my - ay) * aux) > max_dist_ft * ppf:
        return 0.0
    t = sorted(((bx - ax) * aux + (by - ay) * auy, (bx + bux * bL - ax) * aux + (by + buy * bL - ay) * auy))
    inter = max(0.0, min(aL, t[1]) - max(0.0, t[0]))
    return inter / (aL + (t[1] - t[0]) - inter)


def match(detected, truth, ppf, min_iou=0.5):
    """Greedy one-to-one match, best IoU first. Returns precision, recall, mean IoU of matches."""
    pairs = sorted(((pair_iou(t, d, ppf), i, j) for i, d in enumerate(detected) for j, t in enumerate(truth)),
                   reverse=True)
    used_d, used_t, ious = set(), set(), []
    for iou, i, j in pairs:
        if iou < min_iou:
            break
        if i not in used_d and j not in used_t:
            used_d.add(i)
            used_t.add(j)
            ious.append(iou)
    return (len(ious) / len(detected) if detected else 0.0, len(ious) / len(truth) if truth else 0.0,
            sum(ious) / len(ious) if ious else 0.0)


# ---- golden sheets ---------------------------------------------------------------------------
def run_golden_case(g):
    inp, ppf = g["input"], g["scale"]["pixels_per_foot"]
    if inp["kind"] == "seed_demo":
        res = detect(fixtures.demo_page(), fixtures.DPI, ppf)
    elif inp["kind"] == "seed_demo_scan":
        res = detect_raster(fixtures.demo_scan(inp["tilt_deg"]), ppf)
    elif inp["kind"] == "pdf":
        with fitz.open(inp["path"]) as doc:
            res = detect(doc[inp["page"]], inp.get("dpi", fixtures.DPI), ppf, inp.get("rect"), **inp.get("opts", {}))
    else:
        raise ValueError(f"unknown input kind {inp['kind']!r}")
    truth = fixtures.demo_walls_px(inp.get("tilt_deg", 0.0)) if g["truth"] == "seed_demo" else g["truth"]
    walls, exp = res["walls"], g["expected"]
    lf = res["stats"]["total_lf"]
    p, r, iou = match(walls, truth, ppf)
    return {
        "lf_error_pct": abs(lf - exp["total_lf"]) / exp["total_lf"] * 100,
        "wall_count_delta": abs(len(walls) - exp["wall_count"]),
        "spans_opening": sum(w["spans_opening"] for w in walls),
        "precision": p, "recall": r, "mean_iou": iou,
        "source_ok": float(res["stats"]["source"] == g["source"]),
    }


def golden_limits(g):
    """Max-type limits come from the golden file, min-type from thresholds.json (per slug overrides)."""
    exp, t = g["expected"], {**THRESHOLDS["golden"]["default"], **THRESHOLDS["golden"].get(g["slug"], {})}
    return {"lf_error_pct": ("<=", exp["total_lf_tolerance_pct"]),
            "wall_count_delta": ("<=", exp["wall_count_tolerance"]),
            "spans_opening": ("<=", exp.get("spans_opening_max", 10 ** 6)),
            "precision": (">=", t["precision"]), "recall": (">=", t["recall"]),
            "mean_iou": (">=", t["mean_iou"]), "source_ok": (">=", 1.0)}


def suite_golden():
    rows = []
    files = sorted(f for d in GOLDEN_DIRS for f in glob.glob(os.path.join(d, "*.json")))
    for f in files:
        g = json.load(open(f))
        if g["input"]["kind"] == "pdf" and not os.path.exists(g["input"]["path"]):
            continue  # real sheet not on this machine
        try:
            metrics = run_golden_case(g)
        except Exception as e:  # noqa: BLE001 - one broken case must not hide the others
            rows.append((g["slug"], "error", repr(e)[:60], "-", False))
            continue
        for k, (op, lim) in golden_limits(g).items():
            v = metrics[k]
            rows.append((g["slug"], k, round(v, 3), f"{op} {lim}", v <= lim if op == "<=" else v >= lim))
    return rows


# ---- unit layer ------------------------------------------------------------------------------
def suite_unit():
    """pytest over tests/, with line coverage of app/services (needs requirements-dev.txt)."""
    min_cov = THRESHOLDS["unit"]["services_coverage_pct"]
    p = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:warnings", "tests", "--cov=app/services",
                        "--cov-report=term", "--cov-report=json:/tmp/evals-cov.json"],
                       cwd=os.path.dirname(HERE), capture_output=True, text=True)
    lines = p.stdout.splitlines()
    tail = [ln for ln in lines if " passed" in ln or " failed" in ln or " error" in ln]
    summary = tail[-1].strip("= ") if tail else (p.stdout + p.stderr)[-200:]
    tests_ok = bool(tail) and " failed" not in summary and " error" not in summary
    if not tests_ok:
        print((p.stdout + p.stderr)[-3000:], file=sys.stderr)
    try:
        cov = json.load(open("/tmp/evals-cov.json"))["totals"]["percent_covered"]
    except (OSError, KeyError, ValueError):
        cov = 0.0
    return [("pytest tests/", "result", summary[:60], "all pass", tests_ok),
            ("app/services", "coverage_pct", round(cov, 1), f">= {min_cov}", cov >= min_cov)]


SUITES = {"unit": suite_unit, "golden": suite_golden}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--suite", choices=["all", *SUITES], default="all")
    ap.add_argument("--json", action="store_true", help="print the report as JSON instead of a table")
    a = ap.parse_args(argv)
    names = list(SUITES) if a.suite == "all" else [a.suite]
    rows = [(n, *r) for n in names for r in SUITES[n]()]
    report = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "git_sha": os.environ.get("GIT_SHA", "unknown"),
        "suites": names,
        "passed": all(r[-1] for r in rows) and bool(rows),
        "rows": [dict(zip(("suite", "case", "metric", "value", "threshold", "pass"), r)) for r in rows],
    }
    json.dump(report, open(os.path.join(HERE, "report.json"), "w"), indent=1)
    if a.json:
        print(json.dumps(report, indent=1))
    else:
        print(f"{'case':24s} {'metric':18s} {'value':>14s} {'threshold':>12s}  pass")
        for _, case, metric, value, thr, ok in rows:
            print(f"{case[:24]:24s} {metric:18s} {str(value)[:14]:>14s} {thr:>12s}  {'yes' if ok else 'NO'}")
        print("PASSED" if report["passed"] else "FAILED")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
