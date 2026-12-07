"""Ingestion service: validate → minimise → idempotent insert into the raw store.

Two write paths share the same validation code:

* `ingest_batch`  — used by the REST API (single and batch endpoints). Inserts
  with `INSERT … ON CONFLICT (event_id) DO NOTHING RETURNING event_id`, so a
  client retry with the same event_id is acknowledged as a duplicate rather
  than stored twice.
* `bulk_ingest`   — used by the dataset loader and benchmarks. Streams rows
  through PostgreSQL COPY into a temporary table, then performs the same
  conflict-ignoring insert. The received_at timestamp can be supplied per
  event so that simulated historical traffic keeps realistic ingestion lag.
"""
from __future__ import annotations

import hashlib
import io
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from psycopg2.extras import execute_values
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.config import get_settings
from app.ingestion.validation import InvalidEvent, ValidatedEvent, validate_event


@dataclass
class BatchResult:
    batch_id: str
    received: int = 0
    accepted: int = 0
    duplicates: int = 0
    invalid: int = 0
    late: int = 0
    pii_stripped: int = 0
    rejected_deleted_user: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)   # first N invalid events, for the client
    latency_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id, "received": self.received, "accepted": self.accepted,
            "duplicates": self.duplicates, "invalid": self.invalid, "late": self.late,
            "pii_fields_stripped": self.pii_stripped, "latency_ms": round(self.latency_ms, 2),
            "errors": self.errors,
        }


def user_hash(user_id: str) -> str:
    salt = get_settings().privacy_salt
    return hashlib.sha256(f"{salt}:{user_id}".encode()).hexdigest()


def _deleted_hashes(conn: Connection, user_ids: set[str]) -> set[str]:
    if not user_ids:
        return set()
    hashes = {user_hash(u): u for u in user_ids}
    rows = conn.execute(text("SELECT user_hash FROM ops.deleted_users WHERE user_hash = ANY(:h)"),
                        {"h": list(hashes)}).scalars().all()
    return {hashes[h] for h in rows}


def _partition(events: Sequence[Any], now: datetime, received_ats: Sequence[datetime] | None
               ) -> tuple[list[tuple[ValidatedEvent, datetime]], list[tuple[InvalidEvent, datetime]]]:
    s = get_settings()
    valid, invalid = [], []
    for i, raw in enumerate(events):
        rcv = received_ats[i] if received_ats is not None else now
        if received_ats is None and isinstance(raw, dict) and len(json.dumps(raw, default=str)) > s.max_event_bytes:
            invalid.append((InvalidEvent(str(raw.get("event_id")), raw.get("event_name"), ["payload_too_large"],
                                         [{"code": "payload_too_large"}], None), rcv))
            continue
        r = validate_event(raw, now=now, received_at=rcv, max_future_skew_s=s.max_future_skew_s,
                           max_event_age_days=s.max_event_age_days, late_threshold_s=s.late_threshold_s)
        (valid if isinstance(r, ValidatedEvent) else invalid).append((r, rcv))
    return valid, invalid


def _drop_in_batch_duplicates(valid: list[tuple[ValidatedEvent, datetime]]) -> tuple[list, int]:
    seen: set[str] = set()
    out, dups = [], 0
    for v, rcv in valid:
        if v.event_id in seen:
            dups += 1
            continue
        seen.add(v.event_id)
        out.append((v, rcv))
    return out, dups


def _insert_invalid(conn: Connection, invalid, batch_id: str, source: str) -> None:
    if not invalid:
        return
    rows = [(rcv, batch_id, source, iv.event_id, iv.event_name, iv.error_codes,
             json.dumps(iv.errors), json.dumps(iv.payload, default=str) if iv.payload is not None else None)
            for iv, rcv in invalid]
    cur = conn.connection.cursor()
    execute_values(cur, "INSERT INTO raw.invalid_events (received_at, batch_id, source, event_id, event_name,"
                        " error_codes, errors, payload) VALUES %s", rows,
                   template="(%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)", page_size=1000)


def _row(v: ValidatedEvent, rcv: datetime, batch_id: str, source: str) -> tuple:
    return (v.event_id, v.event_name, v.schema_version, v.event_time, rcv, v.user_id, v.anonymous_id,
            v.session_id, json.dumps(v.properties), json.dumps(v.context), batch_id, source, v.is_late,
            v.warnings or None)


def _record_batch(conn: Connection, res: BatchResult, source: str, client_id: str | None, now: datetime) -> None:
    conn.execute(text(
        "INSERT INTO raw.ingest_batches (batch_id, received_at, source, client_id, n_received, n_accepted,"
        " n_duplicate, n_invalid, n_late, n_pii_stripped, latency_ms) VALUES"
        " (:b, :r, :s, :c, :nr, :na, :nd, :ni, :nl, :np, :lat)"),
        {"b": res.batch_id, "r": now, "s": source, "c": client_id, "nr": res.received, "na": res.accepted,
         "nd": res.duplicates, "ni": res.invalid, "nl": res.late, "np": res.pii_stripped, "lat": res.latency_ms})


