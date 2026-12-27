"""Krakari FastAPI application composition root."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from app.db import close_pool, init_pool
from app.observability import observability_http_middleware
from app.routers import (
    ai_config as ai_config_router,
    auth_routes,
    chat as chat_router,
    connectors as connectors_router,
    documents as documents_router,
    entities as entities_router,
    events as events_router,
    household as household_router,
    kitchen as kitchen_router,
    links as links_router,
    mcp as mcp_router,
    metrics as metrics_router,
    notifications as notifications_router,
    tasks as tasks_router,
)
from app.services.auth_sessions import SESSION_COOKIE_NAME
from app.services.bootstrap import bootstrap_domain_plugins


def _configure_app_logging() -> None:
    app_logger = logging.getLogger("app")
    if app_logger.level == logging.NOTSET:
        app_logger.setLevel(logging.INFO)
    if not app_logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        app_logger.addHandler(handler)


@asynccontextmanager
async def lifespan(_: FastAPI):
    _configure_app_logging()
    bootstrap_domain_plugins()
    init_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(
    title="Krakari API",
    version="0.5.1",
    description="Personal family knowledge base, household ontology, and hybrid RAG API",
    lifespan=lifespan,
)


@app.middleware("http")
async def add_security_headers_and_csrf(request: Request, call_next: Any) -> Response:
    # Same-origin CSRF check when authenticated via HttpOnly session cookie on state-changing requests
    if (
        request.method in ("POST", "PUT", "PATCH", "DELETE")
        and SESSION_COOKIE_NAME in request.cookies
        and not request.url.path.startswith("/api/webhooks/")
    ):
        origin = request.headers.get("origin") or request.headers.get("referer")
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip().lower()
        if origin and host:
            parsed_origin = urlparse(origin)
            origin_host = (parsed_origin.netloc or "").strip().lower()
            if origin_host and origin_host != host:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Cross-origin request blocked by CSRF policy."},
                )

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), geolocation=()")
    return response


app.middleware("http")(observability_http_middleware)


# Cluster-internal Prometheus metrics endpoint (scraped via ServiceMonitor, never exposed publicly)
app.include_router(metrics_router.router)


# Core endpoints mounted at both root (CLI/benchmark compatibility) and /api/*
for core in (events_router.core_router, entities_router.core_router, documents_router.core_router):
    app.include_router(core)
    app.include_router(core, prefix="/api")

# V2 Web UI & domain workspace routers (already prefixed with /api)
for domain_router in (
    auth_routes.router,
    events_router.api_router,
    documents_router.api_router,
    entities_router.api_router,
    chat_router.router,
    household_router.router,
    tasks_router.router,
    kitchen_router.router,
    links_router.router,
    mcp_router.router,
    connectors_router.router,
    connectors_router.admin_router,
    ai_config_router.router,
    notifications_router.router,
):
    app.include_router(domain_router)


def _resolve_static_dir() -> Path | None:
    candidates = [
        Path("/app/static"),
        Path(__file__).resolve().parents[1] / "frontend" / "build",
    ]
    for path in candidates:
        if (path / "index.html").is_file():
            return path.resolve()
    return None


@app.get("/{full_path:path}", include_in_schema=False)
def serve_spa(full_path: str) -> Response:
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")

    static_dir = _resolve_static_dir()
    if static_dir is None:
        raise HTTPException(status_code=404, detail="Frontend bundle not built")

    if full_path:
        candidate = (static_dir / full_path).resolve()
        if candidate.is_relative_to(static_dir) and candidate.is_file():
            return FileResponse(candidate)

    return FileResponse(static_dir / "index.html")
