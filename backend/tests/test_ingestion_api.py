"""Integration tests: ingestion REST API against PostgreSQL."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.db import connect
from tests.conftest import ev


def now():
    return datetime.now(timezone.utc)


def count(db_url, sql):
    with connect(db_url) as c:
        return c.execute(text(sql)).scalar()


def test_single_valid_event_is_stored(client, clean_db):
    e = ev("page_viewed", "u1", now() - timedelta(seconds=5))
    r = client.post("/v1/events", json=e)
    assert r.status_code == 202, r.text
    assert r.json()["accepted"] == 1
    assert count(clean_db, f"SELECT count(*) FROM raw.events WHERE event_id = '{e['event_id']}'") == 1
    assert count(clean_db, "SELECT count(*) FROM raw.ingest_batches") == 1


def test_duplicate_event_id_is_idempotent(client, clean_db):
    e = ev("page_viewed", "u1", now())
    assert client.post("/v1/events", json=e).json()["accepted"] == 1
    r = client.post("/v1/events", json=e)
    assert r.status_code == 200 and r.json()["duplicates"] == 1 and r.json()["accepted"] == 0
    assert count(clean_db, "SELECT count(*) FROM raw.events") == 1


def test_invalid_event_is_tracked_not_dropped(client, clean_db):
    e = ev("product_viewed", "u1", now(), {"price": "free"})
    r = client.post("/v1/events", json=e)
    assert r.status_code == 422
    assert r.json()["errors"][0]["errors"] == ["type_error:price"]
    assert count(clean_db, "SELECT count(*) FROM raw.invalid_events") == 1
    assert count(clean_db, "SELECT count(*) FROM raw.events") == 0


def test_batch_with_mixed_events(client, clean_db):
    good = [ev("page_viewed", f"u{i}", now()) for i in range(5)]
    bad = ev("page_viewed", "u9", now() + timedelta(days=1))           # future timestamp
    late = ev("page_viewed", "u10", now() - timedelta(days=2))
    r = client.post("/v1/events/batch", json={"events": good + [good[0], bad, late, "garbage"]})
    body = r.json()
    assert r.status_code == 202
    assert body == {**body, "received": 9, "accepted": 6, "duplicates": 1, "invalid": 2, "late": 1}
    codes = {tuple(x["errors"]) for x in body["errors"]}
    assert ("future_timestamp",) in codes and ("not_an_object",) in codes


def test_batch_size_limit_and_bad_body(client):
    r = client.post("/v1/events/batch", json={"events": [ev("page_viewed", "u", now())] * 1001})
    assert r.status_code == 413
    assert client.post("/v1/events/batch", json={"evts": []}).status_code == 422
    assert client.post("/v1/events/batch", json={"events": []}).status_code == 422


def test_rate_limiting_returns_429(client, monkeypatch):
    from app.api import routes_ingest
    from app.config import get_settings
    from app.ingestion.ratelimit import TokenBucketLimiter
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(routes_ingest, "limiter", TokenBucketLimiter(rate_per_s=0.001, burst=10))
    events = [ev("page_viewed", "u", now()) for _ in range(8)]
    assert client.post("/v1/events/batch", json={"events": events}).status_code == 202
    r = client.post("/v1/events/batch", json={"events": events})
    assert r.status_code == 429 and "retry-after" in {k.lower() for k in r.headers}


def test_write_key_enforced_when_configured(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "write_key", "secret")
    e = ev("page_viewed", "u1", now())
    assert client.post("/v1/events", json=e).status_code == 401
    assert client.post("/v1/events", json=e, headers={"X-Write-Key": "secret"}).status_code == 202


def test_pii_never_reaches_storage(client, clean_db):
    e = ev("user_signed_up", "u1", now(), {"email": "x@y.com"}, anon="a1")
    r = client.post("/v1/events", json=e)
    assert r.json()["pii_fields_stripped"] == 1
    assert count(clean_db, "SELECT count(*) FROM raw.events WHERE properties::text LIKE '%x@y.com%'") == 0


def test_schema_registry_endpoint(client):
    reg = client.get("/v1/schemas").json()
    assert "purchase_completed" in reg["events"]
    assert set(reg["events"]["purchase_completed"]["versions"]) == {"1", "2"}
