# Flooring trade

Status: **planned**. This folder is yours; nothing outside it needs to change for flooring features.

Create here, as you need them:

| File | What it holds |
|---|---|
| `router.py` | HTTP routes, all under `/trades/flooring/` (exists, has `/status`) |
| `rules.py` | quantity and material maths (floor areas, waste, materials) |
| `prompts.py` / `ai.py` | AI prompts and workflow for flooring plans |
| `questions.py` | open-question rules (what the estimator must still answer) |
| `export.py` | `summary_rows()` and `export()` for the downloads (see drywall/export.py) |
| `models.py` | your own tables, named `flooring_*` |
| `migrations.py` | idempotent SQL for those tables; list it in `TradeModule.migrations` |

Data rule: rows you write in shared tables (`classifications`, `ai_runs`, `open_questions`, `project_facts`) must have
`trade="flooring"`, and every query of yours filters by it. Namespace `dedupe_key` and fact `key` with `flooring.`.
Tests go in `backend/tests/trades/flooring/` and are named `test_flooring_*.py`.
