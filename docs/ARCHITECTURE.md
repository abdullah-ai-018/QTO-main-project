# Architecture

Drywall takeoff from plan PDFs: geometry finds walls, rooms and doors; AI checks what they are;
an estimator approves; formulas turn the approved takeoff into material quantities.

## Repository layout

```
drywall-takeoff/
├── backend/                     FastAPI API + Celery worker (one Docker image)
│   ├── app/
│   │   ├── main.py              API app, router wiring, startup migrations
│   │   ├── worker.py            Celery tasks: process uploaded PDFs, run AI jobs
│   │   ├── models.py            SQLAlchemy tables
│   │   ├── schemas.py           Pydantic request / response models
│   │   ├── seed.py              Demo account and demo plan set
│   │   ├── core/                Cross-cutting plumbing
│   │   │   ├── config.py        Settings from .env
│   │   │   ├── db.py            Engine and sessions
│   │   │   ├── auth.py          JWT, password hashing, roles
│   │   │   ├── deps.py          Org-scoped lookups (every query goes through these)
│   │   │   └── migrate.py       Additive column migrations at startup
│   │   ├── routers/             HTTP endpoints only: validate, call services, save
│   │   └── services/            All domain logic, no HTTP
│   │       ├── documents/       PDF pages to sheets (pdf_processing), OCR on scans (ocr)
│   │       ├── detection/       Walls from vectors (wall_detect) and scans (raster_walls), rooms, doors
│   │       ├── ai/              Model clients (llm, vision_providers), jobs (ai_tasks), wall check (wall_ai)
│   │       └── takeoff/         Geometry (lengths, areas, cutouts), material formulas, Excel export
│   ├── tests/                   Integration tests, run inside the container (see tests/README.md)
│   ├── scripts/                 One-off tools that cost money or need data (live AI check, benchmarks)
│   ├── requirements.txt         App dependencies
│   ├── requirements-ocr.txt     PaddleOCR stack, its own Docker layer
│   └── Dockerfile
├── frontend/                    Next.js 15 app
│   ├── app/                     Routes: login, register, projects, project, sheet viewer
│   ├── components/
│   │   ├── layout/              App shell, icons, auth form
│   │   ├── project/             Project page tabs: conditions, quantities, training data
│   │   ├── viewer/              Sheet canvas and its sidebars: reviews, proof
│   │   └── ai/                  AI title-block review and legend / schedule modal
│   └── lib/                     API client, geometry helpers, types, formatting
├── docs/                        This file, PRODUCTION_CHECKLIST.md (licenses, keys, build) and other notes
├── data/                        Client plan sets and benchmark output. Git-ignored, never committed
├── .claude/skills/              Project skills for Claude Code (where files go)
├── docker-compose.yml
├── .env.example                 Every setting, no secrets
└── README.md                    Setup, features, limits
```

## Rules of the road

| Rule | Why |
|---|---|
| Routers never hold domain logic | One place to test it; the worker reuses services without HTTP |
| Services never import routers | Keeps the dependency direction one way: routers → services → core |
| Imports are absolute (`from app.services.ai import wall_ai`) | Files can move without breaking relative paths |
| Every DB lookup by id goes through `core/deps.py` | Org isolation: one company never sees another's data |
| AI never measures | Geometry gives lengths and areas; models only classify |
| Nothing AI produces is applied without review | Proof is stored on every approved takeoff item |
| Secrets live only in `.env` | `.env` is git-ignored; `.env.example` lists names only |
| Client drawings live only in `data/` or the `storage` volume | Never in the repo, never in test fixtures |

## Data flow

```
Upload PDF ─▶ worker: documents/pdf_processing ─▶ sheets (image, number, title, scale)
                         └─ scanned page ─▶ documents/ocr (cached words)
Viewer "Walls" ─▶ detection/wall_detect (vector) | detection/raster_walls (scan) ─▶ review
              └─▶ AI check ─▶ ai/wall_ai (cheap models, Claude second look) ─▶ review
Review "Add"  ─▶ takeoff items with proof ─▶ takeoff/materials ─▶ quantities, Excel
```
