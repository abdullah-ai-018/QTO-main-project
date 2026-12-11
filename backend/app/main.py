import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import models  # noqa: F401 - register tables
from app.core.config import ai_mode, settings
from app.core.migrate import migrate

logging.basicConfig(level=logging.INFO)  # no-op when a server has already set up the root logger
log = logging.getLogger(__name__)
from app.routers import ai, assistant, auth, classifications, dashboard, document_context, facts, files, items, markups, ocr, projects, reports, rooms_doors, sheets, training, wall_takeoff, walls

app = FastAPI(title="Protake API", version="0.1.0")
MAX_BODY = (settings.max_upload_mb + 1) * 1024 * 1024  # largest PDF plus the multipart wrapping


# Registered before CORS so CORS stays outermost and the 413 still reaches the browser readably.
@app.middleware("http")
async def refuse_oversized_bodies(request: Request, call_next):
    """Turn away a too-large upload from its Content-Length, before any of the body is read or spooled
    to disk. shortcut: a chunked body without Content-Length is only stopped by the per-file check in
    files.py after it is received; in production the reverse proxy should cap body size too."""
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > MAX_BODY:
        return JSONResponse({"detail": f"File is larger than {settings.max_upload_mb} MB"}, status_code=413)
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

for r in (auth, projects, files, sheets, classifications, items, reports, ai, walls, rooms_doors, training, document_context, assistant, wall_takeoff, markups, ocr, dashboard, facts):
    app.include_router(r.router)


@app.on_event("startup")
def create_tables():
    # Creates tables and adds new columns (ad-hoc until Alembic; see core/migrate.py). Each step is logged and retried
    # on a lock wait or a lost connection; after the retries it raises MigrationError and the start fails with its message.
    log.info("AI mode: %s", ai_mode(settings))
    migrate()


@app.get("/health")
def health():
    return {"ok": True}
