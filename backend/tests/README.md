# Tests

`test_ai_budget.py` covers capped concurrent requests, cross-project spend and unknown prices.
`test_readiness.py` checks dependency failure reporting without leaking credentials.
`frontend/tests/assistant.test.cjs` runs with `npm test`, using the existing TypeScript dependency and Node test runner.
The local CI definition is `.github/workflows/verify.yml`; it runs the offline backend suite, golden fixtures,
frontend transport tests, production build and typecheck without provider keys.

The pytest suite includes a rendered PDF upload and AI wall workflow with mocked providers. The
container integration scripts exercise the running API and seed their own demo projects. Use a test
stack with the Jev key unset when running those scripts offline, since uploads queue analysis when
the server has a Jev key.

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

The golden suite measures the independent geometry utilities. Use estimator-reviewed drawings to
evaluate the live Jev, Gemini and Claude results.

| File | Covers |
|---|---|
| `test_detect_stats.py` | Every detection path's stats match `WallDetectStats`; typos raise in dev, are dropped in production |
| `test_wall_detect.py` | Clipping to the selection box, dashed lines, stair/hatch ladders vs partitions in a row, tag matching, opening flags, cleanup idempotence, removed walls kept for review, 5/8/12" walls in real units |
| `test_raster_walls.py` | Scanned-sheet bands: 5" wall found, 1" line ignored, door gap splits a wall, 2 degree skew measured |
| `test_rooms.py` | 13 rooms on the demo plan with the right square feet, doorways closed off |
| `test_materials.py` | Board SF, sheets with waste, studs per run, track, opening deductions |
| `test_geometry.py` | Feet, square feet, counts; cutouts, bowties, bad points |
| `test_pdf_text.py` | Garbled-font repair, scales, sheet number and title, scanned-page check |
| `test_wall_ai.py` | Gemini structured transport and response limits |
| `test_wall_choice.py` | Gemini picks which candidate wall a tag names: 1-based answer to index, 0 is none, malformed answers raise, small PNG sent |
| `test_tag_walls.py` | Vector tracer: a tag resolves to the wall its leader touches, nearest-wall fallback is flagged for review, far tags give no result |
| `test_floor_walls.py` | Wall style groups, close-up montages, region filter, outline and boundary; Gemini judge with a stub: accepted groups only, budget cap, invalid box |
| `test_kreo_client.py` | Kreo API client against a fake server: key header, call counts, polling and timeout, failure and HTTP errors, refused arguments |
| `test_wall_pipeline_providers.py` | Jev choices and boxes, stable coordinate conversion, Gemini boundaries and Claude review-only validation |
| `test_wall_materials.py` | Each face's material from the legend (interior/exterior abbreviations, one-sided, each side named), the "needs estimator input" flag for a face the PDF does not print, a furred masonry wall with no board printed |
| `test_wall_runs.py` | Tracing a wall as a legend wall type: remembered colour, length and area from the floor height, materials per wall type, no board for concrete, the errors for a missing scale, height or unknown tag, per-side materials, double trace, one-sided / same board on both faces / different boards read from the legend (board counted per face, the double-sided signal only for different boards, one trace and a double trace giving the same board and studs for every wall type, a one-faced type boarded on one face only, double trace undone and redone with the same second face), and the traced-walls evidence the assistant receives |
| `test_wall_heights.py` | Walls with more than one height: parts in materials/wall_runs (area, board sheets, studs, scale change keeps shares, run formulas), PUT/DELETE /items/{id}/wall-heights validation and double trace, height_hint on legend phrases; the assistant's area-weighted height and parts of a traced wall |
| `test_section_heights.py` | Wall type heights from the sections: level marks to computed variants, printed ceiling/deck/partial heights near the tag, merging of the same height, Gemini crop measured with checked arithmetic and nonsense rejected, no model call when a printed number exists, 3-page cap, saved answer per sheet and tag, AiRun booking, budget stop, endpoint auth |
| `test_section_measure.py` | The section measurement is one editor-triggered call per wall type from the endpoint (booked); the wall analysis has no height step and no model call; a measured height is written to no wall until chosen; the chatbot's measured line and the saved answers per floor and project |
| `test_assistant_heights.py` | The chatbot's heights from the saved context: every printed height of the floor asked about, wall-type legend and section heights with their source, the measure action for editors only when no height exists, traced splits in the answer |
| `test_ocr_engines.py` | PaddleOCR then OCRia-nano-1 (both stubbed): error, timeout, out of memory or no words hand the page over; both failing saves a plain reason; the engine on the page and cache; the note that survives a crashed worker process; task time limits cover both engines |
| `test_ocr_fallback.py` | Which pages need OCR, per-PDF cap and warning, cache and shared budget, downscaled image with boxes mapped back, title block corner fill, OCR failure or timeout gives a warning, the workflow pass |
| `test_tag_families.py` | Tag families (1, A, A1, 2A, WT-3, 1A2, WT 3 ...) by legend layouts by noise rows, for the legend reader and the tag marker; rows left of a centred schedule title and sample symbols of a symbol legend are not types |
| `test_detail_legend.py` | Wall types drawn as titled details (own-column construction, no scale or stamp lines, sides and layers from the notes), non-rated partitions, UL Type SCX, a size is not a tag, callout bubbles on a page with no types heading are not types |
| `test_render_batches.py` | Parallel page rendering of a big PDF and its fallback when a render process fails |
| `test_revisions.py` | The same PDF uploaded again (even after a delete) brings back its earlier copy with its work and is not read again; a revised PDF takes over heights, scale and traced walls (double traces paired) by sheet number, but not walls on a sheet of another size |
| `test_semantic_search.py` | Meaning search: pages cut into chunks, embedded once, found by meaning with no word in common, nothing returned for an unrelated question |
| `test_replace_upload.py` | A PDF uploaded again hides the earlier copy (kept in the database); "Replace PDF" hides the old PDF only once the new one is ready, and a failed replacement hides nothing; legend side-by-side board reading |
| `test_markup_truth.py` | Markup truth for the two-part eval on synthetic images: legend rows (pastel swatches, notes beside the label, MR variants), per-type masks without area fills, geometry and type scores |
| `test_tag_symbols.py` | Wall tag symbol filter on synthetic PDFs: grid bubbles (curved and polyline circles), detail callouts, symbol learned from lettered tags |
| `test_wall_legend_cells.py` | Wall legends drawn as tag cells (1, 2a, 10) with their rows, categories from printed materials, note numbers rejected, and automatic tag marking of every floor plan |
| `test_wall_workflow.py` | PDF upload and rendering, resume from failures, per-page scale gate, persistent overlays, type colors and estimator audit history; one page that breaks (any error) does not stop the others; a rescan of a sheet with no sheet run is refused only for its scale |
| `test_rescan.py` | A rescan retires marks whose tag left the wall-type list or that the page text no longer shows, takes a changed legend definition and brings back a retired mark read again; reviewed marks, model-boxed marks, incomplete searches, first markings and scores near the floor are left alone; nothing is retired until the whole run succeeds; only added or changed marks go to Claude |
| `test_tag_locator.py` | Tag callouts from the PDF text layer, OCR and Jev image tiers, notes column exclusion; a lettered catalog tag is never dropped by Jev (only flagged); a bare number (floor 0.25) or single letter (floor 0.55, never a grid bubble) is marked only where printed alone; the right-hand notes and title column never marked; numbers named in the sheet's keynote list are not marked (a note about a wall keeps it for review) |
| `test_local_page_kind.py` | Page classification from text: a clean drawing title with its scale beside it makes a floor plan; plans named in notes, roof and other-trade plans, notes sheets and pages with no printed scale are left to the model; wall type headings; egress and life safety plans and sheets titled details or sections are not floor plans |
| `test_page_analysis.py` | Gemini reads what a page is from its saved text: the digest it gets, its answer checked against the text (a floor plan needs a wall plan drawing and a printed scale), Gemini first and Jev as the fallback in the workflow |
| `test_deepseek_client.py` | DeepSeek request shape, usage mapping and error messages |
| `test_assistant_retrieval.py` | Evidence ordering with the open sheet first, tag definitions and mark counts, outline and suggestions |
| `test_assistant_guard.py` and `test_qto_assistant.py` | Fixed refusals, quote and number verification (whole values only, so "2 ft" is never backed by "12 ft", and the same kind of unit), typo repair, history, router fallback, each answer's AI cost booked as an ai_runs row, the daily budget |
| `test_ai_lifecycle.py` | Job deduplication, stale jobs, dispatch failures and retired routes |
| `test_evals_match.py` | The golden-sheet wall matcher |
| `test_pricing.py` | AI call cost from published prices: known models, Haiku long prompts, DeepSeek peak hours, unknown model gives None |
| `test_config.py` | Startup refuses weak secrets and unsafe production settings; AI switches match the client's key |
| `test_markup_pdf.py` | Marked-up PDF: items drawn where measured (also on rotated pages), legend totals |
| `test_search.py` | Text search on sheets: positions in sheet pixels, repaired text, rotated pages, cache |
| `test_compare.py` | Revision compare: alignment after a shift and resize, added and removed work, affected takeoff |
| `test_hardening.py` | Deployment guards: AI spend cap, rate limits, stuck-work reaper, migrate lock, disk check |
| `test_trade_boundaries.py` | One trade never imports another, shared code never imports a trade, the old drywall paths still point at the moved modules |
| `test_project_trades.py` | A job is bid on the trades its estimator ticked: stored in order, changeable later, never empty, and dropping one never deletes work |
| `test_trades_data.py` | Each trade sees only its own conditions, items, questions and downloads; `?trade=all` merges them |
| `trades/flooring/test_flooring_box.py` | The flooring box is mounted and says honestly what works; the conditions it offers |
| `trades/flooring/test_flooring_rules.py` | The estimator's standing rules, and that a filled gap is always flagged |
| `trades/flooring/test_flooring_export.py` | Flooring totals in their own units, its Excel and CSV, and the assumptions sheet |
| `trades/roofing/test_roofing_box.py` | The roofing box is mounted and reports that it is not built yet |
| `regression/test_regression_offline.py` | Skipped unless `PLAN_DIR` is set; runs `regression/run_regression.py` (offline text rules on the known plan sets, no AI, no database) and fails on any difference from `regression/expected.json` |

| File | Covers |
|---|---|
| `integration/core_takeoff.py` | Auth, projects, upload, sheets, drawing, materials, Excel |
| `integration/wall_detection.py` | Vector geometry fixtures and rotated pages |
| `integration/hybrid_pipeline.py` | Scanned-sheet geometry and historic run readback |
| `integration/rooms_doors_undo.py` | Room measurement, historical opening handling, cutouts, soft delete and restore |
| `integration/ocr_geometry.py` | OCR on scans, deskew, Shapely areas, room squaring |
| `integration/training_data.py` | Review labels and the training export |
| `integration/stuck_jobs.py` | Jobs a dead worker left running or queued are failed and can run again; failed AI jobs never re-run |
| `integration/ai_costs.py` | Daily AI budget (402), no repeat of a job in progress (409), cost report; makes no AI calls |
| `integration/revisions.py` | Upload a revised plan, compare it with the old sheet, flag affected takeoff |
