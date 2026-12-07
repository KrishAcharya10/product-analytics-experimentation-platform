"""Data-quality checks. Each check returns pass / warn / fail with an observed value
and threshold, and every run is persisted to ops.dq_results for trend monitoring.
Thresholds are documented in docs/DATA_QUALITY.md."""
from __future__ import annotations

import json
from typing import Any, Callable

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.analytics.common import clean, frame

Check = dict[str, Any]


def _status(value: float | None, warn: float, fail: float) -> str:
    if value is None:
        return "pass"
    return "fail" if value > fail else ("warn" if value > warn else "pass")


def _scalar(conn: Connection, sql: str, params: dict | None = None) -> Any:
    return conn.execute(text(sql), params or {}).scalar()


def check_invalid_rate(conn: Connection) -> Check:
    r = conn.execute(text("SELECT COALESCE(sum(n_received), 0), COALESCE(sum(n_invalid), 0) FROM raw.ingest_batches")).one()
    rate = r[1] / r[0] if r[0] else None
    top = frame(conn, """SELECT code, count(*) n FROM raw.invalid_events, unnest(error_codes) code
                         GROUP BY 1 ORDER BY 2 DESC LIMIT 10""").to_dict("records")
    return {"check_name": "invalid_event_rate", "status": _status(rate, 0.005, 0.02), "observed": rate,
            "threshold": 0.005, "details": {"received": r[0], "invalid": r[1], "top_error_codes": top}}


def check_duplicate_rate(conn: Connection) -> Check:
    r = conn.execute(text("SELECT COALESCE(sum(n_received), 0), COALESCE(sum(n_duplicate), 0) FROM raw.ingest_batches")).one()
    content = conn.execute(text("SELECT COALESCE(sum(n_raw), 0), COALESCE(sum(n_content_duplicates), 0) FROM ops.pipeline_runs"
                                " WHERE status = 'success'")).one()
    rate = r[1] / r[0] if r[0] else None
    return {"check_name": "duplicate_event_rate", "status": _status(rate, 0.02, 0.05), "observed": rate, "threshold": 0.02,
            "details": {"event_id_duplicates": r[1], "content_duplicates_removed_in_transform": content[1],
                        "content_duplicate_rate": content[1] / content[0] if content[0] else None}}


def check_late_events(conn: Connection) -> Check:
    r = conn.execute(text("""
        SELECT avg(is_late::int),
               percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM received_at - event_time)),
               percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM received_at - event_time)),
               percentile_cont(0.99) WITHIN GROUP (ORDER BY extract(epoch FROM received_at - event_time)),
               max(extract(epoch FROM received_at - event_time))
        FROM raw.events""")).one()
    return {"check_name": "late_arriving_events", "status": _status(r[0], 0.05, 0.15), "observed": r[0], "threshold": 0.05,
            "details": {"lag_p50_s": r[1], "lag_p95_s": r[2], "lag_p99_s": r[3], "lag_max_s": r[4],
                        "handling": "late events are processed in ingestion order; affected user-days and sessions are rebuilt"}}


def check_missing_context(conn: Connection) -> Check:
    r = conn.execute(text("""
        SELECT avg((context ->> 'device_type' IS NULL)::int), avg((context ->> 'region' IS NULL)::int),
               avg((context ->> 'app_version' IS NULL)::int) FROM raw.events""")).one()
    worst = max(x or 0 for x in r)
    return {"check_name": "missing_context_fields", "status": _status(worst, 0.05, 0.2), "observed": worst, "threshold": 0.05,
            "details": {"device_type": r[0], "region": r[1], "app_version": r[2],
                        "handling": "missing device/region → 'unknown' at event level; user-level value imputed from the user's most common value"}}


def check_missing_properties(conn: Connection) -> Check:
    from app.ingestion.validation import load_registry
    reg = load_registry()
    rows = []
    for ev, spec in reg["events"].items():
        for ver, vs in spec["versions"].items():
            for prop in vs["optional"]:
                rows.append((ev, int(ver), prop))
    # One pass over raw.events: totals per (event, version) and key presence counts.
    totals = {(r[0], r[1]): r[2] for r in conn.execute(text(
        "SELECT event_name, schema_version, count(*) FROM raw.events GROUP BY 1, 2"))}
    present = {(r[0], r[1], r[2]): r[3] for r in conn.execute(text(
        "SELECT event_name, schema_version, k, count(*) FROM raw.events, jsonb_object_keys(properties) k GROUP BY 1, 2, 3"))}
    out = []
    for ev, ver, prop in rows:
        n = totals.get((ev, ver), 0)
        if n:
            out.append({"event_name": ev, "schema_version": ver, "property": prop, "events": n,
                        "missing_rate": 1 - present.get((ev, ver, prop), 0) / n})
    out.sort(key=lambda x: -x["missing_rate"])
    # Optional properties are allowed to be absent; this check only reports, it never fails.
    return {"check_name": "optional_property_coverage", "status": "pass", "observed": None, "threshold": None,
            "details": {"properties": out}}


