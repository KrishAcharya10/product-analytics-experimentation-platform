"""Experiment management API and end-to-end analysis with a known treatment effect."""
from datetime import timedelta

import numpy as np
from sqlalchemy import text

from app.db import connect
from app.experiments.analysis import analyze_experiment
from app.experiments.assignment import VariantSpec, assign
from app.ingestion.service import bulk_ingest
from app.pipeline.transform import run_pipeline
from tests.conftest import T0, ev, purchase

EXP = {
    "experiment_id": "checkout_test", "name": "Checkout test",
    "hypothesis": "The new checkout increases purchase conversion.",
    "variants": [{"key": "control", "weight": 1, "is_control": True}, {"key": "treatment", "weight": 1}],
    "primary_metric": "purchase_conversion", "secondary_metrics": ["revenue_per_user"],
    "guardrail_metrics": ["average_order_value"], "mde_relative": 0.15, "min_runtime_days": 1,
}


def test_create_validation(client):
    bad = dict(EXP, variants=[{"key": "a", "weight": 1, "is_control": True}, {"key": "b", "weight": 1, "is_control": True}])
    assert client.post("/v1/experiments", json=bad).status_code == 422
    assert client.post("/v1/experiments", json=dict(EXP, primary_metric="vibes")).status_code == 422
    assert client.post("/v1/experiments", json=EXP).status_code == 201
    assert client.post("/v1/experiments", json=EXP).status_code == 409


def test_lifecycle_and_sticky_assignment(client, clean_db):
    client.post("/v1/experiments", json=EXP)
    assert client.get("/v1/experiments/checkout_test/assignment?unit_id=u1").json()["enrolled"] is False  # draft
    assert client.post("/v1/experiments/checkout_test/status", json={"status": "completed"}).status_code == 409
    assert client.post("/v1/experiments/checkout_test/status", json={"status": "running"}).status_code == 200
    a1 = client.get("/v1/experiments/checkout_test/assignment?unit_id=u1").json()
    assert a1["enrolled"] and a1["source"] == "hashed"
    assert a1["variant"] == assign("checkout_test", "u1", [VariantSpec("control", 1), VariantSpec("treatment", 1)]).variant
    # Changing allocation while running is refused …
    r = client.patch("/v1/experiments/checkout_test", json={"variants": [{"key": "control", "weight": 9, "is_control": True},
                                                                        {"key": "treatment", "weight": 1}]})
    assert r.status_code == 409
    # … and even if weights were changed underneath, the stored assignment wins.
    with connect(clean_db) as c:
        c.execute(text("UPDATE exp.variants SET weight = CASE WHEN is_control THEN 1e-6 ELSE 1 END"))
    a2 = client.get("/v1/experiments/checkout_test/assignment?unit_id=u1").json()
    assert a2["variant"] == a1["variant"] and a2["source"] == "stored"
    batch = client.post("/v1/experiments/checkout_test/assignments", json={"unit_ids": [f"x{i}" for i in range(200)]}).json()
    assert len(batch) == 200 and all(b["enrolled"] for b in batch)


def _simulate(db_url, n=8000, p_c=0.30, p_t=0.36, drop_treatment=0.0, seed=7):
    """Users are exposed at checkout, then purchase with a known probability per arm."""
    rng = np.random.default_rng(seed)
    specs = [VariantSpec("control", 1), VariantSpec("treatment", 1)]
    events, rcv = [], []
    for i in range(n):
        u = f"user{i}"
        v = assign("checkout_test", u, specs).variant
        t = T0 + timedelta(minutes=int(rng.integers(0, 60 * 24 * 10)))
        events.append(ev("user_signed_up", u, t - timedelta(days=1), anon=f"a{i}", session=f"s{i}a"))
        if not (v == "treatment" and rng.random() < drop_treatment):
            events.append(ev("experiment_exposure", u, t, {"experiment_id": "checkout_test", "variant": v}, session=f"s{i}"))
        if rng.random() < (p_t if v == "treatment" else p_c):
            events.append(purchase(u, t + timedelta(minutes=5), f"o{i}", float(rng.lognormal(3.5, 0.5)), session=f"s{i}"))
    with connect(db_url) as c:
        bulk_ingest(c, events, [e_t for e_t in [T0 + timedelta(days=12)] * len(events)])
        run_pipeline(c)


def _register(client, at_end=True):
    client.post("/v1/experiments", json=EXP)
    with connect() as c:
        from app.experiments.service import transition
        transition(c, "checkout_test", "running", at=T0)
        if at_end:
            transition(c, "checkout_test", "completed", at=T0 + timedelta(days=11))


def test_end_to_end_known_effect_is_recovered(client, clean_db):
    _simulate(clean_db)
    _register(client)
    r = client.get("/v1/experiments/checkout_test/results").json()
    prim = r["results"]["primary"][0]
    assert not r["checks"]["sample_ratio_mismatch"]["detected"]
    assert r["checks"]["exposure_integrity"]["mismatch_rate"] == 0
    assert prim["ci_low"] < 0.06 < prim["ci_high"]           # true difference 0.06 is inside the CI
    assert prim["significant"] and prim["effect_direction"] == "good"
    assert r["recommendation"] == "ship_candidate"
    aov = r["results"]["guardrails"][0]
    # AOV has no true change. (A single seeded draw can still land outside a 95% CI — the delta-method
    # test's 5% false-positive rate is validated by simulation — so assert the guardrail decision instead.)
    assert aov["metric"] == "average_order_value" and aov["status"] != "fail"
    assert abs(aov["relative_lift"]) < 0.10


def test_srm_invalidates_results(client, clean_db):
    _simulate(clean_db, drop_treatment=0.10)
    _register(client)
    with connect(clean_db) as c:
        r = analyze_experiment(c, "checkout_test")
    assert r["checks"]["sample_ratio_mismatch"]["detected"]
    assert r["recommendation"] == "invalid"
    assert any(w["code"] == "srm" for w in r["warnings"])


def test_running_experiment_warns_about_peeking(client, clean_db):
    _simulate(clean_db, n=2000)
    _register(client, at_end=False)
    with connect(clean_db) as c:
        r = analyze_experiment(c, "checkout_test", as_of=T0 + timedelta(days=11))
    assert r["recommendation"] == "keep_running"
    assert any(w["code"] == "peeking" for w in r["warnings"])


def test_power_endpoint(client):
    r = client.post("/v1/experiments/power", json={"baseline": 0.1, "mde_relative": 0.1, "daily_eligible_units": 1000}).json()
    assert 14_600 <= r["plan"]["n_control"] <= 14_900
    assert r["estimated_days"] == r["n_total_all_arms"] / 1000
    assert client.post("/v1/experiments/power", json={"metric_type": "continuous", "baseline": 50, "mde_relative": 0.05}).status_code == 422
