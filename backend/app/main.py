"""FastAPI application entry point."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi.util import get_remote_address
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles

from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.routers import (
    audit as audit_router,
    auth as auth_router,
    contractors as contractors_router,
    dashboard as dashboard_router,
    drivers as drivers_router,
    equipment as equipment_router,
    reports as reports_router,
    users as users_router,
    violation_types as violation_types_router,
    violations as violations_router,
)
from app.seed import seed_initial_data

logger = logging.getLogger("qurna_safety")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

settings = get_settings()

limiter = Limiter(key_func=get_remote_address, default_limits=["300/minute"])


def _run_lightweight_migrations() -> None:
    """Add new columns to existing tables without dropping data.

    SQLAlchemy `create_all` creates missing tables but never adds columns to
    existing ones. For small schema additions on the live SQLite database we
    use idempotent `ALTER TABLE ... ADD COLUMN` statements guarded by an
    inspector check so they're safe to run on every startup.
    """
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if "drivers" in inspector.get_table_names():
        existing_cols = {col["name"] for col in inspector.get_columns("drivers")}
        with engine.begin() as conn:
            if "safety_induction_training_date" not in existing_cols:
                conn.execute(text("ALTER TABLE drivers ADD COLUMN safety_induction_training_date DATETIME"))
                logger.info("Migration: added drivers.safety_induction_training_date")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ensure data dir exists & create tables
    Base.metadata.create_all(bind=engine)
    _run_lightweight_migrations()
    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()
    logger.info("Database initialized. JWT secret loaded.")
    yield


app = FastAPI(
    title=settings.APP_NAME,
    description="Driver Violation Tracking System for West Qurna Oil Field",
    version="1.0.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "Origin", "X-Requested-With"],
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error: %s", exc)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# Routers
app.include_router(auth_router.router)
app.include_router(users_router.router)
app.include_router(contractors_router.router)
app.include_router(drivers_router.router)
app.include_router(equipment_router.router)
app.include_router(violation_types_router.router)
app.include_router(violations_router.router)
app.include_router(dashboard_router.router)
app.include_router(reports_router.router)
app.include_router(audit_router.router)


@app.get("/api/health")
def health():
    return {"status": "ok", "app": settings.APP_NAME}


# Serve frontend static files if bundled into the container (for single-domain deploy).
# Uses an SPA-fallback strategy so client-side routes (/login, /drivers, etc.) return
# index.html instead of 404 — required for React Router deep-links and hard reloads.
_static_dir = Path(__file__).resolve().parent.parent / "static"
if _static_dir.exists():
    _index_html = _static_dir / "index.html"

    # Serve hashed asset bundles directly
    app.mount("/assets", StaticFiles(directory=str(_static_dir / "assets")), name="assets")

    from fastapi.responses import FileResponse

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        # API paths must never be served as SPA; if no router matched, it's a 404.
        # Static asset files (favicon, icons, etc.) are served if they exist;
        # everything else falls back to index.html for React Router deep links.
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        if full_path:
            candidate = _static_dir / full_path
            if candidate.is_file():
                return FileResponse(candidate)
        if _index_html.is_file():
            return FileResponse(_index_html)
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
