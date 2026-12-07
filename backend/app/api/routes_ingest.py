"""Event ingestion API."""
from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, Response
from sqlalchemy.engine import Connection

from app.api.deps import get_conn
from app.config import get_settings
from app.ingestion.ratelimit import TokenBucketLimiter
from app.ingestion.service import ingest_batch
from app.ingestion.validation import load_registry

router = APIRouter(prefix="/v1", tags=["ingestion"])
_settings = get_settings()
limiter = TokenBucketLimiter(_settings.rate_limit_events_per_s, _settings.rate_limit_burst)


def _client(request: Request, write_key: str | None) -> str:
    s = get_settings()
    if s.write_key and write_key != s.write_key:
        raise HTTPException(401, "invalid or missing X-Write-Key")
    return f"key:{write_key}" if write_key else f"ip:{request.client.host if request.client else 'unknown'}"


def _limit(client: str, n: int, response: Response) -> None:
    if not get_settings().rate_limit_enabled:
        return
    ok, wait = limiter.acquire(client, n)
    if not ok:
        retry = "60" if math.isinf(wait) else str(max(1, math.ceil(wait)))
        raise HTTPException(429, f"rate limit exceeded for {client}", headers={"Retry-After": retry})


@router.post("/events/batch", status_code=202, summary="Ingest a batch of events")
def ingest_events_batch(request: Request, response: Response, body: dict[str, Any] = Body(...),
                        x_write_key: str | None = Header(default=None), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    """Body: `{"events": [ ... ]}`. Each event is validated independently: invalid events are
    stored in raw.invalid_events and reported back; valid ones are inserted idempotently by event_id.
    Response codes: 202 accepted (possibly with per-event errors), 413 batch too large, 429 rate limited."""
    client = _client(request, x_write_key)
    events = body.get("events")
    if not isinstance(events, list):
        raise HTTPException(422, "body must be an object with an 'events' array")
    if len(events) > get_settings().max_batch_size:
        raise HTTPException(413, f"batch of {len(events)} exceeds max_batch_size={get_settings().max_batch_size}; split it")
    if not events:
        raise HTTPException(422, "events array is empty")
    _limit(client, len(events), response)
    source = "sdk" if request.headers.get("x-sdk") else "api"
    return ingest_batch(conn, events, source=source, client_id=client).as_dict()


@router.post("/events", status_code=202, summary="Ingest a single event")
def ingest_event(request: Request, response: Response, event: dict[str, Any] = Body(...),
                 x_write_key: str | None = Header(default=None), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    client = _client(request, x_write_key)
    _limit(client, 1, response)
    res = ingest_batch(conn, [event], source="api", client_id=client).as_dict()
    if res["invalid"]:
        # Commit happens on dependency exit; the invalid event is still recorded.
        response.status_code = 422
    elif res["duplicates"]:
        response.status_code = 200
    return res


@router.get("/schemas", summary="Event schema registry")
def schemas() -> dict[str, Any]:
    return load_registry()
