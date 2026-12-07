"""Privacy workflows: user data deletion and data retention.

Deletion removes the user's rows from every layer (raw, core, analytics, experiment
units), including anonymous pre-signup events linked through the identity map,
then rebuilds the daily aggregates for the affected dates. Only a salted hash of
the user id is kept (ops.deleted_users) so the ingestion API can refuse late or
replayed events for that user without storing the identifier itself.

Retention deletes raw events older than PA_RAW_RETENTION_DAYS *that have already
been processed* (seq ≤ watermark) and invalid events older than
PA_INVALID_RETENTION_DAYS. Derived tables are kept; consequence: a full replay can
only rebuild history inside the raw retention window (documented trade-off).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.config import get_settings
from app.ingestion.service import user_hash


def delete_user(conn: Connection, user_id: str) -> dict[str, Any]:
    h = user_hash(user_id)
    req_id = conn.execute(text("INSERT INTO ops.deletion_requests (user_hash, status) VALUES (:h, 'processing') RETURNING id"),
                          {"h": h}).scalar()
    anon = [r[0] for r in conn.execute(text("SELECT anonymous_id FROM core.identity_map WHERE user_id = :u"), {"u": user_id})]
    dates = [r[0] for r in conn.execute(text("SELECT activity_date FROM analytics.user_daily WHERE user_id = :u"), {"u": user_id})]
    signup = conn.execute(text("SELECT signup_date FROM core.users WHERE user_id = :u"), {"u": user_id}).scalar()
    if signup:
        dates.append(signup)
    p = {"u": user_id, "a": anon}
    counts = {}
    stmts = {
        "raw.events": "DELETE FROM raw.events WHERE user_id = :u OR anonymous_id = ANY(:a)",
        "raw.invalid_events": "DELETE FROM raw.invalid_events WHERE payload ->> 'user_id' = :u OR payload ->> 'anonymous_id' = ANY(:a)",
        "core.events": "DELETE FROM core.events WHERE user_id = :u OR anonymous_id = ANY(:a)",
        "core.sessions": "DELETE FROM core.sessions WHERE user_id = :u OR actor_id = :u",
        "core.orders": "DELETE FROM core.orders WHERE user_id = :u",
        "core.subscriptions": "DELETE FROM core.subscriptions WHERE user_id = :u",
        "core.identity_map": "DELETE FROM core.identity_map WHERE user_id = :u",
        "core.users": "DELETE FROM core.users WHERE user_id = :u",
        "analytics.user_daily": "DELETE FROM analytics.user_daily WHERE user_id = :u",
        "exp.assignments": "DELETE FROM exp.assignments WHERE unit_id = :u",
        "exp.exposures": "DELETE FROM exp.exposures WHERE unit_id = :u",
    }
    for table, sql in stmts.items():
        counts[table] = conn.execute(text(sql), p).rowcount
    if dates:
        conn.execute(text("DELETE FROM analytics.daily_metrics WHERE metric_date = ANY(:d)"), {"d": dates})
        conn.execute(text("""
            INSERT INTO analytics.daily_metrics (metric_date, active_users, new_users, sessions, events, orders, buyers, revenue_usd)
            SELECT d, COALESCE(a.au, 0), COALESCE(n.nu, 0), COALESCE(a.s, 0), COALESCE(a.ev, 0), COALESCE(a.o, 0), COALESCE(a.b, 0), COALESCE(a.r, 0)
            FROM unnest(CAST(:d AS date[])) d
            LEFT JOIN (SELECT activity_date, count(*) au, sum(n_sessions) s, sum(n_events) ev, sum(n_orders) o,
                              count(*) FILTER (WHERE n_orders > 0) b, sum(revenue_usd) r
                       FROM analytics.user_daily WHERE activity_date = ANY(:d) GROUP BY 1) a ON a.activity_date = d
            LEFT JOIN (SELECT signup_date, count(*) nu FROM core.users WHERE signup_date = ANY(:d) GROUP BY 1) n ON n.signup_date = d
            ON CONFLICT (metric_date) DO NOTHING"""), {"d": sorted(set(dates))})
    conn.execute(text("INSERT INTO ops.deleted_users (user_hash) VALUES (:h) ON CONFLICT DO NOTHING"), {"h": h})
    conn.execute(text("UPDATE ops.deletion_requests SET status = 'completed', completed_at = now(), rows_deleted = CAST(:r AS jsonb)"
                      " WHERE id = :id"), {"r": json.dumps(counts), "id": req_id})
    return {"request_id": req_id, "user_hash": h, "rows_deleted": counts, "linked_anonymous_ids": len(anon),
            "aggregates_rebuilt_for_dates": len(set(dates)),
            "note": "future events for this user are refused at ingestion (matched by salted hash)"}


def run_retention(conn: Connection, now: datetime | None = None) -> dict[str, Any]:
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    raw_cut = now - timedelta(days=s.raw_retention_days)
    inv_cut = now - timedelta(days=s.invalid_retention_days)
    wm = conn.execute(text("SELECT watermark_seq FROM ops.pipeline_state WHERE name = 'core_transform'")).scalar()
    counts = {
        "raw.events": conn.execute(text("DELETE FROM raw.events WHERE received_at < :c AND seq <= :wm"),
                                   {"c": raw_cut, "wm": wm}).rowcount,
        "raw.invalid_events": conn.execute(text("DELETE FROM raw.invalid_events WHERE received_at < :c"), {"c": inv_cut}).rowcount,
    }
    policy = {"raw_retention_days": s.raw_retention_days, "invalid_retention_days": s.invalid_retention_days,
              "raw_cutoff": raw_cut.isoformat(), "invalid_cutoff": inv_cut.isoformat()}
    conn.execute(text("INSERT INTO ops.retention_runs (policy, rows_deleted) VALUES (CAST(:p AS jsonb), CAST(:r AS jsonb))"),
                 {"p": json.dumps(policy), "r": json.dumps(counts)})
    return {"policy": policy, "rows_deleted": counts}


def deletion_requests(conn: Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(text(
        "SELECT id, user_hash, requested_at, completed_at, status, rows_deleted FROM ops.deletion_requests ORDER BY id DESC LIMIT 50")).mappings()]
