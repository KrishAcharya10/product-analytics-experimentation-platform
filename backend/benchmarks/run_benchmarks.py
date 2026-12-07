"""Reproducible performance benchmarks. Every number in docs/BENCHMARKS.md comes from a run of this script.

    python -m benchmarks.run_benchmarks [--bench-users 5000] [--skip-api] [--skip-ingest]

Ingestion, transformation and API benchmarks use a scratch database (pa_bench, recreated each run).
Analytical query benchmarks run against the seeded main database (PA_DATABASE_URL, default pa) so they
reflect the realistic 20k-user dataset. Results: reports/benchmarks.json and docs/BENCHMARKS.md.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
import psutil
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.db import connect, reset_database
from datagen.generator import EventGenerator, GeneratorConfig

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent  # repository root (docs/ exists only in a source checkout)
REPORT = BACKEND / "reports" / "benchmarks.json"
DOC = ROOT / "docs" / "BENCHMARKS.md"
MAIN_URL = get_settings().database_url
BENCH_URL = str(make_url(MAIN_URL).set(database="pa_bench"))


def pctl(xs: list[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summary_ms(xs: list[float]) -> dict[str, float]:
    return {"n": len(xs), "p50_ms": pctl(xs, 0.5), "p95_ms": pctl(xs, 0.95), "p99_ms": pctl(xs, 0.99),
            "mean_ms": statistics.fmean(xs), "max_ms": max(xs)}


def timed(fn: Callable[[], Any]) -> tuple[float, Any]:
    t0 = time.perf_counter()
    out = fn()
    return (time.perf_counter() - t0) * 1000, out


def ensure_bench_db() -> None:
    import psycopg2
    u = make_url(MAIN_URL)
    con = psycopg2.connect(host=u.host, port=u.port, user=u.username, password=u.password, dbname="postgres")
    con.autocommit = True
    with con.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = 'pa_bench'")
        if not cur.fetchone():
            cur.execute("CREATE DATABASE pa_bench")
    con.close()


def environment() -> dict[str, Any]:
    with connect(MAIN_URL) as conn:
        pg = conn.execute(text("SHOW server_version")).scalar()
        settings = {k: conn.execute(text(f"SHOW {k}")).scalar() for k in ("shared_buffers", "work_mem", "effective_cache_size")}
    return {"python": platform.python_version(), "os": f"{platform.system()} {platform.release()}",
            "cpu": platform.processor(), "logical_cpus": psutil.cpu_count(), "physical_cpus": psutil.cpu_count(logical=False),
            "ram_gb": round(psutil.virtual_memory().total / 2**30, 1), "postgres": pg, "postgres_settings": settings,
            "note": "single machine: client, API and PostgreSQL share the same CPU"}


def generate(n_users: int, seed: int, start: date | None = None, end: date | None = None):
    cfg = GeneratorConfig(n_users=n_users, seed=seed)
    if start:
        cfg.start = start
    if end:
        cfg.end = end
    return list(EventGenerator(cfg).generate())


# ---------------------------------------------------------------- 1. validation (CPU only)
def bench_validation(events) -> dict[str, Any]:
    from app.ingestion.validation import validate_event
    s = get_settings()
    now = datetime(2026, 11, 1, tzinfo=timezone.utc)
    sample = [e.payload for e in events[:50_000]]
    t0 = time.perf_counter()
    invalid = 0
    for p in sample:
        r = validate_event(p, now=now, max_future_skew_s=s.max_future_skew_s, max_event_age_days=s.max_event_age_days,
                           late_threshold_s=s.late_threshold_s)
        invalid += type(r).__name__ == "InvalidEvent"
    dt = time.perf_counter() - t0
    return {"events": len(sample), "seconds": dt, "events_per_s": len(sample) / dt, "invalid": invalid}


# ---------------------------------------------------------------- 2. bulk ingestion + 3. transformation
def bench_bulk_and_transform(events, chunk: int = 50_000) -> dict[str, Any]:
    from app.ingestion.service import bulk_ingest
    from app.pipeline.transform import replay, run_pipeline
    reset_database(BENCH_URL)
    events = sorted(events, key=lambda e: e.received_at)
    out: dict[str, Any] = {"events": len(events)}
    t0 = time.perf_counter()
    for i in range(0, len(events), chunk):
        part = events[i:i + chunk]
        with connect(BENCH_URL) as conn:
            bulk_ingest(conn, [e.payload for e in part], [e.received_at for e in part])
    dt = time.perf_counter() - t0
    out["bulk_ingest"] = {"seconds": dt, "events_per_s": len(events) / dt, "chunk": chunk}

    with connect(BENCH_URL) as conn:
        ms, r = timed(lambda: run_pipeline(conn))
    out["transform_initial"] = {"ms": ms, "raw_events": r.n_raw, "events_per_s": r.n_raw / (ms / 1000), "steps_ms": r.step_ms}

    # Late / incremental batch: a small set of new events (some backdated) after the initial run.
    late = generate(60, seed=99, start=date(2026, 9, 1), end=date(2026, 10, 31))
    with connect(BENCH_URL) as conn:
        bulk_ingest(conn, [e.payload for e in late], [datetime.now(timezone.utc)] * len(late))
    with connect(BENCH_URL) as conn:
        ms, r = timed(lambda: run_pipeline(conn))
    out["transform_incremental_small_batch"] = {"ms": ms, "raw_events": r.n_raw, "late_events": r.n_late,
                                                "affected_users": r.n_affected_users, "affected_dates": r.n_affected_dates,
                                                "steps_ms": r.step_ms}
    with connect(BENCH_URL) as conn:
        ms_noop, _ = timed(lambda: run_pipeline(conn))
    out["transform_noop_ms"] = ms_noop

    with connect(BENCH_URL) as conn:
        ms_keep, r = timed(lambda: replay(conn, defer_indexes=False))
    with connect(BENCH_URL) as conn:
        ms_defer, r2 = timed(lambda: replay(conn, defer_indexes=True))
    out["replay_indexes_kept"] = {"ms": ms_keep, "raw_events": r.n_raw}
    out["replay_indexes_deferred"] = {"ms": ms_defer, "raw_events": r2.n_raw, "steps_ms": r2.step_ms}
    return out


# ---------------------------------------------------------------- 4. HTTP API
def start_api(port: int) -> subprocess.Popen:
    env = {**os.environ, "PA_DATABASE_URL": BENCH_URL, "PA_RATE_LIMIT_ENABLED": "false"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
                            cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for _ in range(120):
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    proc.kill()
    raise RuntimeError("API did not start: " + proc.stderr.read().decode(errors="replace")[-2000:])


def bench_api(events, port: int = 8011) -> dict[str, Any]:
    payloads = [e.payload for e in events]
    for p in payloads:                      # fresh ids so nothing is a duplicate of the bulk-loaded data
        p["event_id"] = str(uuid.uuid4())
    proc = start_api(port)
    base = f"http://127.0.0.1:{port}"
    out: dict[str, Any] = {}
    try:
        with httpx.Client(base_url=base, timeout=60) as c:
            for p in payloads[:50]:  # warm-up
                c.post("/v1/events", json=p)
            lat = []
            for p in payloads[50:1050]:
                ms, r = timed(lambda: c.post("/v1/events", json=p))
                lat.append(ms)
            out["single_event_sequential"] = {**summary_ms(lat), "events_per_s": len(lat) / (sum(lat) / 1000)}

            for size in (100, 500, 1000):
                pool = payloads[1050:]
                batches = [pool[i:i + size] for i in range(0, min(len(pool), 40 * size), size)]
                for b in batches:
                    for p in b:
                        p["event_id"] = str(uuid.uuid4())
                lat = []
                t0 = time.perf_counter()
                for b in batches:
                    ms, r = timed(lambda: c.post("/v1/events/batch", json={"events": b}))
                    assert r.status_code == 202, r.text
                    lat.append(ms)
                dt = time.perf_counter() - t0
                out[f"batch_{size}_sequential"] = {**summary_ms(lat), "events_per_s": sum(len(b) for b in batches) / dt}

        # Concurrent batch clients.
        size, workers = 500, 8
        pool = payloads[1050:]
        batches = [pool[i:i + size] for i in range(0, min(len(pool), 80 * size), size)]
        for b in batches:
            for p in b:
                p["event_id"] = str(uuid.uuid4())

        def send(b):
            with httpx.Client(base_url=base, timeout=120) as cc:
                ms, r = timed(lambda: cc.post("/v1/events/batch", json={"events": b}))
                return ms, r.status_code
        t0 = time.perf_counter()
        with ThreadPoolExecutor(workers) as ex:
            res = list(ex.map(send, batches))
        dt = time.perf_counter() - t0
        out[f"batch_{size}_concurrent_{workers}_clients"] = {**summary_ms([m for m, _ in res]), "events_per_s": sum(len(b) for b in batches) / dt,
                                                             "non_202": sum(s != 202 for _, s in res)}

        # Duplicate handling: resend the same batch.
        b = batches[0]
        with httpx.Client(base_url=base, timeout=60) as c:
            ms, r = timed(lambda: c.post("/v1/events/batch", json={"events": b}))
            out["duplicate_batch_resend"] = {"ms": ms, "result": {k: r.json()[k] for k in ("received", "accepted", "duplicates", "invalid")}}
            # On Windows a venv python.exe is a launcher that starts the real interpreter as a child: sum the tree.
            p = psutil.Process(proc.pid)
            out["api_process_rss_mb"] = sum(x.memory_info().rss for x in [p, *p.children(recursive=True)]) / 2**20
    finally:
        proc.terminate()
        proc.wait(10)
    return out


# ---------------------------------------------------------------- 5. analytical queries on the seeded dataset
def bench_queries(reps: int = 5) -> dict[str, Any]:
    from app.analytics import activity, cohorts, features, funnels, overview, revenue, segmentation
    from app.analytics.common import Filters
    from app.experiments.analysis import analyze_experiment
    with connect(MAIN_URL) as conn:
        end = conn.execute(text("SELECT max(event_date) FROM core.events")).scalar()
        n_events = conn.execute(text("SELECT count(*) FROM core.events")).scalar()
        n_users = conn.execute(text("SELECT count(*) FROM core.users")).scalar()
        exps = [r[0] for r in conn.execute(text("SELECT experiment_id FROM exp.experiments WHERE status <> 'draft' ORDER BY 1"))]
    f90 = Filters(start=date.fromordinal(end.toordinal() - 89), end=end)
    fseg = Filters(start=f90.start, end=end, channel=["paid_search"], device=["mobile"])
    funnel_req = funnels.FunnelRequest(steps=funnels.DEFAULT_FUNNEL, window_days=7, breakdown="channel", compare_previous=True, filters=f90)
    cases: dict[str, Callable] = {
        "overview (90d, vs previous period)": lambda c: overview.overview(c, f90),
        "activity: DAU/WAU/MAU + growth accounting (90d)": lambda c: activity.activity(c, f90),
        "activity with channel + device filter": lambda c: activity.activity(c, fseg),
        "funnel 5 steps, breakdown + comparison": lambda c: funnels.run_funnel(c, funnel_req),
        "weekly acquisition cohorts, 12 periods": lambda c: cohorts.retention(c, cohorts.CohortRequest(filters=f90)),
        "revenue + LTV + MRR": lambda c: revenue.revenue(c, f90),
        "RFM segmentation": lambda c: segmentation.rfm(c, f90),
        "engagement + lifecycle + behavioural": lambda c: segmentation.engagement_and_lifecycle(c, f90),
        "feature adoption": lambda c: features.feature_adoption(c, f90),
        "k-means (selection on sample + full fit)": lambda c: segmentation.kmeans_segments(c, f90),
    }
    for e in exps:
        cases[f"experiment analysis: {e}"] = (lambda eid: (lambda c: analyze_experiment(c, eid, persist=False)))(e)
    out: dict[str, Any] = {"dataset": {"core_events": n_events, "users": n_users}, "reps": reps, "queries": {}}
    for name, fn in cases.items():
        times = []
        for i in range(reps + 1):  # first run reported separately as "cold" (planner + buffer cache warm-up)
            with connect(MAIN_URL) as conn:
                ms, _ = timed(lambda: fn(conn))
            times.append(ms)
            if name.startswith("k-means") and i >= 2:
                break
        out["queries"][name] = {"first_ms": times[0], "p50_ms": pctl(times[1:], 0.5), "max_ms": max(times[1:])}
        print(f"  {name}: first {times[0]:.0f} ms, median {pctl(times[1:], 0.5):.0f} ms", flush=True)
    return out


def storage() -> dict[str, Any]:
    with connect(MAIN_URL) as conn:
        rows = conn.execute(text("""
            SELECT n.nspname || '.' || c.relname AS rel, c.reltuples::bigint AS approx_rows,
                   pg_total_relation_size(c.oid) AS total_bytes, pg_indexes_size(c.oid) AS index_bytes
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'r' AND n.nspname IN ('raw', 'core', 'analytics', 'exp', 'ops')
            ORDER BY pg_total_relation_size(c.oid) DESC LIMIT 12""")).mappings().all()
        db = conn.execute(text("SELECT pg_database_size(current_database())")).scalar()
    return {"database_bytes": db, "tables": [dict(r) for r in rows]}


# ---------------------------------------------------------------- report
STEP_LABELS = [("INSERT INTO core.events", "insert into core.events (dedup + secondary index maintenance)"),
               ("_staged", "normalise: canonical values, upcast, FX, dedup keys, business rules"),
               ("analytics.user_daily", "recompute analytics.user_daily"), ("core.sessions", "rebuild core.sessions"),
               ("UPDATE core.users", "update users first/last seen + imputation"), ("INSERT INTO core.users", "upsert users"),
               ("_new", "read increment from raw.events"), ("_aff_pairs", "find affected (user, date) pairs"),
               ("_aff_sessions", "find affected sessions"), ("exp.exposures", "upsert experiment exposures"),
               ("core.orders", "upsert orders"), ("daily_metrics", "recompute daily_metrics"),
               ("CREATE INDEX", "rebuild secondary indexes"), ("ANALYZE", "ANALYZE")]


def step_label(sql: str) -> str:
    for key, label in STEP_LABELS:
        if key in sql:
            return label
    return sql[:60]


def mb(b: float) -> str:
    return f"{b / 2**20:,.0f} MB"


def render(r: dict[str, Any]) -> str:
    L: list[str] = []
    w = L.append
    env = r["environment"]
    w("# Benchmarks\n")
    w(f"> Generated by `python -m benchmarks.run_benchmarks` on {r['generated_at']}. Do not edit by hand — rerun the script.\n")
    w("## Environment\n")
    w(f"- {env['os']}, {env['cpu']}, {env['physical_cpus']} cores / {env['logical_cpus']} threads, {env['ram_gb']} GB RAM")
    w(f"- PostgreSQL {env['postgres']} ({', '.join(f'{k}={v}' for k, v in env['postgres_settings'].items())}), Python {env['python']}")
    w(f"- {env['note']}; numbers are indicative of relative cost, not of a production deployment.\n")

    if "validation" in r:
        v = r["validation"]
        w("## Event validation (CPU only)\n")
        w(f"`validate_event` over {v['events']:,} generated events: **{v['events_per_s']:,.0f} events/s** on one core "
          f"({v['invalid']:,} rejected by design: the generator injects invalid events).\n")
    if "ingest_transform" in r:
        it = r["ingest_transform"]
        w("## Bulk ingestion and transformation\n")
        w(f"Scratch database, {r['bench_users']:,} synthetic users → {it['events']:,} raw events.\n")
        w("| Operation | Time | Throughput | Notes |")
        w("|---|---:|---:|---|")
        b = it["bulk_ingest"]
        w(f"| Bulk ingest (validate + COPY + idempotent insert) | {b['seconds']:.1f} s | {b['events_per_s']:,.0f} events/s | chunks of {b['chunk']:,} |")
        t = it["transform_initial"]
        w(f"| Initial transform raw → core → analytics | {t['ms'] / 1000:.1f} s | {t['events_per_s']:,.0f} events/s | incremental mode from watermark 0 |")
        s = it["transform_incremental_small_batch"]
        w(f"| Incremental run after a small late batch | {s['ms']:.0f} ms | — | {s['raw_events']:,} new events, {s['late_events']:,} late, "
          f"{s['affected_users']:,} users × {s['affected_dates']:,} dates recomputed |")
        w(f"| Incremental run with nothing new | {it['transform_noop_ms']:.0f} ms | — | watermark check only |")
        k, d = it["replay_indexes_kept"], it["replay_indexes_deferred"]
        w(f"| Full replay, secondary indexes kept | {k['ms'] / 1000:.1f} s | {k['raw_events'] / (k['ms'] / 1000):,.0f} events/s | |")
        w(f"| Full replay, indexes dropped and rebuilt | {d['ms'] / 1000:.1f} s | {d['raw_events'] / (d['ms'] / 1000):,.0f} events/s | "
          f"{(1 - d['ms'] / k['ms']):.0%} faster |")
        w("\nSlowest transformation steps (initial run):\n")
        w("| Step | ms |")
        w("|---|---:|")
        for step, ms in sorted(t["steps_ms"].items(), key=lambda x: -x[1])[:8]:
            w(f"| {step_label(step)} | {ms:,.0f} |")
        w("")
    if "api" in r:
        a = r["api"]
        w("## Ingestion API (HTTP, uvicorn single worker)\n")
        w("| Scenario | p50 | p95 | p99 | Throughput |")
        w("|---|---:|---:|---:|---:|")
        for k, v in a.items():
            if isinstance(v, dict) and "p50_ms" in v:
                w(f"| {k.replace('_', ' ')} | {v['p50_ms']:.1f} ms | {v['p95_ms']:.1f} ms | {v['p99_ms']:.1f} ms | {v['events_per_s']:,.0f} events/s |")
        d = a["duplicate_batch_resend"]
        w(f"\nResending an already-accepted batch of {d['result']['received']} events: {d['result']['accepted']} accepted, "
          f"{d['result']['duplicates']} duplicates, {d['result'].get('invalid', 0)} invalid (rejected again by validation), {d['ms']:.0f} ms (idempotency via `ON CONFLICT (event_id) DO NOTHING`). "
          f"API process RSS after the run: {a['api_process_rss_mb']:.0f} MB.\n")
    if "queries" in r:
        q = r["queries"]
        w("## Analytical queries (seeded dataset)\n")
        w(f"{q['dataset']['core_events']:,} clean events, {q['dataset']['users']:,} users. Direct calls to the analytics "
          f"functions (SQL + pandas), excluding HTTP and the API result cache. First = first call in a fresh process; "
          f"median over {q['reps']} further runs.\n")
        w("| Query | First | Median | Max |")
        w("|---|---:|---:|---:|")
        for k, v in q["queries"].items():
            w(f"| {k} | {v['first_ms']:,.0f} ms | {v['p50_ms']:,.0f} ms | {v['max_ms']:,.0f} ms |")
        w("\nThe API caches results keyed on the pipeline watermark, so a repeated dashboard request costs a dictionary "
          "lookup until new data is transformed.\n")
    if "storage" in r:
        s = r["storage"]
        w("## Storage (seeded dataset)\n")
        w(f"Database size: **{mb(s['database_bytes'])}**.\n")
        w("| Table | Rows (approx.) | Total | of which indexes |")
        w("|---|---:|---:|---:|")
        for t in s["tables"]:
            rows_txt = f"{t['approx_rows']:,}" if t['approx_rows'] >= 0 else "—"
            w(f"| {t['rel']} | {rows_txt} | {mb(t['total_bytes'])} | {mb(t['index_bytes'])} |")
        w("")
    w("## Reading these numbers\n")
    w("- Client, API and database run on one laptop, so the HTTP numbers include contention between them.")
    w("- The raw store keeps every payload as JSONB; most of the storage cost is raw + core events and their indexes.")
    w("- Analytical queries were measured on the 90-day dashboard default; longer ranges scan proportionally more "
      "`user_daily` / `core.events` rows (scaling across range sizes was not benchmarked).")
    w("- The slowest queries (funnel with breakdown and comparison, rolling WAU/MAU, experiment analysis, k-means) are "
      "the ones that read event-level data or fit models; all are cached per watermark by the API.")
    w("- Scaling paths (not implemented): partition `raw.events`/`core.events` by month, move aggregates to "
      "materialised rollups per (date, dimension), or move the analytical layer to a columnar store.")
    return "\n".join(L) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench-users", type=int, default=5000)
    ap.add_argument("--skip-api", action="store_true")
    ap.add_argument("--skip-ingest", action="store_true")
    ap.add_argument("--skip-queries", action="store_true")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--merge", action="store_true", help="update sections in the existing report instead of replacing it")
    ap.add_argument("--render-only", action="store_true", help="re-render the markdown from the existing JSON")
    a = ap.parse_args()
    if a.render_only:
        DOC.write_text(render(json.loads(REPORT.read_text(encoding="utf-8"))), encoding="utf-8")
        print(f"wrote {DOC}")
        return
    ensure_bench_db()
    r: dict[str, Any] = json.loads(REPORT.read_text(encoding="utf-8")) if a.merge and REPORT.exists() else {}
    r.update({"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "environment": environment(),
              "bench_users": a.bench_users})
    if not a.skip_ingest:
        print("generating events ...", flush=True)
        gen_ms, events = timed(lambda: generate(a.bench_users, seed=7))
        r["generation"] = {"events": len(events), "seconds": gen_ms / 1000}
        print("validation ...", flush=True)
        r["validation"] = bench_validation(events)
        print("bulk ingest + transform ...", flush=True)
        r["ingest_transform"] = bench_bulk_and_transform(events)
    if not a.skip_api:
        print("API ...", flush=True)
        r["api"] = bench_api(generate(1500, seed=11))
    if not a.skip_queries:
        print("analytical queries ...", flush=True)
        r["queries"] = bench_queries(a.reps)
    r["storage"] = storage()
    r["benchmark_process_peak_rss_mb"] = psutil.Process().memory_info().rss / 2**20
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(r, indent=1, default=str), encoding="utf-8")
    if DOC.parent.is_dir():
        DOC.write_text(render(r), encoding="utf-8")
    print(f"wrote {REPORT} and {DOC}")


if __name__ == "__main__":
    main()
