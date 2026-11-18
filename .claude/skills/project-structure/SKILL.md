---
name: project-structure
description: Where files go in the drywall takeoff project and what to update alongside them. Use before creating, moving or renaming any file in drywall-takeoff (backend module, router, test, script, React component, doc, data file), and when reviewing a change for file placement.
---

# Project structure: where files go

Full map and reasons: `docs/ARCHITECTURE.md`. Read it once per session before adding files.

## Decide the home of a new file

| You are adding | Put it in | Name like |
|---|---|---|
| An HTTP endpoint | `backend/app/routers/<area>.py` (extend the matching router; new file only for a new area, then register it in `main.py`) | `rooms_doors.py`, nouns |
| Domain logic (anything that is not HTTP) | `backend/app/services/<group>/` | `snake_case.py`, named for what it does |
| ...reading PDFs, images, OCR | `services/documents/` | |
| ...finding geometry without AI | `services/detection/` | |
| ...calling a model or AI job logic | `services/ai/` (provider clients in `vision_providers.py` or `llm.py`) | |
| ...lengths, areas, materials, export | `services/takeoff/` | |
| Settings, DB, auth, org-scoped lookups | `backend/app/core/` | |
| A table or column | `backend/app/models.py`, plus an `ALTER TABLE ... IF NOT EXISTS` line in `core/migrate.py` | |
| Request / response shapes | `backend/app/schemas.py` | `XxxIn`, `XxxOut` |
| A background job | task in `backend/app/worker.py`, logic in a service | |
| An integration test | `backend/tests/integration/<feature>.py`, a row in `backend/tests/README.md` | feature name, no `test_` prefix |
| A tool that spends money or needs client data | `backend/scripts/` | verb first: `live_wall_check.py` |
| A page / route | `frontend/app/<route>/page.tsx` (pages export only the default component) | |
| A React component | `frontend/components/<group>/` | `PascalCase.tsx` |
| ...app frame, icons, auth | `components/layout/` | |
| ...project page tabs | `components/project/` | |
| ...sheet canvas and its sidebars | `components/viewer/` | |
| ...AI review screens | `components/ai/` | |
| Shared TS helpers, types | `frontend/lib/` (types in `types.ts`) | `camelCase.ts` |
| Design notes, decisions | `docs/` | `UPPER_SNAKE.md` for top-level docs |
| Client plan sets, benchmark output | `data/` (git-ignored) | `data/plansets/<pN-slug>/plans.pdf`, `markups.pdf` |

## Hard rules

- Imports in the backend are absolute: `from app.services.detection.rooms import detect_rooms`. No `from ..x import`.
- Routers call services; services never import routers; `core/` imports nothing from `routers/` or `services/`.
- Frontend imports use `@/components/<group>/<Name>` and `@/lib/<name>`.
- Never put secrets, client drawings, OCR caches or model weights in the repo. Secrets go in `.env`; drawings in `data/` or the `storage` volume.
- A Next.js `page.tsx` exports only its page; put helpers in `frontend/lib/`.

## When you add or move a file, also update

1. `docs/ARCHITECTURE.md` if you created a new folder or changed what a folder is for.
2. `.env.example` if you added a setting in `core/config.py` (name and a comment, never a value that is a secret).
3. `backend/tests/README.md` if you added a test file.
4. `README.md` if users see the change (a feature, a limit, a setup step).
5. `backend/requirements*.txt` or `frontend/package.json` with an exact pinned version for any new dependency.

## Check before you finish

```bash
docker compose exec backend sh tests/run_all.sh
docker compose exec frontend npx tsc --noEmit
git status --short   # nothing under data/, no .env, no *_ocr.json
```
