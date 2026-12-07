"""Raw → core → analytics transformation (incremental, idempotent, replayable).

The pipeline processes raw events whose ingestion sequence number is above the
stored watermark. It is driven by *ingestion order*, not event time, so a late
event (old event_time, new seq) is simply part of the next increment: every
aggregate that depends on its (user, date) or session is deleted and rebuilt
from core.events. Re-running with no new data is a no-op; `replay()` truncates
the derived layers and rebuilds everything from raw.

Steps (one transaction, advisory-locked so two runs cannot interleave):
 1. select the increment            raw.events where watermark < seq <= max(seq)
 2. identity links                  user_signed_up carrying anonymous_id + user_id
 3. retroactive stitching           earlier anonymous core events → user_id
 4. normalise                       device/region canonicalisation, UTC dates, v1→v2
                                    purchase upcast, USD conversion, derived session ids
 5. reject                          business-rule violations → core.rejected_events
 6. deduplicate + insert            content dedup key (order_id for purchases)
 7. users                           signup facts, inferred users, first/last seen
 8. sessions, user_daily, daily_metrics, orders, subscriptions, exposures (affected keys only)
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.pipeline.reference import DEVICE_MAP, FX_TO_USD, REGION_MAP

PIPELINE = "core_transform"


def _values(mapping: dict[str, Any]) -> str:
    return ", ".join(f"('{k}', '{v}')" if isinstance(v, str) else f"('{k}', {v})" for k, v in mapping.items())


@dataclass
class RunResult:
    run_id: int
    mode: str
    from_seq: int
    to_seq: int
    n_raw: int = 0
    n_inserted: int = 0
    n_content_duplicates: int = 0
    n_rejected: int = 0
    n_late: int = 0
    n_identity_stitched: int = 0
    n_affected_users: int = 0
    n_affected_dates: int = 0
    duration_ms: float = 0.0
    step_ms: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


STAGE_SQL = f"""
CREATE TEMP TABLE _staged ON COMMIT DROP AS
SELECT
    n.seq, n.event_id, n.event_name, n.schema_version, n.event_time, n.received_at, n.is_late,
    COALESCE(n.user_id, m.user_id) AS user_id,
    n.anonymous_id,
    COALESCE(n.user_id, m.user_id, 'anon:' || n.anonymous_id) AS actor_id,
    COALESCE(n.session_id,
             'derived:' || COALESCE(n.user_id, m.user_id, 'anon:' || n.anonymous_id) || ':'
             || floor(extract(epoch FROM n.event_time) / 1800)::bigint) AS session_id,
    (n.event_time AT TIME ZONE 'UTC')::date AS event_date,
    GREATEST(0, extract(epoch FROM n.received_at - n.event_time))::int AS ingest_lag_s,
    COALESCE(dm.canonical, 'unknown') AS device_type,
    COALESCE(rm.canonical, 'unknown') AS region,
    n.context ->> 'app_version' AS app_version,
    CASE WHEN n.event_name = 'purchase_completed' THEN round(
        CASE WHEN n.schema_version = 1 THEN (n.properties ->> 'amount')::numeric
             ELSE (n.properties ->> 'revenue')::numeric * fx.rate END, 2) END AS revenue_usd,
    n.properties ->> 'order_id' AS order_id,
    n.properties ->> 'product_id' AS product_id,
    lower(n.properties ->> 'category') AS category,
    lower(n.properties ->> 'feature_name') AS feature_name,
    n.properties ->> 'plan' AS plan,
    CASE WHEN n.event_name = 'purchase_completed' AND n.schema_version = 1
         THEN (n.properties - 'amount') || jsonb_build_object(
                 'revenue', n.properties -> 'amount', 'currency', 'USD', 'upcast_from_version', 1)
         ELSE n.properties END AS properties,
    CASE
        WHEN n.event_name = 'purchase_completed' THEN 'order:' || (n.properties ->> 'order_id')
        WHEN n.event_name IN ('subscription_started', 'subscription_cancelled')
             THEN 'sub:' || n.event_name || ':' || (n.properties ->> 'subscription_id')
        ELSE md5(COALESCE(n.user_id, m.user_id, 'anon:' || n.anonymous_id) || '|' || n.event_name || '|'
                 || date_trunc('second', n.event_time)::text || '|' || n.properties::text)
    END AS dedup_key,
    CASE
        WHEN n.event_name = 'purchase_completed' AND n.schema_version = 2 AND fx.rate IS NULL THEN 'unknown_currency'
        WHEN n.event_name = 'purchase_completed'
             AND COALESCE((n.properties ->> 'revenue')::numeric, (n.properties ->> 'amount')::numeric, 0) <= 0 THEN 'non_positive_revenue'
        WHEN n.event_name = 'purchase_completed'
             AND COALESCE((n.properties ->> 'revenue')::numeric * fx.rate, (n.properties ->> 'amount')::numeric) > 100000 THEN 'implausible_revenue'
        ELSE NULL
    END AS reject_reason
