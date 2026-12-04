# Protake documentation

Protake (repository name `QTO-main-project`) turns architectural PDF plan sets into a drywall takeoff: it reads
the wall types printed in the drawings, marks every wall tag on the floor plans, and lets the estimator trace
walls and get the materials counted. This folder is the up-to-date description of the whole system.

| Read this | When you want to |
|---|---|
| [SETUP.md](SETUP.md) | Run the project on a computer, reset it, create a login, fix a problem |
| [USER_GUIDE.md](USER_GUIDE.md) | Learn the screens: projects, upload, the plan viewer, tracing, double-sided walls, exports, the chatbot |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Understand the parts of the system and how they fit together |
| [PIPELINE.md](PIPELINE.md) | Follow what happens to a PDF from upload to marked tags, with timings and failure handling |
| [API.md](API.md) | Find an HTTP endpoint |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Change the code: layout, tests, UI rules, branches and merging |
| [DOCUMENT_CONTEXT.md](DOCUMENT_CONTEXT.md) | See how page text and entities are saved for the chatbot |
| [PRODUCTION_CHECKLIST.md](PRODUCTION_CHECKLIST.md) | Prepare for real users |
| [SYSTEM_REVIEW.md](SYSTEM_REVIEW.md) | See how the analysis and the chatbot work, the open risks, and what to build next |
| [TEST_REPORT.md](TEST_REPORT.md) | See the latest full test: wall sides, tag marks, takeoff math, chatbot, on a real PDF |
| [FLOWCHART.html](FLOWCHART.html) | Open the one-page picture of the workflow |

## Regression check

`backend/tests/regression/run_regression.py` runs the offline text rules (page text, sheet number and title, page kind,
wall tags from the legend) on the known plan sets and compares them with `expected.json`. It calls no AI model, writes
nothing to the database and takes a few minutes. Put the plan PDFs named in `expected.json` in one folder, then, from
the repository root:

```
PLAN_DIR="C:/Users/you/Downloads" python backend/tests/regression/run_regression.py
```

It prints a PASS/FAIL row for every check with the exact difference, and exits 0 only when every check that ran
passes. PDFs missing from `PLAN_DIR` are listed as not run. The same check runs in pytest only when `PLAN_DIR` is set:
`PLAN_DIR=... python -m pytest tests/regression -q` from `backend/`.

## The system in one minute

1. The estimator uploads a PDF. It is checked, every page is rendered, and the page text is saved.
2. Pages are classified, the wall legends are read into a catalog of wall types, and every wall tag is marked on
   every floor plan. This runs once for the PDF, not once per user.
3. In the plan viewer the estimator verifies the scale, saves the floor's wall height, then traces walls. Length,
   area, board, studs, track, screws, tape and mud are counted from the legend of the wall type that was picked.
4. Walls with a different board on each side are flagged and can be double traced. Rooms can be filled.
5. The takeoff is downloaded as an annotated PDF or an Excel sheet. The chatbot answers questions from the PDF
   text, the catalog, the marks and the traced walls, and always cites where it read the answer.

## Branches

| Branch | Purpose |
|---|---|
| `abdullah` | Working branch. Everything described here is on it. |
| `dev` | Kept the same as `abdullah` for anyone who clones for development. |
| `main` | Stable branch. Brought up to date by merging `abdullah` into it (see [DEVELOPMENT.md](DEVELOPMENT.md#branches-and-merging)). |
