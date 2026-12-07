"""FastAPI application entry point.

    uvicorn app.main:app --port 8000
"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api import routes_analytics, routes_experiments, routes_ingest, routes_ops
from app.api.deps import cache
from app.config import get_settings
from app.db import connect, migrate

log = logging.getLogger("pa")


@asynccontextmanager
async def lifespan(_: FastAPI):
    applied = migrate()
    if applied:
        log.info("applied migrations: %s", applied)
    yield


app = FastAPI(title="Product Analytics & Experimentation Platform", version="1.0.0", lifespan=lifespan,
              description="Event ingestion, analytical models, funnels, cohorts, segmentation, revenue analytics "
                          "and a validated A/B experimentation engine.")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in get_settings().cors_origins.split(",")],
                   allow_methods=["*"], allow_headers=["*"], expose_headers=["Server-Timing", "Retry-After"])


@app.middleware("http")
async def timing(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - t0) * 1000:.1f}"
    return response


@app.get("/health", tags=["ops"])
def health() -> dict:
    with connect() as conn:
        conn.execute(text("SELECT 1"))
        wm = conn.execute(text("SELECT watermark_seq FROM ops.pipeline_state WHERE name = 'core_transform'")).scalar()
    return {"status": "ok", "database": "ok", "watermark_seq": wm, "cache": {"hits": cache.hits, "misses": cache.misses}}


app.include_router(routes_ingest.router)
app.include_router(routes_analytics.router)
app.include_router(routes_experiments.router)
app.include_router(routes_ops.router)
