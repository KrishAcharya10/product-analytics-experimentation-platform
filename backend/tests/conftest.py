"""Test fixtures. Integration tests run against a real PostgreSQL database
(PA_TEST_DATABASE_URL, default postgresql+psycopg2://analytics@localhost:5433/pa_test)
which is dropped and re-migrated at the start of the session and truncated between tests."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

TEST_URL = os.environ.get("PA_TEST_DATABASE_URL", "postgresql+psycopg2://analytics@localhost:5433/pa_test")
os.environ["PA_DATABASE_URL"] = TEST_URL          # must happen before app settings are first read
os.environ.setdefault("PA_RATE_LIMIT_ENABLED", "false")

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import connect, reset_database  # noqa: E402

TABLES = ["raw.events", "raw.invalid_events", "raw.ingest_batches", "core.identity_map", "core.events",
          "core.rejected_events", "core.users", "core.sessions", "core.orders", "core.subscriptions",
          "analytics.user_daily", "analytics.daily_metrics", "exp.experiments", "exp.variants", "exp.assignments",
          "exp.exposures", "exp.status_history", "exp.analysis_runs", "ops.pipeline_runs", "ops.dq_results",
          "ops.deleted_users", "ops.deletion_requests", "ops.retention_runs"]


@pytest.fixture(scope="session")
def db_url() -> str:
    get_settings.cache_clear()
    assert get_settings().database_url == TEST_URL
    reset_database(TEST_URL)
    return TEST_URL


@pytest.fixture()
def clean_db(db_url):
    with connect(db_url) as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
        conn.execute(text("UPDATE ops.pipeline_state SET watermark_seq = 0"))
    from app.api.deps import cache
    cache.clear()
    yield db_url


@pytest.fixture()
def client(clean_db):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        yield c


T0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def ev(name: str, user: str | None, t: datetime, props: dict[str, Any] | None = None, *, anon: str | None = None,
       session: str | None = "s1", version: int = 1, device: str = "desktop", region: str = "us",
       event_id: str | None = None) -> dict[str, Any]:
    """Build a valid event payload (defaults satisfy the schema registry where possible)."""
    defaults = {
        "user_signed_up": {"signup_method": "email", "acquisition_channel": "email", "campaign": "newsletter",
                           "customer_segment": "consumer"},
        "page_viewed": {"page": "/"},
        "product_viewed": {"product_id": "p1", "category": "home", "price": 10.0},
        "add_to_cart": {"product_id": "p1", "quantity": 1, "price": 10.0},
        "checkout_started": {"cart_value": 10.0, "n_items": 1},
        "feature_used": {"feature_name": "wishlist"},
        "search_performed": {"query": "lamp"},
    }
    p = {**defaults.get(name, {}), **(props or {})}
    e: dict[str, Any] = {"event_id": event_id or str(uuid.uuid4()), "event_name": name, "schema_version": version,
                         "timestamp": t.isoformat(), "properties": p,
                         "context": {"device_type": device, "region": region, "app_version": "3.2.0"}}
    if user:
        e["user_id"] = user
    if anon:
        e["anonymous_id"] = anon
    if session:
        e["session_id"] = session
    return e


def purchase(user: str, t: datetime, order_id: str, revenue: float, currency: str = "USD", session: str = "s1",
             **kw) -> dict[str, Any]:
    return ev("purchase_completed", user, t, {"order_id": order_id, "revenue": revenue, "currency": currency, "n_items": 1},
              version=2, session=session, **kw)


def load(db_url: str, events: list[dict[str, Any]], received_at: datetime | None = None) -> dict[str, Any]:
    from app.ingestion.service import ingest_batch
    with connect(db_url) as conn:
        r = ingest_batch(conn, events, source="test",
                         received_ats=[received_at] * len(events) if received_at else None)
    return r.as_dict()


def transform(db_url: str):
    from app.pipeline.transform import run_pipeline
    with connect(db_url) as conn:
        return run_pipeline(conn)


def days(n: float) -> timedelta:
    return timedelta(days=n)