def check_volume_anomalies(conn: Connection) -> Check:
    """Robust anomaly detection on daily event counts per event_name and device:
    z = (count − rolling 28-day median) / (1.4826 · rolling MAD); |z| > 4 is flagged.
    The first 28 days of data are used only as history."""
    df = frame(conn, """SELECT event_date AS d, event_name, device_type, count(*) n FROM core.events
                        WHERE user_id IS NOT NULL AND event_name <> 'experiment_exposure'  -- volume follows experiment schedules
                        GROUP BY 1, 2, 3""")
    anomalies = []
    if not df.empty:
        df["d"] = pd.to_datetime(df["d"])
        for (ev, dev), g in df.groupby(["event_name", "device_type"]):
            s = g.set_index("d")["n"].asfreq("D", fill_value=0).astype(float)
            if len(s) < 42 or s.median() < 20:
                continue
            med = s.shift(1).rolling(28, min_periods=28).median()
            mad = (s.shift(1) - med).abs().rolling(28, min_periods=28).median()
            z = (s - med) / (1.4826 * mad.replace(0, np.nan))
            # The final two days are incomplete for late-arriving data; skip them.
            z = z.iloc[:-2]
            for d, zv in z[z.abs() > 4].items():
                anomalies.append({"date": d.date().isoformat(), "event_name": ev, "device_type": dev,
                                  "count": int(s[d]), "expected": float(med[d]), "robust_z": float(zv)})
    anomalies.sort(key=lambda a: a["robust_z"])
    drops = [a for a in anomalies if a["robust_z"] < 0]
    return {"check_name": "event_volume_anomalies", "status": "warn" if drops else "pass", "observed": len(drops),
            "threshold": 0, "details": {"anomalies": anomalies[:50], "method": "rolling 28-day median/MAD, |robust z| > 4"}}


def check_funnel_integrity(conn: Connection) -> Check:
    r = conn.execute(text("""
        SELECT count(*), count(*) FILTER (WHERE NOT EXISTS (
            SELECT 1 FROM core.events c WHERE c.session_id = p.session_id AND c.event_name = 'checkout_started'
              AND c.event_time <= p.event_time))
        FROM core.events p WHERE p.event_name = 'purchase_completed'""")).one()
    rate = r[1] / r[0] if r[0] else None
    return {"check_name": "purchase_without_checkout", "status": _status(rate, 0.01, 0.05), "observed": rate, "threshold": 0.01,
            "details": {"purchases": r[0], "without_checkout_in_session": r[1],
                        "interpretation": "purchases whose checkout_started was not tracked (instrumentation gap or invalid event)"}}


def check_inferred_users(conn: Connection) -> Check:
    r = conn.execute(text("SELECT count(*), count(*) FILTER (WHERE signup_source = 'inferred') FROM core.users")).one()
    rate = r[1] / r[0] if r[0] else None
    return {"check_name": "users_missing_signup_event", "status": _status(rate, 0.01, 0.05), "observed": rate, "threshold": 0.01,
            "details": {"users": r[0], "inferred": r[1], "handling": "user created from first activity with channel 'unknown'"}}


def check_identity_resolution(conn: Connection) -> Check:
    r = conn.execute(text("SELECT count(*), count(*) FILTER (WHERE user_id IS NULL) FROM core.events")).one()
    anon_actors = _scalar(conn, "SELECT count(DISTINCT actor_id) FROM core.events WHERE user_id IS NULL")
    return {"check_name": "anonymous_event_share", "status": "pass", "observed": r[1] / r[0] if r[0] else None, "threshold": None,
            "details": {"anonymous_events": r[1], "anonymous_actors": anon_actors,
                        "note": "anonymous visitors who never signed up; signed-up visitors are stitched retroactively"}}


def check_freshness(conn: Connection) -> Check:
    r = conn.execute(text("""SELECT (SELECT COALESCE(max(seq), 0) FROM raw.events) - watermark_seq, updated_at
                             FROM ops.pipeline_state WHERE name = 'core_transform'""")).one()
    return {"check_name": "pipeline_backlog", "status": _status(r[0], 10_000, 100_000), "observed": r[0], "threshold": 10_000,
            "details": {"pending_raw_events": r[0], "watermark_updated_at": str(r[1])}}


