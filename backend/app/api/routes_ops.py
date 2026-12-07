"""Pipeline, data-quality, privacy and ML endpoints."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.engine import Connection

from app.analytics.common import clean
from app.api.deps import cache, get_conn
from app.ml import churn
from app.pipeline.transform import pipeline_status, replay, run_pipeline
from app.privacy import service as privacy
from app.quality import checks

router = APIRouter(prefix="/v1")


@router.post("/pipeline/run", tags=["pipeline"])
def pipeline_run(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return run_pipeline(conn).as_dict()


@router.post("/pipeline/replay", tags=["pipeline"])
def pipeline_replay(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    res = replay(conn).as_dict()
    cache.clear()
    return res


@router.get("/pipeline/status", tags=["pipeline"])
def pipeline_get(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return clean(pipeline_status(conn))


@router.get("/quality/checks", tags=["data quality"])
def dq_latest(conn: Connection = Depends(get_conn, scope="function")) -> list[dict[str, Any]]:
    return checks.latest_results(conn)


@router.post("/quality/checks/run", tags=["data quality"])
def dq_run(conn: Connection = Depends(get_conn, scope="function")) -> list[dict[str, Any]]:
    return checks.run_checks(conn)


@router.get("/quality/ingestion", tags=["data quality"])
def dq_ingestion(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return cache.get_or_compute(conn, "ingestion_health", {}, lambda: checks.ingestion_health(conn))


@router.delete("/privacy/users/{user_id}", tags=["privacy"])
def delete_user(user_id: str, conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    res = privacy.delete_user(conn, user_id)
    cache.clear()
    return res


@router.post("/privacy/retention/run", tags=["privacy"])
def retention(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return privacy.run_retention(conn)


@router.get("/privacy/deletion-requests", tags=["privacy"])
def deletion_requests(conn: Connection = Depends(get_conn, scope="function")) -> list[dict[str, Any]]:
    return clean(privacy.deletion_requests(conn))


@router.get("/ml/churn", tags=["ml"])
def churn_report() -> dict[str, Any]:
    r = churn.load_report()
    if r is None:
        raise HTTPException(404, "model not trained yet: POST /v1/ml/churn/train")
    return r


@router.post("/ml/churn/train", tags=["ml"])
def churn_train(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    try:
        return churn.train_and_evaluate(conn)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


# ----------------------------------------------------------------- demo / system summary

import json as _json
import xml.etree.ElementTree as _ET
from pathlib import Path as _Path

import numpy as _np
from pydantic import BaseModel as _BaseModel, Field as _Field

from app.simulation.montecarlo import peeking_study

_REPORTS = _Path(__file__).resolve().parents[2] / "reports"


class PeekingRequest(_BaseModel):
    baseline: float = _Field(default=0.10, gt=0, lt=1)
    units_per_arm_per_day: int = _Field(default=500, ge=10, le=100_000)
    days: int = _Field(default=20, ge=2, le=60)
    n_sims: int = _Field(default=4000, ge=200, le=50_000)
    alpha: float = _Field(default=0.05, gt=0, le=0.2)
    seed: int = 7


@router.post("/simulation/peeking", tags=["simulation"])
def simulate_peeking(req: PeekingRequest) -> dict[str, Any]:
    """A/A experiments (no true effect) analysed daily with the production z-test. Reports how often an analyst who
    stops at the first p < α would declare a winner, by number of looks. Runs live; nothing is precomputed."""
    import time
    t0 = time.perf_counter()
    out = peeking_study(req.baseline, req.units_per_arm_per_day, req.days, req.n_sims, req.alpha,
                        _np.random.default_rng(req.seed))
    out["n_sims"] = req.n_sims
    out["alpha"] = req.alpha
    out["runtime_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return clean(out)


def _read(name: str) -> dict[str, Any] | None:
    p = _REPORTS / name
    return _json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _tests() -> dict[str, Any] | None:
    p = _REPORTS / "pytest.xml"
    if not p.exists():
        return None
    root = _ET.parse(p).getroot()
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    if suite is None:
        return None
    n, f, e, s = (int(suite.get(k, 0)) for k in ("tests", "failures", "errors", "skipped"))
    return {"tests": n, "passed": n - f - e - s, "failed": f + e, "skipped": s, "seconds": float(suite.get("time", 0)),
            "run_at": suite.get("timestamp")}


def _range(rows: Any, key: str) -> list[float] | None:
    rates = [r[key]["rate"] for r in rows or [] if isinstance(r, dict) and key in r]
    return [min(rates), max(rates)] if rates else None


@router.get("/system/summary", tags=["system"])
def system_summary(conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    """Measured numbers for the architecture view: the latest benchmark report, statistical validation and test run
    (all generated by scripts in the repo), plus live row counts from the database."""
    b = _read("benchmarks.json") or {}
    v = _read("statistical_validation.json") or {}
    api = b.get("api", {})
    it = b.get("ingest_transform", {})
    counts = conn.exec_driver_sql(
        "SELECT (SELECT count(*) FROM raw.events), (SELECT count(*) FROM core.events), (SELECT count(*) FROM core.users),"
        " (SELECT count(*) FROM raw.invalid_events), (SELECT count(*) FROM exp.experiments)").one()
    peek = (v.get("peeking") or {}).get("stop_at_first_significant_by_number_of_looks", {})
    return clean({
        "live": {"raw_events": counts[0], "core_events": counts[1], "users": counts[2], "invalid_events": counts[3],
                 "experiments": counts[4], "pipeline": pipeline_status(conn)},
        "benchmarks": None if not b else {
            "generated_at": b.get("generated_at"), "environment": b.get("environment", {}),
            "validation_events_per_s": b.get("validation", {}).get("events_per_s"),
            "bulk_ingest_events_per_s": it.get("bulk_ingest", {}).get("events_per_s"),
            "transform_events_per_s": it.get("transform_initial", {}).get("events_per_s"),
            "api_batch_1000_events_per_s": api.get("batch_1000_sequential", {}).get("events_per_s"),
            "api_concurrent_events_per_s": api.get("batch_500_concurrent_8_clients", {}).get("events_per_s"),
            "api_single_event_p50_ms": api.get("single_event_sequential", {}).get("p50_ms"),
            "queries": [{"name": k, "p50_ms": q.get("p50_ms")} for k, q in b.get("queries", {}).get("queries", {}).items()],
            "database_bytes": b.get("storage", {}).get("database_bytes"),
        },
        "validation": None if not v else {
            "n_sims": v.get("n_sims"),
            "false_positive_range": _range(v.get("binary_null"), "false_positive"),
            "ci_coverage_range": _range(v.get("binary_null"), "ci_coverage"),
            "peeking_fixed_horizon": (v.get("peeking") or {}).get("fixed_horizon", {}).get("rate"),
            "peeking_max_looks": peek[max(peek, key=int)]["rate"] if peek else None,
            "peeking_looks": int(max(peek, key=int)) if peek else None,
        },
        "tests": _tests(),
    })


@router.post("/system/cache/clear", tags=["system"])
def cache_clear() -> dict[str, Any]:
    """Drop cached analytical results (used after a full database reset, when the watermark restarts)."""
    cache.clear()
    return {"cleared": True}
