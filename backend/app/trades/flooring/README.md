# Flooring trade

Status: **manual takeoff works**. An estimator can measure a whole floor on the plan and download it. Nothing is found
for them automatically yet. `GET /trades/flooring/status` is the honest, machine-readable version of that sentence.

| File | What it holds | Built? |
|---|---|---|
| `rules.py` | the estimator's standing rules: what a room gets when the drawings do not say | yes |
| `router.py` | routes under `/trades/flooring/`: `/status`, `/condition-types` | yes |
| `export.py` | `summary_rows()` and `export()`; Excel and CSV, plus the assumptions sheet | yes (no PDF) |
| `questions.py` | open-question rules: turn each DEFAULT into a question for the estimator | not yet |
| `prompts.py` / `ai.py` | reading the finish schedule, matching rooms to finishes | not yet |
| `models.py` / `migrations.py` | flooring's own tables, named `flooring_*` | not needed yet |

## What an estimator does today
Open a plan at `/projects/<id>/flooring/sheets/<sheet>`, add a condition (floor finish, wall base, transition strip,
wall tile, exterior threshold), draw it with the shared viewer, and download the Excel. Conditions and pieces are the
shared `classifications` and `takeoff_items` rows with `trade="flooring"`, so drywall never sees them.

## The rules, in one place
`rules.py` is the only place the estimator's judgement lives, and every answer it gives says whether the drawings said
it (`PLAN`) or a rule filled the gap (`DEFAULT`). A `DEFAULT` must reach the estimator as a question; it must never be
priced quietly. Today they are listed on the Assumptions sheet of the download. `questions.py` will raise them in the
app.

## Next
1. `questions.py`, so an assumption appears while the estimator works, not only in the download.
2. Rooms found from the plan's geometry (reuse `services/detection/rooms.py`; it needs a `trade` parameter first).
3. The finish schedule read into room → floor / base / wall codes, matched to those rooms with a confidence score.
4. Waste, attic stock and a marked-up PDF.

See `docs/FLOORING_PLAN.md` for the phases and the risks, and `docs/TRADE_DEVELOPER_GUIDE.md` for the rules every trade
follows.

## Data rule
Rows in shared tables (`classifications`, `ai_runs`, `open_questions`, `project_facts`) carry `trade="flooring"`, and
every query filters by it (`app/core/trade_scope.py`). Namespace `dedupe_key` and fact `key` with `flooring.`. Tests go
in `backend/tests/trades/flooring/` and are named `test_flooring_*.py`.