def check_rejections(conn: Connection) -> Check:
    total = _scalar(conn, "SELECT count(*) FROM core.events") or 0
    rej = frame(conn, "SELECT reason, count(*) n FROM core.rejected_events GROUP BY 1 ORDER BY 2 DESC").to_dict("records")
    n = sum(r["n"] for r in rej)
    rate = n / (total + n) if (total + n) else None
    return {"check_name": "business_rule_rejections", "status": _status(rate, 0.001, 0.01), "observed": rate, "threshold": 0.001,
            "details": {"rejected": n, "by_reason": rej}}


def check_pii(conn: Connection) -> Check:
    n = _scalar(conn, "SELECT COALESCE(sum(n_pii_stripped), 0) FROM raw.ingest_batches")
    return {"check_name": "pii_fields_stripped", "status": "warn" if n else "pass", "observed": n, "threshold": 0,
            "details": {"note": "fields matching the PII deny-list were dropped at ingestion and never stored; "
                                "a non-zero count means a client is sending data it should not"}}


def check_exposure_conflicts(conn: Connection) -> Check:
    df = frame(conn, """SELECT experiment_id, count(*) units, count(*) FILTER (WHERE n_variant_conflicts > 0) conflicts
                        FROM exp.exposures GROUP BY 1""")
    worst = float((df["conflicts"] / df["units"]).max()) if len(df) else None
    return {"check_name": "experiment_exposure_conflicts", "status": _status(worst, 0.001, 0.01), "observed": worst,
            "threshold": 0.001, "details": {"experiments": df.to_dict("records")}}


CHECKS: list[Callable[[Connection], Check]] = [
    check_invalid_rate, check_duplicate_rate, check_late_events, check_missing_context, check_missing_properties,
    check_volume_anomalies, check_funnel_integrity, check_inferred_users, check_identity_resolution, check_freshness,
    check_rejections, check_pii, check_exposure_conflicts,
]


def run_checks(conn: Connection, persist: bool = True) -> list[Check]:
    results = [clean(c(conn)) for c in CHECKS]
    if persist:
        for r in results:
            conn.execute(text("INSERT INTO ops.dq_results (check_name, status, observed, threshold, details)"
                              " VALUES (:n, :s, :o, :t, CAST(:d AS jsonb))"),
                         {"n": r["check_name"], "s": r["status"], "o": r["observed"], "t": r["threshold"],
                          "d": json.dumps(r["details"], default=str)})
    return results


def ingestion_health(conn: Connection) -> dict[str, Any]:
    """Time series for the ingestion-health dashboard (by received date)."""
    daily = frame(conn, """
        SELECT (received_at AT TIME ZONE 'UTC')::date AS date, sum(n_received) received, sum(n_accepted) accepted,
               sum(n_duplicate) duplicates, sum(n_invalid) invalid, sum(n_late) late, count(*) batches,
               avg(latency_ms) avg_batch_latency_ms
        FROM raw.ingest_batches GROUP BY 1 ORDER BY 1""")
    by_event = frame(conn, """SELECT event_name, schema_version, count(*) events, avg(is_late::int) late_rate
                              FROM raw.events GROUP BY 1, 2 ORDER BY 3 DESC""")
    sources = frame(conn, "SELECT source, sum(n_received) received, sum(n_accepted) accepted, sum(n_invalid) invalid,"
                          " count(*) batches FROM raw.ingest_batches GROUP BY 1")
    lag = frame(conn, """
        SELECT CASE WHEN l < 10 THEN '<10s' WHEN l < 60 THEN '10s–1m' WHEN l < 3600 THEN '1m–1h'
                    WHEN l < 21600 THEN '1h–6h' WHEN l < 86400 THEN '6h–1d' ELSE '>1d' END AS bucket,
               min(l) AS lo, count(*) AS events
        FROM (SELECT extract(epoch FROM received_at - event_time) l FROM raw.events) x GROUP BY 1 ORDER BY 2""")
    invalid_recent = frame(conn, """SELECT received_at, event_id, event_name, error_codes FROM raw.invalid_events
                                    ORDER BY id DESC LIMIT 25""")
    recent_api = frame(conn, """SELECT received_at, source, n_received, n_accepted, n_duplicate, n_invalid, latency_ms
                                FROM raw.ingest_batches WHERE source <> 'bulk_loader' ORDER BY received_at DESC LIMIT 25""")
    return clean({"daily": daily.to_dict("records"), "by_event": by_event.to_dict("records"),
                  "sources": sources.to_dict("records"), "lag_buckets": lag[["bucket", "events"]].to_dict("records"),
                  "recent_invalid": invalid_recent.to_dict("records"), "recent_api_batches": recent_api.to_dict("records")})


def latest_results(conn: Connection) -> list[dict[str, Any]]:
    return clean([dict(r) for r in conn.execute(text("""
        SELECT DISTINCT ON (check_name) check_name, status, observed, threshold, details, run_at
        FROM ops.dq_results ORDER BY check_name, run_at DESC""")).mappings()])
