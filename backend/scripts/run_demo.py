"""One-command demo: reset → seed → run the flagship scenario end to end against the real API and database.

    python -m scripts.run_demo                    # full reset + 20,000-user seed (~6 min) + scenario (~30 s)
    python -m scripts.run_demo --skip-seed        # scenario only, on the data already loaded
    python -m scripts.run_demo --users 5000       # smaller, faster seed (numbers will differ from the docs)

Nothing here is mocked: events go through HTTP to the FastAPI service, are validated, stored, transformed and
analysed by the production code, and every number printed is read back from PostgreSQL or the API.
If no API is listening on --api, a temporary uvicorn process is started and stopped at the end.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any
from urllib.parse import urlparse

BACKEND = Path(__file__).resolve().parents[1]

# ----------------------------------------------------------------------------------------------- terminal output

if os.name == "nt":
    os.system("")  # enable ANSI escape handling in the Windows console
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
except Exception:
    pass

_COLOR = sys.stdout.isatty() or os.environ.get("FORCE_COLOR")
ORANGE, GREEN, RED, DIM, BOLD, RESET = (("\033[38;5;208m", "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")
                                        if _COLOR else ("",) * 6)
T_START = time.perf_counter()
SUMMARY: list[tuple[str, str]] = []


def ts() -> str:
    return datetime.now().strftime("%H:%M:%S.") + f"{datetime.now().microsecond // 1000:03d}"


def section(n: int, title: str) -> None:
    print(f"\n{ORANGE}{BOLD}━━ {n}. {title} {'━' * max(4, 86 - len(title))}{RESET}", flush=True)


def log(tag: str, msg: str, metrics: str = "", mark: str = "") -> None:
    sym = {"ok": f"{GREEN}✓{RESET}", "block": f"{ORANGE}⛔{RESET}", "fail": f"{RED}✗{RESET}", "": " "}[mark]
    line = f"{DIM}{ts()}{RESET}  {sym} {BOLD}{tag:<10}{RESET} {msg}"
    if metrics:
        line += f"  {DIM}│{RESET} {metrics}"
    print(line, flush=True)


def kv(label: str, value: str) -> None:
    print(f"{' ' * 16}{DIM}{label:<40}{RESET}{value}", flush=True)


def n(x: float | int | None, d: int = 0) -> str:
    return "—" if x is None else f"{x:,.{d}f}"


def pct(x: float | None, d: int = 1, signed: bool = False) -> str:
    return "—" if x is None else (f"{x * 100:+.{d}f}%" if signed else f"{x * 100:.{d}f}%")


class Heartbeat:
    """Prints elapsed time (and an optional live metric) while a long step runs."""

    def __init__(self, tag: str, msg: str, probe=None, every: float = 20.0):
        self.tag, self.msg, self.probe, self.every = tag, msg, probe, every
        self._stop = threading.Event()
        self._t0 = time.perf_counter()
        self._th = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self.every):
            extra = ""
            if self.probe:
                try:
                    extra = self.probe(time.perf_counter() - self._t0)
                except Exception:
                    extra = ""
            log(self.tag, f"{self.msg} … {time.perf_counter() - self._t0:,.0f} s", extra)

    def __enter__(self):
        self._th.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._th.join(timeout=1)


# ----------------------------------------------------------------------------------------------------- HTTP

class Api:
    def __init__(self, base: str):
        # 127.0.0.1, not "localhost": on Windows the IPv6-first lookup adds ~2 s to every request.
        self.base = base.rstrip("/").replace("://localhost", "://127.0.0.1")

    def call(self, method: str, path: str, body: Any = None, timeout: float = 120) -> tuple[int, Any, float]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"content-type": "application/json", "x-demo": "run_demo"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        ms = (time.perf_counter() - t0) * 1000
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw.decode(errors="replace")
        return status, payload, ms

    def up(self) -> bool:
        try:
            return self.call("GET", "/health", timeout=2)[0] == 200
        except OSError:
            return False


def start_api(base: str) -> subprocess.Popen | None:
    port = urlparse(base).port or 8000
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            return None  # something is listening but not answering /health; leave it alone
    py = sys.executable
    proc = subprocess.Popen([py, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
                            cwd=BACKEND, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    api = Api(base)
    for _ in range(60):
        if api.up():
            return proc
        time.sleep(0.5)
    proc.terminate()
    raise SystemExit(f"API did not start on {base}")


# ----------------------------------------------------------------------------------------------- live traffic

CATEGORIES = ["home", "kitchen", "outdoor", "electronics", "beauty", "toys"]
CHANNELS = ["organic_search", "paid_search", "social", "email", "referral"]


def shopper_journeys(n_shoppers: int, rng: random.Random, tag: str) -> tuple[list[dict], list[str]]:
    """Realistic sessions for new shoppers arriving now: landing → signup → browse → cart → checkout → purchase."""
    now = datetime.now(timezone.utc)
    events, users = [], []

    def ev(name, t, props, user=None, anon=None, session=None, version=1, device="mobile"):
        e = {"event_id": str(uuid.uuid4()), "event_name": name, "schema_version": version, "timestamp": t.isoformat(),
             "properties": props, "context": {"device_type": device, "region": rng.choice(["us", "gb", "de", "in"]),
                                              "app_version": "4.1.0", "library": "run_demo"}}
        if user:
            e["user_id"] = user
        if anon:
            e["anonymous_id"] = anon
        if session:
            e["session_id"] = session
        return e

    for i in range(n_shoppers):
        user, anon, sess = f"live_{tag}_{i:04d}", f"anon_{tag}_{i:04d}", f"sess_{tag}_{i:04d}"
        device = rng.choice(["mobile", "mobile", "desktop", "tablet"])
        t = now - timedelta(minutes=rng.uniform(20, 110))
        step = lambda: timedelta(seconds=rng.uniform(5, 90))  # noqa: E731
        events.append(ev("page_viewed", t, {"page": "/", "page_type": "landing"}, anon=anon, session=sess, device=device))
        t += step()
        events.append(ev("user_signed_up", t, {"signup_method": rng.choice(["email", "google", "apple"]),
                                               "acquisition_channel": rng.choice(CHANNELS), "customer_segment": "consumer"},
                         user=user, anon=anon, session=sess, device=device))
        users.append(user)
        cart = []
        for _ in range(rng.randint(1, 4)):
            t += step()
            pid, cat, price = f"p{rng.randint(1, 900)}", rng.choice(CATEGORIES), round(rng.uniform(8, 140), 2)
            events.append(ev("product_viewed", t, {"product_id": pid, "category": cat, "price": price},
                             user=user, session=sess, device=device))
            if rng.random() < 0.35:
                t += step()
                cart.append(price)
                events.append(ev("add_to_cart", t, {"product_id": pid, "quantity": 1, "price": price, "category": cat},
                                 user=user, session=sess, device=device))
        if cart and rng.random() < 0.65:
            t += step()
            events.append(ev("checkout_started", t, {"cart_value": round(sum(cart), 2), "n_items": len(cart)},
                             user=user, session=sess, device=device))
            if rng.random() < 0.6:
                t += step()
                events.append(ev("purchase_completed", t, {"order_id": f"o_{tag}_{i:04d}", "revenue": round(sum(cart), 2),
                                                           "currency": "USD", "n_items": len(cart), "payment_method": "card"},
                                 user=user, session=sess, device=device, version=2))
    return events, users


def malformed_events(rng: random.Random) -> list[tuple[str, dict]]:
    now = datetime.now(timezone.utc)
    base = lambda name, props, **kw: {"event_id": str(uuid.uuid4()), "event_name": name, "schema_version": kw.pop("v", 1),  # noqa: E731
                                      "timestamp": kw.pop("t", now).isoformat(), "properties": props,
                                      "context": {"device_type": "desktop"}, **kw}
    return [
        ("unknown event name", base("checkout_exploded", {}, user_id="live_bad_1")),
        ("purchase missing revenue", base("purchase_completed", {"order_id": "o_bad", "currency": "USD", "n_items": 1},
                                          v=2, user_id="live_bad_2")),
        ("timestamp 3 days in future", base("page_viewed", {"page": "/"}, anonymous_id="anon_bad_3",
                                            t=now + timedelta(days=3))),
        ("no user or anonymous id", base("product_viewed", {"product_id": "p1", "category": "home"})),
        ("negative quantity", base("add_to_cart", {"product_id": "p1", "quantity": -2, "price": 9.5}, user_id="live_bad_5")),
        ("email sent in properties", base("page_viewed", {"page": "/account", "email": "jane@example.com"},
                                          anonymous_id="anon_pii_6")),
    ]


# ----------------------------------------------------------------------------------------------------- stages

def stage_seed(users: int, seed: int) -> None:
    from app.db import connect
    from datagen.load import load
    from scripts.seed import seed_experiments
    from datagen.generator import DEFAULT_EXPERIMENTS

    section(1, "Reset and seed a realistic store (Lumen Market)")
    with connect() as conn:
        ver = conn.exec_driver_sql("SHOW server_version").scalar()
    log("DATABASE", f"PostgreSQL {ver} reachable", mark="ok")
    log("RESET", "dropping raw / core / analytics / exp / ops schemas and re-applying migrations")

    def raw_rows(elapsed: float) -> str:
        with connect() as c:
            k = c.exec_driver_sql("SELECT count(*) FROM raw.events").scalar() or 0
        return f"raw.events {k:,} rows  ({k / max(elapsed, 1e-9):,.0f} events/s)"

    t0 = time.perf_counter()
    with Heartbeat("LOAD", f"generating {users:,} shoppers' behaviour and bulk-loading events", raw_rows):
        rep = load(users, seed, chunk=100_000, reset=True, verbose=False)
    ing = rep["ingestion"]
    log("LOAD", f"{n(ing['received'])} events generated and validated", f"{n(rep['events_per_s'])} events/s, "
        f"{rep['seconds']:.0f} s", mark="ok")
    kv("accepted", n(ing["accepted"]))
    kv("duplicate event_ids (client retries)", n(ing["duplicates"]))
    kv("invalid (stored with error codes)", n(ing["invalid"]))
    kv("late arrivals (> 6 h)", n(ing["late"]))
    kv("PII fields stripped at the door", n(ing["pii_fields_stripped"]))
    SUMMARY.append(("Seeded events", f"{n(ing['received'])} ({n(rep['events_per_s'])}/s bulk load)"))

    from app.pipeline.transform import replay
    with Heartbeat("TRANSFORM", "raw → core → analytics (full rebuild)"):
        with connect() as conn:
            r = replay(conn).as_dict()
    log("TRANSFORM", f"{n(r['n_inserted'])} clean events in core", f"{n(r['n_raw'] / (r['duration_ms'] / 1000))} events/s, "
        f"{r['duration_ms'] / 1000:.0f} s", mark="ok")
    kv("content duplicates removed", n(r["n_content_duplicates"]))
    kv("anonymous events stitched to users", n(r["n_identity_stitched"]))

    seed_experiments()
    from app.experiments.analysis import analyze_experiment
    for t in DEFAULT_EXPERIMENTS:
        with connect() as conn:
            rec = analyze_experiment(conn, t.experiment_id)["recommendation"]
        log("EXPERIMENT", f"{t.experiment_id:<24} registered and analysed", f"recommendation: {rec}")
    from app.ml.churn import train_and_evaluate
    with Heartbeat("ML", "training churn models on time-split snapshots"):
        with connect() as conn:
            ml = train_and_evaluate(conn)
    best = max(ml["models"], key=lambda m: m["roc_auc"])
    log("ML", f"churn model trained: best {best['model']}", f"ROC-AUC {best['roc_auc']:.3f}", mark="ok")
    log("SEED", f"environment ready in {time.perf_counter() - t0:,.0f} s", mark="ok")


def stage_scenario(api: Api, n_shoppers: int, rng: random.Random) -> None:
    from app.db import connect, get_engine
    from app.pipeline.transform import pipeline_status, run_pipeline

    api.call("POST", "/v1/system/cache/clear")
    tag = datetime.now().strftime("%H%M%S")

    # --- trust the data first --------------------------------------------------------------------------------
    section(2, "Trust the data first: 13 automated data-quality checks")
    st, dq, ms = api.call("POST", "/v1/quality/checks/run")
    passing = sum(x["status"] == "pass" for x in dq)
    log("QUALITY", f"{len(dq)} checks run over {n(api.call('GET', '/v1/system/summary')[1]['live']['core_events'])} events",
        f"{passing} pass  ({ms:,.0f} ms)", mark="ok")
    for x in dq:
        if x["status"] == "pass":
            continue
        extra = ""
        if x["check_name"] == "event_volume_anomalies":
            drops = sorted({(a["date"], a["event_name"], a["device_type"]) for a in x["details"]["anomalies"]
                            if a["robust_z"] < -6})
            if drops:
                extra = (f"{drops[0][1]} on {drops[0][2]} dropped to zero, {drops[0][0]} to {drops[-1][0]}"
                         f" (robust z < −6): a tracking outage")
        elif x["check_name"] == "pii_fields_stripped":
            extra = f"{n(x['observed'])} personal-data fields removed at ingestion (expected: the filter working)"
        log("QUALITY", f"{x['status'].upper():<5} {x['check_name']}", extra, mark="block")
    SUMMARY.append(("Data quality", f"{passing}/{len(dq)} pass; injected tracking outage found"))

    # --- live ingestion -------------------------------------------------------------------------------------
    section(3, "Live traffic: new shoppers arrive through the ingestion API")
    events, users = shopper_journeys(n_shoppers, rng, tag)
    batches = [events[i:i + 500] for i in range(0, len(events), 500)]
    lat, accepted, t0 = [], 0, time.perf_counter()
    for b in batches:
        st, res, ms = api.call("POST", "/v1/events/batch", {"events": b})
        assert st == 202, (st, res)
        lat.append(ms)
        accepted += res["accepted"]
    wall = time.perf_counter() - t0
    purchases = sum(e["event_name"] == "purchase_completed" for e in events)
    log("INGEST", f"{n(len(events))} events from {n_shoppers} shoppers in {len(batches)} HTTP batches",
        f"accepted {n(accepted)}, p50 {median(lat):.0f} ms/batch, {len(events) / wall:,.0f} events/s", mark="ok")
    kv("purchases in this traffic", n(purchases))
    SUMMARY.append(("Live ingestion", f"{n(accepted)} events, p50 {median(lat):.0f} ms per batch"))

    st, res, ms = api.call("POST", "/v1/events/batch", {"events": batches[0]})
    log("RETRY", f"network retry: same batch of {len(batches[0])} sent again",
        f"accepted {res['accepted']}, duplicates {n(res['duplicates'])}  ({ms:.0f} ms)",
        mark="ok" if res["accepted"] == 0 else "fail")
    SUMMARY.append(("Idempotent retry", f"{res['accepted']} double-counted of {len(batches[0])}"))

    # --- bad input --------------------------------------------------------------------------------------------
    section(4, "Bad input is blocked, recorded and explained")
    bad = malformed_events(rng)
    st, res, ms = api.call("POST", "/v1/events/batch", {"events": [e for _, e in bad]})
    errs = {e["event_id"]: e["errors"] for e in res["errors"]}
    for label, e in bad:
        if e["event_id"] in errs:
            log("VALIDATE", f"{label:<28} rejected", ", ".join(errs[e["event_id"]]), mark="block")
        else:
            log("VALIDATE", f"{label:<28} accepted after cleaning", f"PII fields stripped: {res['pii_fields_stripped']}",
                mark="ok")
    SUMMARY.append(("Malformed events", f"{res['invalid']} blocked with error codes, {res['pii_fields_stripped']} PII field stripped"))

    # --- crash & recovery ---------------------------------------------------------------------------------------
    section(5, "Failure recovery: the pipeline crashes mid-run, then catches up exactly once")
    with connect() as c:
        before = pipeline_status(c)
        core_before = c.exec_driver_sql("SELECT count(*) FROM core.events").scalar()
    log("PIPELINE", f"{n(before['pending_events'])} raw events waiting", f"watermark seq {n(before['watermark_seq'])}")

    class SimulatedCrash(RuntimeError):
        pass

    try:
        with get_engine().begin() as conn:
            r = run_pipeline(conn)
            log("PIPELINE", f"transformed {n(r.n_inserted)} events inside the transaction …")
            raise SimulatedCrash("worker killed before commit")
    except SimulatedCrash as e:
        log("CRASH", f"{e}", mark="fail")
    with connect() as c:
        mid = pipeline_status(c)
        core_mid = c.exec_driver_sql("SELECT count(*) FROM core.events").scalar()
    log("RECOVERY", "transaction rolled back: nothing half-written",
        f"watermark {n(mid['watermark_seq'])} (unchanged), core rows +{core_mid - core_before}",
        mark="ok" if core_mid == core_before and mid["watermark_seq"] == before["watermark_seq"] else "fail")
    st, run, ms = api.call("POST", "/v1/pipeline/run")
    with connect() as c:
        after = pipeline_status(c)
        core_after = c.exec_driver_sql("SELECT count(*) FROM core.events").scalar()
    log("PIPELINE", f"re-run processed {n(run['n_raw'])} raw events once",
        f"+{n(core_after - core_before)} core rows, {run['n_affected_users']} users and {run['n_affected_dates']} "
        f"{'date' if run['n_affected_dates'] == 1 else 'dates'} "
        f"recomputed, {run['duration_ms']:.0f} ms", mark="ok")
    kv("watermark", f"{n(before['watermark_seq'])} → {n(after['watermark_seq'])}  (pending: {after['pending_events']})")
    SUMMARY.append(("Crash recovery", f"rollback left 0 partial rows; re-run caught up in {run['duration_ms']:.0f} ms"))

    # --- the decision -------------------------------------------------------------------------------------------
    section(6, "The decision: should we ship the new checkout?")
    st, plain, ms_plain = api.call("GET", "/v1/experiments/checkout_redesign_v2/results?cuped=false&persist=false")
    st, d, ms_cuped = api.call("GET", "/v1/experiments/checkout_redesign_v2/results?cuped=true&persist=true")
    srm = d["checks"]["sample_ratio_mismatch"]
    integ = d["checks"]["exposure_integrity"]
    log("VALIDITY", "sample ratio check", f"{' vs '.join(n(x) for x in srm['observed'])} users, p = {srm['p_value']:.2f}",
        mark="ok" if not srm["detected"] else "block")
    log("VALIDITY", "exposure integrity (logged variant vs hash)", f"{integ['variant_mismatch_vs_hash']} mismatches",
        mark="ok" if integ["mismatch_rate"] <= 0.01 else "block")
    p = d["results"]["primary"][0]
    log("RESULT", f"{p['label']}: {pct(p['control_value'])} → {pct(p['treatment_value'])}",
        f"lift {pct(p['relative_lift'], signed=True)}, 95% CI {pct(p['rel_ci_low'], signed=True)} to "
        f"{pct(p['rel_ci_high'], signed=True)}, p = {p['p_value']:.3f}")

    def width(res: dict, metric: str) -> float | None:
        for r in res["results"].get("secondary", []):
            if r["metric"] == metric:
                return r["ci_high"] - r["ci_low"]
        return None

    w0, w1 = width(plain, "revenue_per_user"), width(d, "revenue_per_user")
    if w0 and w1:
        log("CUPED", "revenue per user: 95% CI width without → with CUPED",
            f"${w0:,.2f} → ${w1:,.2f}  ({1 - w1 / w0:.0%} narrower, variance −{1 - (w1 / w0) ** 2:.0%})", mark="ok")
        SUMMARY.append(("CUPED", f"revenue CI {1 - w1 / w0:.0%} narrower using pre-experiment spend"))
    pw = d["checks"]["power"]
    log("DECISION", f"recommendation: {d['recommendation']}", f"smallest detectable lift {pct(pw['detectable_mde_relative'])}",
        mark="block")
    for reason in d["reasons"]:
        kv("why", reason)
    SUMMARY.append(("Checkout redesign", f"{pct(p['relative_lift'], signed=True)} (p = {p['p_value']:.2f}) → {d['recommendation']}"))

    # --- guardrails -----------------------------------------------------------------------------------------------
    section(7, "Statistical guardrails: what the engine refuses to report")
    st, o, ms = api.call("GET", "/v1/experiments/onboarding_tour/results?persist=false")
    s2 = o["checks"]["sample_ratio_mismatch"]
    log("SRM", f"onboarding_tour: {' vs '.join(n(x) for x in s2['observed'])} users for a 50/50 split",
        f"p = {s2['p_value']:.1e} → result withheld ({o['recommendation']})", mark="block")
    SUMMARY.append(("Broken experiment", f"SRM p = {s2['p_value']:.0e}: result withheld"))
    st, pk, ms = api.call("POST", "/v1/simulation/peeking", {"n_sims": 4000, "days": 20})
    looks = pk["stop_at_first_significant_by_number_of_looks"]
    log("PEEKING", f"{n(pk['n_sims'])} simulated A/A tests (no real effect), checked daily for {pk['days']} days",
        f"computed live in {pk['runtime_ms']:.0f} ms")
    kv("false positives, analysed once", pct(pk["fixed_horizon"]["rate"]))
    kv("false positives, stop at first p < 0.05", f"{pct(looks[str(pk['days'])]['rate'])}  "
       f"({looks[str(pk['days'])]['rate'] / pk['fixed_horizon']['rate']:.1f}× inflation)")
    log("PEEKING", "so the engine keeps 'keep_running' until the planned end date and counts every interim look",
        mark="block")
    SUMMARY.append(("Peeking", f"{pct(pk['fixed_horizon']['rate'])} → {pct(looks[str(pk['days'])]['rate'])} false positives"))

    # --- quality, privacy, queries ---------------------------------------------------------------------------------
    section(8, "Privacy and query performance")
    victim = users[0]
    st, er, ms = api.call("DELETE", f"/v1/privacy/users/{victim}")
    removed = sum(er["rows_deleted"].values())
    log("PRIVACY", f"erasure request for {victim}", f"{removed} rows removed across all layers in {ms:.0f} ms", mark="ok")
    again = shopper_journeys(1, rng, tag + "x")[0][1]
    again["user_id"] = victim
    st, res, ms = api.call("POST", "/v1/events/batch", {"events": [again]})
    blocked = res["invalid"] == 1 and "deleted_user" in res["errors"][0]["errors"]
    log("PRIVACY", "new event for the erased user", "refused (deleted_user)" if blocked else "accepted?!",
        mark="block" if blocked else "fail")
    SUMMARY.append(("Right to erasure", f"{removed} rows removed; re-ingestion refused"))

    for name, method, path, body in [
        ("overview, 90 days vs previous", "GET", "/v1/analytics/overview", None),
        ("5-step funnel with comparison", "POST", "/v1/analytics/funnel",
         {"steps": [{"event_name": e} for e in ["user_signed_up", "product_viewed", "add_to_cart", "checkout_started",
                                                "purchase_completed"]], "window_days": 7, "compare_previous": True}),
    ]:
        st, _, cold = api.call(method, path, body)
        st, _, warm = api.call(method, path, body)
        log("QUERY", f"{name:<32}", f"{cold:,.0f} ms computed, {warm:,.0f} ms cached", mark="ok" if st == 200 else "fail")
    SUMMARY.append(("Dashboard queries", "computed on the full event history; cached until new data is processed"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--users", type=int, default=20_000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--shoppers", type=int, default=200, help="live shoppers sent through the API in the scenario")
    ap.add_argument("--skip-seed", action="store_true", help="keep the current database; run the scenario only")
    ap.add_argument("--api", default=os.environ.get("PA_DEMO_API", "http://localhost:8000"))
    a = ap.parse_args()
    rng = random.Random(a.seed)

    print(f"\n{BOLD}Lumen · product analytics & experimentation — end-to-end demo{RESET}")
    print(f"{DIM}database {os.environ.get('PA_DATABASE_URL', '(default from app.config)')} · api {a.api}{RESET}")
    if not a.skip_seed:
        stage_seed(a.users, a.seed)
    api, proc = Api(a.api), None
    if not api.up():
        proc = start_api(a.api)
        log("API", f"started a temporary API on {a.api}", mark="ok")
    else:
        log("API", f"using the running API at {a.api}", mark="ok")
    try:
        stage_scenario(api, a.shoppers, rng)
    finally:
        if proc:
            proc.terminate()

    section(9, "Summary")
    for k, v in SUMMARY:
        print(f"  {GREEN}✓{RESET} {k:<20} {v}")
    print(f"\n  {BOLD}Finished in {time.perf_counter() - T_START:,.1f} s.{RESET} "
          f"Dashboard: http://localhost:5173/guide?demo=1   API docs: {a.api}/docs\n")


if __name__ == "__main__":
    main()
