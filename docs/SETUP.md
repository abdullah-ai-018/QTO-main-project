# Setup

## What you need

- Docker with Docker Compose (nothing else is installed on the computer).
- API keys for the providers you want to use. Without them the upload, rendering and the plan viewer still work;
  the analysis and the chatbot need their keys.

## First start

1. Copy `.env.example` to `.env`.
2. Add the keys you have to `.env`:

   | Key | Used for |
   |---|---|
   | `TYPESAFE_API_KEY` | Jev: reads pages and finds tags (needed for analysis) |
   | `GEMINI_API_KEY` | Wall boundaries, and the chatbot when `ASSISTANT_PROVIDER=gemini` |
   | `ANTHROPIC_API_KEY` | Verification of detections |
   | `DEEPSEEK_API_KEY` | The chatbot when `ASSISTANT_PROVIDER=deepseek` (default) |

   Keep `AI_MOCK=false`. `.env` is git-ignored and is never pushed.
3. Start everything:
   ```powershell
   docker compose up -d --build --wait
   ```
4. Open http://localhost:3000 to start a project and upload a plan set. The API is on http://localhost:8000 (interactive docs at `/docs`).

The database tables are created, and new columns added, when the backend starts (`core/migrate.py`).

## Services

| Service | Port | What it is |
|---|---|---|
| `frontend` | 3000 | Next.js app |
| `backend` | 8000 | FastAPI |
| `worker` | none | Celery: runs wall analysis |
| `renderer` | none | Celery: renders PDFs into sheets |
| `indexer` | none | Celery: saves page text for the assistant and search (queue `indexing`), so it never delays analysis |
| `db` | 5432 | PostgreSQL for the application data |
| `context-db` | internal | A separate PostgreSQL for the saved page text |
| `redis` | internal | Job queue |

Restart the API and workers after changing the mounted backend code with
`docker compose restart backend worker renderer indexer`. Rebuild the standalone frontend with `docker compose up -d --build frontend`.
For frontend hot reload, run `npm ci` and `npm run dev` from `frontend` while the Docker frontend is stopped.
Uploaded files live in the `storage` Docker volume (`/data/storage`).

## No login

The app has no login, register or password pages. Every request runs as one account, `demo@example.com`
(`APP_USER_EMAIL` in `.env`), which the backend creates the first time it is needed, so a fresh database works at once.
Addresses such as `/login` lead to the Projects page. Run it only on a machine or network you trust.

## Starting from nothing

Stop everything, clear the caches, start again:

```powershell
docker compose down
Remove-Item -Recurse -Force frontend/.next -ErrorAction SilentlyContinue
docker compose up -d --build
```

To also empty all projects and uploads, remove the data volumes (this deletes every project and user):

```powershell
docker compose down -v
```

In the browser press Ctrl+Shift+R so an old stylesheet or logo is not shown.

## Settings worth knowing

All of them are in `.env.example`. The main ones:

| Setting | Default | Meaning |
|---|---|---|
| `MAX_UPLOAD_MB` | 300 | Largest PDF |
| `MAX_PDF_PAGES` | 600 | Most pages in one PDF |
| `AI_PARALLEL` | 4 | Pages sent to the model at once during analysis |
| `AI_DAILY_BUDGET_USD` | 0 | Stops new AI jobs after this daily spend (0 = no limit) |
| `ASSISTANT_PROVIDER` | deepseek | `deepseek` or `gemini` for the chatbot |
| `ENV` | dev | `production` refuses default passwords and mock AI |
| `NEXT_PUBLIC_API_URL` | http://localhost:8000 | API address used by the browser, set at build time |
| `QTO_BIND_HOST` | 127.0.0.1 | Host interface for published frontend and API ports |

## Running the checks

```powershell
docker compose exec backend pip install -r requirements-dev.txt
docker compose exec backend python -m pytest -q
docker compose exec backend sh tests/run_all.sh
Set-Location frontend
npm ci
npm run typecheck
```

Container commands lose `pip install` after a container is recreated, so install again before running tests.

## When something is wrong

| Problem | What to do |
|---|---|
| A changed `.env` value has no effect | `docker compose up -d --force-recreate backend worker indexer` (`restart` does not re-read `.env`) |
| Analysis does not start after a code change | Restart the worker |
| A page or a stylesheet looks old | Hard refresh (Ctrl+Shift+R) or an incognito window |
| "This PDF is password protected" / "could not be read" | The upload was refused on purpose; remove the password or re-export the PDF |
| The plan canvas stays empty | Reload; the sheet may belong to a replaced upload (see [PIPELINE.md](PIPELINE.md)) |
