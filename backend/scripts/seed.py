"""End-to-end seeding: generate → ingest → transform → register experiments → DQ → ML.

    python -m scripts.seed --users 20000 --seed 42
    python -m scripts.seed --skip-load          # re-run the downstream steps only
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, time as dtime, timezone

from app.db import connect, migrate
from app.experiments.service import ExperimentIn, VariantIn, create_experiment, transition
from datagen.generator import DEFAULT_EXPERIMENTS


def seed_experiments(url: str | None = None) -> list[str]:
    created = []
    with connect(url) as conn:
        for t in DEFAULT_EXPERIMENTS:
            if conn.exec_driver_sql("SELECT 1 FROM exp.experiments WHERE experiment_id = %s", (t.experiment_id,)).first():
                continue
            start = datetime.combine(t.start, dtime.min, tzinfo=timezone.utc)
            end = datetime.combine(t.end, dtime.max, tzinfo=timezone.utc)
            body = ExperimentIn(
                experiment_id=t.experiment_id, name=t.name, hypothesis=t.hypothesis,
                description=f"Simulated experiment. Ground truth (hidden from analysis): {t.true_effect}",
                owner="growth-team",
                variants=[VariantIn(key=k, weight=round(w, 6), is_control=(k == "control")) for k, w in t.variants],
                primary_metric=t.primary_metric, secondary_metrics=t.secondary_metrics,
                guardrail_metrics=t.guardrail_metrics, mde_relative=t.mde_relative,
                planned_start=start, planned_end=end, metric_window_days=14)
            create_experiment(conn, body)
            transition(conn, t.experiment_id, "running", "launched", at=start)
            transition(conn, t.experiment_id, "completed", "reached planned end date", at=end)
            created.append(t.experiment_id)
        if not conn.exec_driver_sql("SELECT 1 FROM exp.experiments WHERE experiment_id = 'free_shipping_threshold'").first():
            create_experiment(conn, ExperimentIn(
                experiment_id="free_shipping_threshold", name="Lower free-shipping threshold ($35 → $25)",
                hypothesis="A lower free-shipping threshold increases purchase conversion without lowering average order value.",
                variants=[VariantIn(key="control", weight=0.5, is_control=True), VariantIn(key="treatment", weight=0.5)],
                primary_metric="purchase_conversion", secondary_metrics=["revenue_per_user"],
                guardrail_metrics=["average_order_value"], mde_relative=0.05, baseline_rate=0.08))
            created.append("free_shipping_threshold")
    return created


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--skip-load", action="store_true")
    a = ap.parse_args()
    t0 = time.perf_counter()
    report: dict = {}
    if not a.skip_load:
        from datagen.load import load
        print(f"[1/5] generating and ingesting {a.users:,} users ...", flush=True)
        report["load"] = load(a.users, a.seed, chunk=100_000, reset=True)
    else:
        migrate()
    print("[2/5] transforming raw -> core -> analytics ...", flush=True)
    from app.pipeline.transform import replay
    with connect() as conn:  # full rebuild: drops secondary indexes during the bulk insert, then rebuilds them
        report["pipeline"] = replay(conn).as_dict()
    print("[3/5] registering experiments and analysing ...", flush=True)
    report["experiments_created"] = seed_experiments()
    from app.experiments.analysis import analyze_experiment
    report["experiment_recommendations"] = {}
    for t in DEFAULT_EXPERIMENTS:
        with connect() as conn:
            report["experiment_recommendations"][t.experiment_id] = analyze_experiment(conn, t.experiment_id)["recommendation"]
    print("[4/5] data-quality checks ...", flush=True)
    try:
        from app.quality.checks import run_checks
        with connect() as conn:
            report["dq"] = {r["check_name"]: r["status"] for r in run_checks(conn)}
    except ImportError:
        report["dq"] = "skipped"
    print("[5/5] churn model ...", flush=True)
    try:
        from app.ml.churn import train_and_evaluate
        with connect() as conn:
            res = train_and_evaluate(conn)
        report["ml"] = {m["model"]: round(m["roc_auc"], 3) for m in res["models"]}
    except ImportError:
        report["ml"] = "skipped"
    report["seconds"] = round(time.perf_counter() - t0, 1)
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