FROM _new n
LEFT JOIN core.identity_map m ON n.user_id IS NULL AND m.anonymous_id = n.anonymous_id
LEFT JOIN (VALUES {_values(DEVICE_MAP)}) AS dm(raw, canonical) ON dm.raw = lower(trim(n.context ->> 'device_type'))
LEFT JOIN (VALUES {_values(REGION_MAP)}) AS rm(raw, canonical) ON rm.raw = lower(trim(n.context ->> 'region'))
LEFT JOIN (VALUES {_values(FX_TO_USD)}) AS fx(currency, rate) ON fx.currency = n.properties ->> 'currency'
"""

CORE_COLS = ("event_id, seq, actor_id, user_id, anonymous_id, session_id, event_name, event_time, event_date,"
             " received_at, ingest_lag_s, schema_version, device_type, region, app_version, revenue_usd, order_id,"
             " product_id, category, feature_name, plan, properties, dedup_key")

USER_DAILY_SELECT = """
SELECT e.user_id, e.event_date,
       count(*),
       count(DISTINCT e.session_id),
       count(*) FILTER (WHERE e.event_name = 'page_viewed'),
       count(*) FILTER (WHERE e.event_name = 'product_viewed'),
       count(*) FILTER (WHERE e.event_name = 'search_performed'),
       count(*) FILTER (WHERE e.event_name = 'add_to_cart'),
       count(*) FILTER (WHERE e.event_name = 'checkout_started'),
       count(DISTINCT e.order_id) FILTER (WHERE e.event_name = 'purchase_completed'),
       COALESCE(sum(e.revenue_usd) FILTER (WHERE e.event_name = 'purchase_completed'), 0),
       count(*) FILTER (WHERE e.event_name = 'feature_used')
