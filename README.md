# Protake: AI-assisted drywall takeoff

QTO turns architectural PDF plan sets into a reviewable drywall takeoff. It reads the wall and partition information printed in the drawings, finds every wall tag on the floor plans, and lets an estimator review each result on the original drawing, with the evidence next to it. A built-in **QTO Assistant** answers questions about the project using only what is saved from its PDFs.

## Contents

- [What it does](#what-it-does)
- [How it works](#how-it-works)
- [QTO Assistant](#qto-assistant)
- [Tech stack](#tech-stack)
- [Project status](#project-status)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Testing](#testing)
- [Repository layout](#repository-layout)
- [Documentation](#documentation)
- [Security and privacy](#security-and-privacy)

## What it does

- **Reads any PDF plan set.** Each page is rendered and indexed. Its text is saved to a separate searchable [document context](docs/DOCUMENT_CONTEXT.md) database.
- **Builds a wall catalog.** The AI reads the wall information pages (legends, partition types, wall schedules) and records every wall tag with its printed specification and the page it came from. Nothing is dropped by a probability threshold. Rows with no printed specification are flagged for review.
- **Marks tags on floor plans.** Each catalog tag is located on every floor plan, first from the PDF text layer, then from OCR, then from the image, and drawn as a green box with a tag marker.
- **Keeps the estimator in control.** Every mark carries its evidence. The estimator can keep, remove, change the type of, or request reverification of any wall, and every decision is saved with its history.
- **Protects existing work.** Manual takeoff quantities, openings, materials, revisions and exports are stored separately and are unaffected by AI results.
- **Answers project questions** through the QTO Assistant, with cited sources.

## How it works

1. **Upload.** A PDF is stored and every page is rendered as a sheet. Page text is saved to the context database.
2. **Classify pages.** Pages are first classified from their printed text (for example `SECOND FLOOR CONSTRUCTION PLAN` is a floor plan, and wall type headings mark a wall information page). The Jev model classifies only the pages the text cannot settle.
3. **Build the catalog.** Wall tag rows on information pages become catalog entries with verbatim evidence. Sheet numbers, insulation labels, window schedule rows, door and window tags, and dimension notes are filtered out.
4. **Locate tags.** Each catalog tag is found on each floor plan and saved as a stable wall instance.
5. **Verify scale.** A positive, verified scale is required on each page. Clear vector scales are verified automatically; scans can be calibrated manually.
6. **Review.** The viewer shows the Jev layer and the wall annotation layer independently. Wall boundaries come from the PDF's vector geometry at no AI cost; a cheap Gemini Flash-Lite crop call only resolves ambiguous tags, and scanned pages or untraceable tags fall back to Gemini drawing. Claude compares the result against the plan and its source information, flagging anything doubtful.

The full design is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), and the data flow is drawn in [docs/FLOWCHART.html](docs/FLOWCHART.html).

## QTO Assistant

A round logo in the bottom-right corner of every project opens a chat panel. It stays closed until clicked.

- **Grounded answers only.** The assistant reads the project's saved PDF context, the wall catalog and the wall marks. It prefers the sheet the estimator has open and can use the whole project.
- **Verified citations.** Every answer cites the sheet and page, and the citations link back to the sheet. The server rejects any answer whose quotes are not in the evidence or whose numbers and tags are not printed there.
- **Clear boundaries.** Questions outside the project get "I'm sorry, I don't have an answer to that." Questions about other trades get "I'm currently a drywall assistant."
- **Helpful by default.** It greets the user, suggests questions, tolerates spelling mistakes, and can summarize the whole PDF. It can explain a wall tag's material and type, why a tag was marked on a sheet, which floors use it, and how many were marked in total.
- **Honest about problems.** A typing indicator shows while it works ("Still working on it..." after 8 seconds). If something fails it says exactly what went wrong (offline, weak connection or unreachable server, timeout, expired session, too many requests, server error) and offers a **Try again** button. An offline banner appears the moment the connection drops.

Answers are produced by the DeepSeek API from text only; no drawing images are sent.

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy, Celery |
| Data | PostgreSQL (application data), a second PostgreSQL for document context, Redis |
| Documents | PyMuPDF, OCR for scanned pages |
| Frontend | Next.js, React, TypeScript, react-konva |
| AI | Jev (TypeSafe) for page reading and tag detection, Gemini for wall boundaries, Claude for verification, DeepSeek for the assistant |
| Runtime | Docker Compose |

## Project status

| Area | State |
|---|---|
| PDF upload, rendering, document context | Working |
| Page classification and wall catalog | Working, tested on real plan sets |
| Tag marks on floor plans (text, OCR, image) | Working, text and OCR tiers verified on real plans |
| QTO Assistant | Working, verified end to end against the live DeepSeek API |
| Review workflow and audit history | Working |
| Wall boundaries (vector geometry, Gemini fallback) and Claude verification | Geometry tracing is free of AI cost; the Gemini choice and fallback calls and Claude verification are covered by tests with stubbed providers and not yet validated against the live providers |
| Wall tracing, materials per side, double trace, fill floor, exports | Working |
| Wall length, area and materials for the assistant | Working (answers from the traced walls) |

Known limits: partition detail grids whose material is only drawn inside the detail (rather than printed as text) cannot yet be read into the catalog, so the assistant says it cannot find that material. Scanned pages need a manual scale calibration. AI accuracy and cost depend on the enabled models and the drawings.

## Getting started

Requirements: Docker with Docker Compose, and API keys for the providers you want to use.

1. Copy `.env.example` to `.env`. Set `JWT_SECRET` to a random string of at least 32 characters:
   ```sh
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
2. Add your keys to `.env`: `TYPESAFE_API_KEY` (Jev, with image access enabled), `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` and `DEEPSEEK_API_KEY` (QTO Assistant). Keep `AI_MOCK=false` for the live workflow.
3. Start everything:
   ```sh
   docker compose up --build
   ```
4. Open [http://localhost:3000](http://localhost:3000) and create an account. The API is on port 8000.
5. Create a project and upload a PDF. It is checked, rendered and analysed once for everyone (about 8 minutes for 34 pages); a popup shows the steps.
6. Open a floor plan, verify the scale, save the floor's wall height, then trace walls with the Wall tool. Download an annotated PDF or an Excel sheet, and ask the chatbot questions. See the [user guide](docs/USER_GUIDE.md).

## Configuration

All settings live in `.env`; every one is documented in [.env.example](.env.example). The most important:

| Setting | Purpose |
|---|---|
| `JWT_SECRET` | Required, 32+ random characters |
| `TYPESAFE_API_KEY`, `JEV_MODEL` | Jev page reading and tag detection |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Wall boundary proposals |
| `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | Verification |
| `MAX_UPLOAD_MB`, `MAX_PDF_PAGES`, `AI_PARALLEL` | Largest PDF in MB (300) and in pages (600); how many pages are sent to the model at once during analysis (4) |
| `DEEPSEEK_API_KEY`, `ASSISTANT_PROVIDER`, `ASSISTANT_GEMINI_MODEL` | QTO Assistant: `ASSISTANT_PROVIDER=deepseek` (default) or `gemini` (uses `GEMINI_API_KEY`, and `ASSISTANT_GEMINI_MODEL` if you want a smaller model) |
| `AI_DAILY_BUDGET_USD` | Stops starting new AI jobs once the day's recorded spend reaches this amount (0 = no limit) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_STARTTLS`, `APP_URL` | "Forgot password?" email. Without `SMTP_HOST` nothing is sent (in dev the reset link is written to the backend log); `APP_URL` is where the emailed link points |
| `ENV` | `dev`, `staging` or `production`; production refuses default passwords and mock AI |

## Testing

```sh
docker compose exec backend pip install -r requirements-dev.txt
docker compose exec backend python -m pytest
docker compose exec frontend npm run typecheck
```

The backend suite runs offline with stubbed providers. The [backend test guide](backend/tests/README.md) also covers the benchmark and integration scripts.

## Repository layout

```
backend/
  app/
    core/         settings, database, auth, migrations
    routers/      HTTP endpoints
    services/     documents, detection, ai, context, takeoff
    worker.py     Celery tasks
  tests/          unit tests, plus integration/ scripts
  scripts/        tools that spend money or need client data
frontend/
  app/            Next.js routes
  components/     assistant, layout, project, viewer
  lib/            API client, shared types, helpers
docs/             setup, user guide, architecture, pipeline, API, development
data/             client plan sets and benchmark output (git-ignored)
```

## Documentation

Start at [docs/README.md](docs/README.md). The pages:

- [Setup](docs/SETUP.md): run it, reset it, logins, troubleshooting
- [User guide](docs/USER_GUIDE.md): every screen and tool
- [Architecture](docs/ARCHITECTURE.md) and [pipeline](docs/PIPELINE.md): how it works, with timings
- [API](docs/API.md) and [development](docs/DEVELOPMENT.md): routes, code layout, tests, branches
- [Document context](docs/DOCUMENT_CONTEXT.md), [data flow diagram](docs/FLOWCHART.html), [production checklist](docs/PRODUCTION_CHECKLIST.md)
- [Backend test guide](backend/tests/README.md)

## Security and privacy

- Keys and secrets live only in `.env`, which is git-ignored. Never commit it.
- Login uses an HttpOnly session cookie; page scripts never see the token.
- Client drawings, OCR caches and model weights stay out of the repository (`data/` and the storage volume).
- Text from your PDFs is sent to the DeepSeek API to produce assistant answers, and page images are sent to Jev, Gemini and Claude when those stages run. Use only with documents you are allowed to share with those providers.
