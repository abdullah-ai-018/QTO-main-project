import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import models  # noqa: F401 - register tables
from app.core.config import ai_mode, settings
from app.core.migrate import migrate

logging.basicConfig(level=logging.INFO)  # no-op when a server has already set up the root logger
log = logging.getLogger(__name__)
from app.routers import ai, assistant, auth, classifications, dashboard, document_context, facts, files, items, markups, ocr, projects, reports, rooms_doors, sheets
from app.routers import trades as trades_router
from app.trades import registry as trade_registry

@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info("AI mode: %s", ai_mode(settings))
    migrate()
    yield


PRODUCTION = settings.env == "production"
# The interactive API pages list every route; they stay on while developing and are off in production.
app = FastAPI(title="Protake API", version="0.1.0", lifespan=lifespan,
              docs_url=None if PRODUCTION else "/docs", redoc_url=None if PRODUCTION else "/redoc",
              openapi_url=None if PRODUCTION else "/openapi.json")
MAX_BODY = (settings.max_upload_mb + 1) * 1024 * 1024  # largest PDF plus the multipart wrapping
ALLOWED_ORIGINS = [origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()]


# Registered before CORS so CORS stays outermost and the 413 still reaches the browser readably.
@app.middleware("http")
async def guard_request(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin:
        # The seeded account has no session cookie. CORS alone does not stop cross-origin form submissions.
        if origin != str(request.base_url.replace(path="")) and origin not in ALLOWED_ORIGINS:
            return JSONResponse({"detail": "This origin cannot modify the application."}, status_code=403)

    # Reject a declared oversized request before it is spooled. The proxy also caps streamed bodies in production.
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > MAX_BODY:
        return JSONResponse({"detail": f"File is larger than {settings.max_upload_mb} MB"}, status_code=413)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")  # a browser must not guess a file's type
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

# Shared platform routes ...
for r in (auth, projects, files, sheets, classifications, items, reports, ai, rooms_doors, document_context, assistant,
          markups, ocr, dashboard, facts, trades_router):
    app.include_router(r.router)
# ... then each enabled trade mounts its own routes (see app/trades/).
for _trade in trade_registry.enabled():
    for _router in _trade.routers():
        app.include_router(_router)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/ready")
def ready():
    """Readiness checks dependencies; /health remains a cheap process liveness probe."""
    from app.core.db import engine
    from app.core.context_db import ContextSessionLocal, init_context_database

    checks = {}
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        checks["database"] = True
    except SQLAlchemyError:
        checks["database"] = False
    try:
        if settings.context_database_url:
            if not init_context_database():
                checks["context_database"] = False
            else:
                with ContextSessionLocal() as context:
                    context.execute(text("SELECT 1"))
                checks["context_database"] = True
    except SQLAlchemyError:
        checks["context_database"] = False
    try:
        with Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1) as cache:
            checks["redis"] = bool(cache.ping())
    except (RedisError, OSError):
        checks["redis"] = False
    ok = all(checks.values())
    return JSONResponse({"ok": ok, "checks": checks}, status_code=200 if ok else 503)