FROM core.events e
"""


_STEP_TIMES: dict[str, float] | None = None


def _exec(conn: Connection, sql: str, params: dict | None = None) -> int:
    t = time.perf_counter()
    n = conn.execute(text(sql), params or {}).rowcount
    if _STEP_TIMES is not None:
        key = " ".join(sql.split())[:70]
        _STEP_TIMES[key] = _STEP_TIMES.get(key, 0.0) + (time.perf_counter() - t) * 1000
    return n


def _scalar(conn: Connection, sql: str, params: dict | None = None) -> Any:
    return conn.execute(text(sql), params or {}).scalar()


def run_pipeline(conn: Connection, mode: str = "incremental", max_events: int | None = None,
                 _after_insert=None) -> RunResult:
    global _STEP_TIMES
    t0 = time.perf_counter()
    started = datetime.now(timezone.utc)
    _STEP_TIMES = {}
    _exec(conn, "SELECT pg_advisory_xact_lock(777)")
    wm = _scalar(conn, "SELECT watermark_seq FROM ops.pipeline_state WHERE name = :n FOR UPDATE", {"n": PIPELINE})
    hi = _scalar(conn, "SELECT COALESCE(max(seq), 0) FROM raw.events")
    if max_events is not None:
        hi = min(hi, wm + max_events)
    run_id = _scalar(conn, "INSERT INTO ops.pipeline_runs (started_at, mode, from_seq, to_seq, status)"
                           " VALUES (:s, :m, :f, :t, 'running') RETURNING id",
                     {"s": started, "m": mode, "f": wm, "t": hi})
    res = RunResult(run_id=run_id, mode=mode, from_seq=wm, to_seq=hi)
    if hi <= wm:
        return _finish(conn, res, t0)

    # 1. increment
    res.n_raw = _exec(conn, "CREATE TEMP TABLE _new ON COMMIT DROP AS"
                            " SELECT * FROM raw.events WHERE seq > :lo AND seq <= :hi", {"lo": wm, "hi": hi})
    res.n_late = _scalar(conn, "SELECT count(*) FROM _new WHERE is_late")

    # 2. identity links (first link wins; an anonymous_id never moves between users)
    _exec(conn, """
        INSERT INTO core.identity_map (anonymous_id, user_id, linked_at)
        SELECT DISTINCT ON (anonymous_id) anonymous_id, user_id, event_time FROM _new
        WHERE anonymous_id IS NOT NULL AND user_id IS NOT NULL AND event_name = 'user_signed_up'
        ORDER BY anonymous_id, event_time
        ON CONFLICT (anonymous_id) DO NOTHING""")

    # 3. retroactively stitch anonymous events already in core
    _exec(conn, "CREATE TEMP TABLE _stitched (user_id TEXT, event_date DATE, session_id TEXT) ON COMMIT DROP")
    res.n_identity_stitched = _exec(conn, """
        WITH up AS (
            UPDATE core.events e SET user_id = m.user_id, actor_id = m.user_id
            FROM core.identity_map m
            WHERE e.user_id IS NULL AND e.anonymous_id = m.anonymous_id
              AND m.anonymous_id IN (SELECT anonymous_id FROM _new WHERE anonymous_id IS NOT NULL)
            RETURNING e.user_id, e.event_date, e.session_id)
        INSERT INTO _stitched SELECT * FROM up""")

    # 4-5. normalise, flag rule violations
    _exec(conn, STAGE_SQL)
    res.n_rejected = _exec(conn, """
        INSERT INTO core.rejected_events (event_id, seq, event_name, reason)
        SELECT event_id, seq, event_name, reject_reason FROM _staged WHERE reject_reason IS NOT NULL
        ON CONFLICT (event_id) DO NOTHING""")

    # 6. dedup + insert; capture what was actually inserted
    _exec(conn, """CREATE TEMP TABLE _ins ON COMMIT DROP AS
                   SELECT event_id, actor_id, user_id, session_id, event_name, event_time, event_date,
                          device_type, region, revenue_usd, order_id, properties
                   FROM core.events WITH NO DATA""")
    res.n_inserted = _exec(conn, f"""
        WITH ins AS (
            INSERT INTO core.events ({CORE_COLS})
            SELECT {CORE_COLS} FROM _staged WHERE reject_reason IS NULL ORDER BY seq
            ON CONFLICT DO NOTHING
            RETURNING event_id, actor_id, user_id, session_id, event_name, event_time, event_date,
                      device_type, region, revenue_usd, order_id, properties)
        INSERT INTO _ins SELECT * FROM ins""")
    n_candidates = _scalar(conn, "SELECT count(*) FROM _staged WHERE reject_reason IS NULL")
    if _after_insert is not None:
        _after_insert(conn)
    res.n_content_duplicates = n_candidates - res.n_inserted

    # affected keys
    _exec(conn, """CREATE TEMP TABLE _aff_pairs ON COMMIT DROP AS
                   SELECT DISTINCT user_id, event_date FROM _ins WHERE user_id IS NOT NULL
                   UNION SELECT DISTINCT user_id, event_date FROM _stitched""")
    _exec(conn, """CREATE TEMP TABLE _aff_sessions ON COMMIT DROP AS
                   SELECT DISTINCT session_id FROM _ins UNION SELECT DISTINCT session_id FROM _stitched""")
    res.n_affected_users = _scalar(conn, "SELECT count(DISTINCT user_id) FROM _aff_pairs")

    # 7. users: signup facts (overwrite inferred rows), inferred users, first/last seen, fill unknowns
    _exec(conn, """
        INSERT INTO core.users AS u (user_id, signup_at, signup_date, signup_source, acquisition_channel, campaign,
                                     customer_segment, region, device_type, first_seen_at, last_seen_at)
        SELECT DISTINCT ON (user_id) user_id, event_time, event_date, 'event',
               lower(COALESCE(properties ->> 'acquisition_channel', 'unknown')),
               lower(COALESCE(properties ->> 'campaign', 'none')),
               COALESCE(properties ->> 'customer_segment', 'unknown'),
               region, device_type, event_time, event_time
        FROM _ins WHERE event_name = 'user_signed_up' AND user_id IS NOT NULL
        ORDER BY user_id, event_time
        ON CONFLICT (user_id) DO UPDATE SET
            signup_at = EXCLUDED.signup_at, signup_date = EXCLUDED.signup_date, signup_source = 'event',
            acquisition_channel = EXCLUDED.acquisition_channel, campaign = EXCLUDED.campaign,
            customer_segment = EXCLUDED.customer_segment,
            region = CASE WHEN EXCLUDED.region <> 'unknown' THEN EXCLUDED.region ELSE u.region END,
            device_type = CASE WHEN EXCLUDED.device_type <> 'unknown' THEN EXCLUDED.device_type ELSE u.device_type END,
            first_seen_at = LEAST(u.first_seen_at, EXCLUDED.first_seen_at)
        WHERE u.signup_source = 'inferred'""")
    _exec(conn, """
        INSERT INTO core.users (user_id, signup_at, signup_date, signup_source, acquisition_channel, campaign,
                                customer_segment, region, device_type, first_seen_at, last_seen_at)
        SELECT user_id, min(event_time), (min(event_time) AT TIME ZONE 'UTC')::date, 'inferred', 'unknown', 'none', 'unknown',
               COALESCE(mode() WITHIN GROUP (ORDER BY region) FILTER (WHERE region <> 'unknown'), 'unknown'),
               COALESCE(mode() WITHIN GROUP (ORDER BY device_type) FILTER (WHERE device_type <> 'unknown'), 'unknown'),
               min(event_time), max(event_time)
        FROM _ins WHERE user_id IS NOT NULL GROUP BY user_id
        ON CONFLICT (user_id) DO NOTHING""")
    _exec(conn, """
        UPDATE core.users u SET
            first_seen_at = LEAST(u.first_seen_at, a.min_t),
            last_seen_at = GREATEST(u.last_seen_at, a.max_t),
            region = CASE WHEN u.region = 'unknown' AND a.region IS NOT NULL THEN a.region ELSE u.region END,
            device_type = CASE WHEN u.device_type = 'unknown' AND a.device IS NOT NULL THEN a.device ELSE u.device_type END
        FROM (SELECT user_id, min(event_time) min_t, max(event_time) max_t,
                     mode() WITHIN GROUP (ORDER BY region) FILTER (WHERE region <> 'unknown') region,
                     mode() WITHIN GROUP (ORDER BY device_type) FILTER (WHERE device_type <> 'unknown') device
              FROM _ins WHERE user_id IS NOT NULL GROUP BY user_id) a
        WHERE u.user_id = a.user_id""")

    # 8a. sessions
    _exec(conn, "DELETE FROM core.sessions WHERE session_id IN (SELECT session_id FROM _aff_sessions)")
    _exec(conn, """
        INSERT INTO core.sessions (session_id, actor_id, user_id, started_at, ended_at, duration_s, n_events,
                                   n_page_views, device_type, has_purchase)
        SELECT session_id, COALESCE(max(user_id), min(actor_id)), max(user_id), min(event_time), max(event_time),
               extract(epoch FROM max(event_time) - min(event_time))::int, count(*),
               count(*) FILTER (WHERE event_name = 'page_viewed'),
               COALESCE(mode() WITHIN GROUP (ORDER BY device_type) FILTER (WHERE device_type <> 'unknown'), 'unknown'),
               bool_or(event_name = 'purchase_completed')
        FROM core.events WHERE session_id IN (SELECT session_id FROM _aff_sessions)
        GROUP BY session_id""")

    # 8b. user_daily for affected (user, date) pairs; experiment_exposure is system-emitted, not activity
    _exec(conn, """DELETE FROM analytics.user_daily d USING _aff_pairs p
                   WHERE d.user_id = p.user_id AND d.activity_date = p.event_date""")
    _exec(conn, USER_DAILY_SELECT.replace("SELECT", "INSERT INTO analytics.user_daily SELECT", 1) + """
        JOIN _aff_pairs p ON e.user_id = p.user_id AND e.event_date = p.event_date
        WHERE e.event_name <> 'experiment_exposure'
        GROUP BY e.user_id, e.event_date""")

    # 8c. daily metrics for affected dates and the signup dates of affected users
    _exec(conn, """CREATE TEMP TABLE _aff_dates ON COMMIT DROP AS
                   SELECT DISTINCT event_date AS d FROM _aff_pairs
                   UNION SELECT DISTINCT u.signup_date FROM core.users u JOIN (SELECT DISTINCT user_id FROM _aff_pairs) a USING (user_id)""")
    res.n_affected_dates = _scalar(conn, "SELECT count(*) FROM _aff_dates")
    _exec(conn, "DELETE FROM analytics.daily_metrics WHERE metric_date IN (SELECT d FROM _aff_dates)")
    _exec(conn, """
        INSERT INTO analytics.daily_metrics (metric_date, active_users, new_users, sessions, events, orders, buyers, revenue_usd)
        SELECT d.d, COALESCE(a.au, 0), COALESCE(n.nu, 0), COALESCE(a.s, 0), COALESCE(a.ev, 0), COALESCE(a.o, 0),
               COALESCE(a.b, 0), COALESCE(a.r, 0)
        FROM _aff_dates d
        LEFT JOIN (SELECT activity_date, count(*) au, sum(n_sessions) s, sum(n_events) ev, sum(n_orders) o,
                          count(*) FILTER (WHERE n_orders > 0) b, sum(revenue_usd) r
                   FROM analytics.user_daily WHERE activity_date IN (SELECT d FROM _aff_dates) GROUP BY 1) a
               ON a.activity_date = d.d
        LEFT JOIN (SELECT signup_date, count(*) nu FROM core.users
                   WHERE signup_date IN (SELECT d FROM _aff_dates) GROUP BY 1) n ON n.signup_date = d.d""")

    # 8d. orders (order_id is the business key; double-fired purchases were already collapsed)
    _exec(conn, """
        INSERT INTO core.orders (order_id, event_id, user_id, ordered_at, order_date, revenue_usd, n_items)
        SELECT order_id, event_id, user_id, event_time, event_date, revenue_usd, (properties ->> 'n_items')::int
        FROM _ins WHERE event_name = 'purchase_completed' AND user_id IS NOT NULL
        ON CONFLICT (order_id) DO NOTHING""")

    # 8e. subscriptions (start and cancel may arrive in either order)
    _exec(conn, """
        INSERT INTO core.subscriptions AS s (subscription_id, user_id, plan, price_usd, billing_period, started_at)
        SELECT DISTINCT ON (properties ->> 'subscription_id') properties ->> 'subscription_id', user_id,
               properties ->> 'plan', (properties ->> 'price')::numeric, properties ->> 'billing_period', event_time
        FROM _ins WHERE event_name = 'subscription_started'
        ORDER BY properties ->> 'subscription_id', event_time
        ON CONFLICT (subscription_id) DO UPDATE SET plan = EXCLUDED.plan, price_usd = EXCLUDED.price_usd,
            billing_period = EXCLUDED.billing_period, started_at = EXCLUDED.started_at""")
    _exec(conn, """
        INSERT INTO core.subscriptions AS s (subscription_id, user_id, plan, cancelled_at)
        SELECT DISTINCT ON (properties ->> 'subscription_id') properties ->> 'subscription_id', user_id,
               properties ->> 'plan', event_time
        FROM _ins WHERE event_name = 'subscription_cancelled'
        ORDER BY properties ->> 'subscription_id', event_time
        ON CONFLICT (subscription_id) DO UPDATE SET
            cancelled_at = LEAST(COALESCE(s.cancelled_at, EXCLUDED.cancelled_at), EXCLUDED.cancelled_at)""")

    # 8f. experiment exposures (first exposure wins; conflicting variants are counted, not hidden)
    _exec(conn, """
        INSERT INTO exp.exposures AS x (experiment_id, unit_id, variant_key, first_exposure_at, n_exposures, n_variant_conflicts)
        SELECT experiment_id, user_id, (array_agg(variant ORDER BY event_time))[1], min(event_time), count(*),
               count(DISTINCT variant) - 1
        FROM (SELECT properties ->> 'experiment_id' AS experiment_id, user_id, properties ->> 'variant' AS variant, event_time
              FROM _ins WHERE event_name = 'experiment_exposure' AND user_id IS NOT NULL) z
        GROUP BY experiment_id, user_id
        ON CONFLICT (experiment_id, unit_id) DO UPDATE SET
            variant_key = CASE WHEN EXCLUDED.first_exposure_at < x.first_exposure_at THEN EXCLUDED.variant_key ELSE x.variant_key END,
            first_exposure_at = LEAST(x.first_exposure_at, EXCLUDED.first_exposure_at),
            n_exposures = x.n_exposures + EXCLUDED.n_exposures,
            n_variant_conflicts = x.n_variant_conflicts + EXCLUDED.n_variant_conflicts
                                  + CASE WHEN EXCLUDED.variant_key <> x.variant_key THEN 1 ELSE 0 END""")

    return _finish(conn, res, t0)


def _finish(conn: Connection, res: RunResult, t0: float) -> RunResult:
    res.duration_ms = (time.perf_counter() - t0) * 1000
    res.step_ms = {k: round(v, 1) for k, v in sorted((_STEP_TIMES or {}).items(), key=lambda kv: -kv[1])[:12]}
    _exec(conn, "UPDATE ops.pipeline_state SET watermark_seq = :w, updated_at = now() WHERE name = :n",
          {"w": res.to_seq, "n": PIPELINE})
    _exec(conn, """UPDATE ops.pipeline_runs SET finished_at = now(), n_raw = :n_raw, n_inserted = :n_inserted,
                   n_content_duplicates = :n_content_duplicates, n_rejected = :n_rejected, n_late = :n_late,
                   n_identity_stitched = :n_identity_stitched, n_affected_users = :n_affected_users,
                   n_affected_dates = :n_affected_dates, duration_ms = :duration_ms, status = 'success'
                   WHERE id = :run_id""", {k: v for k, v in res.as_dict().items() if k != "step_ms"})
    return res


# Secondary indexes on core.events. During a full replay they are dropped and rebuilt
# after the bulk insert: measured on 1.32M events, maintaining them row by row made the
# insert ~3x slower than insert + rebuild (see docs/BENCHMARKS.md). Unique constraints
# stay because ON CONFLICT deduplication depends on them.
CORE_EVENT_INDEXES = {
    "ix_core_events_actor_time": "CREATE INDEX ix_core_events_actor_time ON core.events (actor_id, event_time)",
    "ix_core_events_name_time": "CREATE INDEX ix_core_events_name_time ON core.events (event_name, event_time)",
    "ix_core_events_date": "CREATE INDEX ix_core_events_date ON core.events (event_date)",
    "ix_core_events_session": "CREATE INDEX ix_core_events_session ON core.events (session_id)",
    "ix_core_events_anon": "CREATE INDEX ix_core_events_anon ON core.events (anonymous_id) WHERE user_id IS NULL",
}


def replay(conn: Connection, defer_indexes: bool = True) -> RunResult:
    """Rebuild every derived table from the raw store."""
    _exec(conn, "SELECT pg_advisory_xact_lock(777)")
    _exec(conn, """TRUNCATE core.events, core.identity_map, core.rejected_events, core.users, core.sessions,
                   core.orders, core.subscriptions, analytics.user_daily, analytics.daily_metrics, exp.exposures""")
    _exec(conn, "UPDATE ops.pipeline_state SET watermark_seq = 0 WHERE name = :n", {"n": PIPELINE})
    if defer_indexes:
        for name in CORE_EVENT_INDEXES:
            _exec(conn, f"DROP INDEX IF EXISTS core.{name}")
    res = run_pipeline(conn, mode="replay", _after_insert=_rebuild_indexes if defer_indexes else None)
    _exec(conn, "ANALYZE core.events")
    return res


def _rebuild_indexes(conn: Connection) -> None:
    for name, ddl in CORE_EVENT_INDEXES.items():
        _exec(conn, f"DROP INDEX IF EXISTS core.{name}")
        _exec(conn, ddl)


def pipeline_status(conn: Connection) -> dict[str, Any]:
    row = conn.execute(text("""
        SELECT s.watermark_seq, s.updated_at, (SELECT COALESCE(max(seq), 0) FROM raw.events) AS max_seq,
               (SELECT count(*) FROM raw.events r WHERE r.seq > s.watermark_seq) AS pending
        FROM ops.pipeline_state s WHERE name = :n"""), {"n": PIPELINE}).mappings().one()
    runs = conn.execute(text("SELECT * FROM ops.pipeline_runs ORDER BY id DESC LIMIT 20")).mappings().all()
    return {"watermark_seq": row["watermark_seq"], "max_raw_seq": row["max_seq"],
            # counted, not max_seq - watermark: idempotent inserts that hit ON CONFLICT still consume sequence values
            "pending_events": row["pending"], "watermark_updated_at": row["updated_at"],
            "recent_runs": [dict(r) for r in runs]}
