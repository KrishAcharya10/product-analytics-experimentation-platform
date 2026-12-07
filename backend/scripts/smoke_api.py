"""Smoke-test every endpoint the dashboard calls against a running API.

    python -m scripts.smoke_api [--base http://localhost:8000]

Exits non-zero if any request fails. Read-only except that it creates one draft experiment with a unique id
(`smoke_<hex>`); remove it afterwards with `DELETE FROM exp.experiments WHERE experiment_id LIKE 'smoke\\_%'`.
"""
from __future__ import annotations

import argparse
import sys
import time
import uuid

import httpx


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.base, timeout=120)
    meta = c.get("/v1/analytics/meta").json()
    end = meta["data_end"]
    start = meta["data_start"]
    f = f"start={start}&end={end}"
    f90 = f"end={end}"
    funnel = {"steps": [{"event_name": "user_signed_up", "label": "Sign up"}, {"event_name": "purchase_completed", "label": "Purchase"}],
              "window_days": 7, "breakdown": "channel", "compare_previous": True, "filters": {}}
    checks = [
        ("GET", "/health", None), ("GET", f"/v1/analytics/overview?{f90}", None),
        ("GET", f"/v1/analytics/activity?{f90}&channel=paid_search", None),
        ("POST", "/v1/analytics/funnel", funnel), ("GET", "/v1/analytics/funnel/default", None),
        ("POST", "/v1/analytics/cohorts", {"granularity": "week", "periods": 8}),
        ("POST", "/v1/analytics/cohorts", {"cohort_type": "first_event", "anchor_event": "purchase_completed",
                                           "return_event": "purchase_completed", "granularity": "month", "periods": 4, "mode": "unbounded"}),
        ("GET", f"/v1/analytics/segments/rfm?{f90}", None), ("GET", f"/v1/analytics/segments/engagement?{f90}", None),
        ("GET", f"/v1/analytics/segments/kmeans?{f90}", None),
        ("GET", f"/v1/analytics/revenue?{f}", None), ("GET", "/v1/analytics/campaigns", None),
        ("GET", f"/v1/analytics/features?{f90}&breakdown=device", None), ("GET", "/v1/analytics/features/retention", None),
        ("GET", "/v1/experiments", None), ("GET", "/v1/experiments/metrics", None),
        ("GET", "/v1/experiments/checkout_redesign_v2", None),
        ("GET", "/v1/experiments/checkout_redesign_v2/results?cuped=true&persist=false", None),
        ("GET", "/v1/experiments/recs_carousel/results?cuped=false&persist=false", None),
        ("GET", "/v1/experiments/onboarding_tour/results?persist=false", None),
        ("GET", "/v1/experiments/checkout_redesign_v2/analysis-runs", None),
        ("POST", "/v1/experiments/power", {"metric_type": "binary", "baseline": 0.1, "mde_relative": 0.05, "daily_eligible_units": 2000}),
        ("POST", "/v1/experiments/power", {"metric_type": "continuous", "baseline": 20, "sd": 50, "mde_relative": 0.05}),
        ("POST", "/v1/simulation/experiment", {"n_users": 5000, "n_reps": 200}),
        ("GET", "/v1/simulation/validation", None),
        ("GET", "/v1/pipeline/status", None), ("GET", "/v1/quality/checks", None), ("GET", "/v1/quality/ingestion", None),
        ("GET", "/v1/privacy/deletion-requests", None), ("GET", "/v1/ml/churn", None), ("GET", "/v1/schemas", None),
        ("POST", "/v1/experiments", {"experiment_id": f"smoke_{uuid.uuid4().hex[:8]}", "name": "Smoke test",
                                     "hypothesis": "Created by the smoke test to exercise validation.",
                                     "variants": [{"key": "control", "weight": 1, "is_control": True}, {"key": "treatment", "weight": 1}],
                                     "primary_metric": "purchase_conversion"}),
    ]
    failed = 0
    for method, path, body in checks:
        t0 = time.perf_counter()
        r = c.request(method, path, json=body)
        ms = (time.perf_counter() - t0) * 1000
        ok = r.status_code < 300
        failed += not ok
        print(f"{'ok ' if ok else 'ERR'} {r.status_code} {ms:7.0f} ms  {method} {path[:90]}" + ("" if ok else f"  {r.text[:300]}"))
    print(f"{len(checks) - failed}/{len(checks)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
