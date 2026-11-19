# Tests

Integration tests. They run inside the backend container against the live API, seed their own demo
project, and mock every AI call (no keys needed).

```bash
docker compose exec backend sh tests/run_all.sh          # integration suites
docker compose exec backend sh -c "pip install -q -r requirements-dev.txt && python -m pytest"   # unit tests
docker compose exec backend python -m evals.run --suite all   # unit tests + coverage + golden sheets
```

## Evals (`evals/`)

`python -m evals.run --suite all|unit|golden [--json]` runs offline with no API keys, prints
`case | metric | value | threshold | pass`, writes `evals/report.json` (git-ignored) and exits 1 on any
failure. Install `requirements-dev.txt` first (pytest, pytest-cov).

- **unit**: everything in `tests/`, plus line coverage of `app/services` (at least 60%).
- **golden**: whole sheets through the detector, scored against known walls: total LF error, wall
  count, and a wall-by-wall match (same line within 1 ft and 5 degrees, overlap IoU at least 0.5) giving
  precision, recall and mean IoU. Synthetic cases live in `evals/golden/` and are built in code
  (`evals/fixtures.py`: the seed's demo plan as vector and as a 2 degree tilted scan). Real client sheets
  live in `data/benchmark/golden/` (git-ignored) and are skipped on machines that don't have them.
- Limits: tolerances in each golden file, minimums in `evals/thresholds.json`.
- **markups** (two-part eval against an estimator, needs client data):
  `python scripts/eval_walls_vs_markups.py <plan-set-slug> [A-101.00 ...]` reads the legend on each
  marked-up sheet (one colour per wall type, `evals/markup_truth.py`), aligns the markup onto the plan
  sheet and scores the app's vector detection with printed tags. **Geometry**: precision and recall by
  length, false and missed LF. **Types**: on walls we found, coverage (typed) and accuracy (typed right),
  per type. A check column puts the estimator's own legend total next to the truth we measured. Output:
  `data/benchmark/eval/<slug>.md`, `.json` and an overlay per sheet (green typed right, orange found but
  untyped or mistyped, red not in the takeoff).

The AI layers (recorded model answers, live model runs) are not built yet.

Unit tests (`tests/test_*.py`, pytest) build their inputs in code: no PDFs, no network.

| File | Covers |
|---|---|
| `test_detect_stats.py` | Every detection path's stats match `WallDetectStats`; typos raise in dev, are dropped in production |
| `test_wall_detect.py` | Clipping to the selection box, dashed lines, stair/hatch ladders vs partitions in a row, tag matching, opening flags, cleanup idempotence, removed walls kept for review, 5/8/12" walls in real units |
| `test_raster_walls.py` | Scanned-sheet bands: 5" wall found, 1" line ignored, door gap splits a wall, 2 degree skew measured |
| `test_rooms.py` | 13 rooms on the demo plan with the right square feet, doorways closed off |
| `test_doors.py` | 12 single 3'-0" doors from swing arcs, selection box |
| `test_materials.py` | Board SF, sheets with waste, studs per run, track, opening deductions |
| `test_geometry.py` | Feet, square feet, counts; cutouts, bowties, bad points |
| `test_pdf_text.py` | Garbled-font repair, scales, sheet number and title, scanned-page check |
| `test_wall_ai.py` | AI check offline: votes to verdict, wall types, tiling, loose model JSON |
| `test_markup_truth.py` | Markup truth for the two-part eval on synthetic images: legend rows (pastel swatches, notes beside the label, MR variants), per-type masks without area fills, geometry and type scores |
| `test_tag_symbols.py` | Wall tag symbol filter on synthetic PDFs: grid bubbles (curved and polyline circles), detail callouts, symbol learned from lettered tags |
| `test_wall_trace.py` | Drywall types from the legend (85% / 15% bands, hand decisions kept) and tag traces: Gemini/Claude outcomes, conflicts, vector lengths |
| `test_evals_match.py` | The golden-sheet wall matcher |
| `test_pricing.py` | AI call cost from published prices: known models, Haiku long prompts, DeepSeek peak hours, unknown model gives None |
| `test_config.py` | Startup refuses weak secrets and unsafe production settings; AI switches match the client's key |
| `test_markup_pdf.py` | Marked-up PDF: items drawn where measured (also on rotated pages), legend totals |
| `test_search.py` | Text search on sheets: positions in sheet pixels, repaired text, rotated pages, cache |
| `test_compare.py` | Revision compare: alignment after a shift and resize, added and removed work, affected takeoff |

| File | Covers |
|---|---|
| `integration/core_takeoff.py` | Auth, projects, upload, sheets, drawing, materials, Excel |
| `integration/ai_reading.py` | Title blocks, wall type legends, door schedules (mocked model) |
| `integration/wall_detection.py` | Vector wall detection, tags, rotated pages, apply |
| `integration/hybrid_pipeline.py` | Scanned-sheet walls, AI wall check rules, proof |
| `integration/rooms_doors_undo.py` | Rooms, doors, cutouts, soft delete and restore |
| `integration/ocr_geometry.py` | OCR on scans, deskew, Shapely areas, room squaring |
| `integration/training_data.py` | Review labels and the training export |
| `integration/batch_detect.py` | Walls, rooms and doors on many sheets through the Celery worker; repeats skipped; bad input refused |
| `integration/stuck_jobs.py` | Jobs a dead worker left running or queued are failed and can run again; failed AI jobs never re-run |
| `integration/ai_costs.py` | Daily AI budget (402), no repeat of a job in progress (409), cost report; makes no AI calls |
| `integration/session_cookie.py` | Browser login in an HttpOnly cookie: set, used, refused from other sites, cleared on logout |
| `integration/revisions.py` | Upload a revised plan, compare it with the old sheet, flag affected takeoff |

`scripts/live_wall_check.py` is not a test: it calls the real AI providers with your keys and costs money.