def _common(conn: Connection, events: Sequence[Any], source: str, received_ats, now: datetime):
    res = BatchResult(batch_id=str(uuid.uuid4()), received=len(events))
    valid, invalid = _partition(events, now, received_ats)
    valid, in_batch_dups = _drop_in_batch_duplicates(valid)
    res.duplicates += in_batch_dups

    # Refuse events for users who exercised their right to deletion.
    deleted = _deleted_hashes(conn, {v.user_id for v, _ in valid if v.user_id})
    if deleted:
        kept = []
        for v, rcv in valid:
            if v.user_id in deleted:
                invalid.append((InvalidEvent(v.event_id, v.event_name, ["deleted_user"], [{"code": "deleted_user"}], None), rcv))
                res.rejected_deleted_user += 1
            else:
                kept.append((v, rcv))
        valid = kept

    res.invalid = len(invalid)
    res.pii_stripped = sum(v.pii_stripped for v, _ in valid)
    res.errors = [{"event_id": iv.event_id, "event_name": iv.event_name, "errors": iv.error_codes}
                  for iv, _ in invalid[:20]]
    return res, valid, invalid


def ingest_batch(conn: Connection, events: Sequence[Any], *, source: str = "api",
                 client_id: str | None = None, received_ats: Sequence[datetime] | None = None) -> BatchResult:
    t0 = time.perf_counter()
    now = datetime.now(timezone.utc)
    res, valid, invalid = _common(conn, events, source, received_ats, now)
    _insert_invalid(conn, invalid, res.batch_id, source)
    if valid:
        cur = conn.connection.cursor()
        inserted = execute_values(
            cur,
            "INSERT INTO raw.events (event_id, event_name, schema_version, event_time, received_at, user_id,"
            " anonymous_id, session_id, properties, context, batch_id, source, is_late, warnings) VALUES %s"
            " ON CONFLICT (event_id) DO NOTHING RETURNING event_id, is_late",
            [_row(v, rcv, res.batch_id, source) for v, rcv in valid],
            template="(%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s, %s)",
            page_size=1000, fetch=True)
        res.accepted = len(inserted)
        res.late = sum(1 for r in inserted if r[1])
        res.duplicates += len(valid) - res.accepted
    res.latency_ms = (time.perf_counter() - t0) * 1000
    _record_batch(conn, res, source, client_id, now)
    return res


_COPY_ESCAPES = str.maketrans({"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"})


def _copy_value(v: Any) -> str:
    """Encode one field for COPY ... FORMAT text (backslash, tab, CR and LF escaped)."""
    if v is None:
        return "\\N"
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, bool):
        return "t" if v else "f"
    if isinstance(v, list):
        v = "{" + ",".join('"' + str(x).replace("\\", "\\\\").replace('"', '\\"') + '"' for x in v) + "}"
    return str(v).translate(_COPY_ESCAPES)


def bulk_ingest(conn: Connection, events: Sequence[Any], received_ats: Sequence[datetime] | None = None,
                *, source: str = "bulk_loader") -> BatchResult:
    """High-throughput path: same validation, COPY into a temp table, conflict-ignoring insert."""
    t0 = time.perf_counter()
    now = datetime.now(timezone.utc)
    res, valid, invalid = _common(conn, events, source, received_ats, now)
    _insert_invalid(conn, invalid, res.batch_id, source)
    if valid:
        buf = io.StringIO()
        for v, rcv in valid:
            buf.write("\t".join(_copy_value(x) for x in _row(v, rcv, res.batch_id, source)))
            buf.write("\n")
        buf.seek(0)
        cur = conn.connection.cursor()
        cols = ("event_id, event_name, schema_version, event_time, received_at, user_id, anonymous_id, session_id,"
                " properties, context, batch_id, source, is_late, warnings")
        # Staging table deliberately has no defaults: seq must only be drawn once, on the final insert.
        cur.execute(f"CREATE TEMP TABLE IF NOT EXISTS _stage_events ON COMMIT DELETE ROWS AS"
                    f" SELECT {cols} FROM raw.events WITH NO DATA")
        cur.copy_expert(f"COPY _stage_events ({cols}) FROM STDIN WITH (FORMAT text)", buf)
        # Received order is preserved so `seq` reflects arrival order (needed for late-event semantics).
        cur.execute(f"INSERT INTO raw.events ({cols}) SELECT {cols} FROM _stage_events ORDER BY received_at"
                    " ON CONFLICT (event_id) DO NOTHING")
        res.accepted = cur.rowcount
        cur.execute("SELECT count(*) FROM raw.events e JOIN _stage_events s USING (event_id) WHERE e.batch_id = %s AND e.is_late",
                    (res.batch_id,))
        res.late = cur.fetchone()[0]
        cur.execute("TRUNCATE _stage_events")
        res.duplicates += len(valid) - res.accepted
    res.latency_ms = (time.perf_counter() - t0) * 1000
    _record_batch(conn, res, source, None, now)
    return res


def iter_chunks(items: Iterable[Any], size: int) -> Iterable[list[Any]]:
    chunk: list[Any] = []
    for it in items:
        chunk.append(it)
        if len(chunk) >= size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk
