import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import models  # noqa: F401 - register tables
from app.core.config import ai_mode, settings
from app.core.migrate import migrate

logging.basicConfig(level=logging.INFO)  # no-op when a server has already set up the root logger
log = logging.getLogger(__name__)
from app.routers import ai, assistant, auth, classifications, dashboard, document_context, facts, files, items, markups, ocr, projects, reports, rooms_doors, sheets, training, wall_takeoff, walls

@asynccontextmanager
async def lifespan(_app: FastAPI):
    log.info("AI mode: %s", ai_mode(settings))
    migrate()
    yield


app = FastAPI(title="Protake API", version="0.1.0", lifespan=lifespan)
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
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

for r in (auth, projects, files, sheets, classifications, items, reports, ai, walls, rooms_doors, training, document_context, assistant, wall_takeoff, markups, ocr, dashboard, facts):
    app.include_router(r.router)


@app.get("/health")
def health():
    return {"ok": True}
