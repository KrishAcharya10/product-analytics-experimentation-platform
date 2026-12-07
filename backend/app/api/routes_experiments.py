"""Experiment management, assignment, analysis, power calculation and simulation APIs."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.analytics.common import clean
from app.api.deps import get_conn
from app.experiments import power as pw
from app.experiments.analysis import analyze_experiment
from app.experiments.metrics import METRICS
from app.experiments.service import (ExperimentError, ExperimentIn, create_experiment, get_assignment, get_experiment,
                                     list_experiments, transition, update_experiment)
from app.simulation.montecarlo import simulate_experiment

router = APIRouter(prefix="/v1", tags=["experiments"])
REPORTS = Path(__file__).resolve().parents[2] / "reports"


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ExperimentError as e:
        raise HTTPException(e.status, str(e)) from e


@router.get("/experiments/metrics")
def metric_registry() -> list[dict[str, Any]]:
    return [{"key": m.key, "label": m.label, "kind": m.kind, "direction": m.direction, "description": m.description,
             "cuped_covariate": m.covariate} for m in METRICS.values()]


@router.get("/experiments")
def experiments(conn: Connection = Depends(get_conn, scope="function")) -> list[dict[str, Any]]:
    return list_experiments(conn)


@router.post("/experiments", status_code=201)
def create(body: ExperimentIn, conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return _wrap(create_experiment, conn, body)


@router.get("/experiments/{experiment_id}")
def get_one(experiment_id: str, conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return _wrap(get_experiment, conn, experiment_id)


@router.patch("/experiments/{experiment_id}")
def patch(experiment_id: str, changes: dict[str, Any] = Body(...), conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    try:
        return _wrap(update_experiment, conn, experiment_id, changes)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


class StatusChange(BaseModel):
    status: Literal["running", "stopped", "completed"]
    note: str | None = None


@router.post("/experiments/{experiment_id}/status")
def change_status(experiment_id: str, body: StatusChange, conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return _wrap(transition, conn, experiment_id, body.status, body.note)


@router.get("/experiments/{experiment_id}/assignment")
def assignment(experiment_id: str, unit_id: str = Query(min_length=1, max_length=128),
               conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return clean(_wrap(get_assignment, conn, experiment_id, unit_id))


class BatchAssign(BaseModel):
    unit_ids: list[str] = Field(min_length=1, max_length=1000)


@router.post("/experiments/{experiment_id}/assignments")
def batch_assignment(experiment_id: str, body: BatchAssign, conn: Connection = Depends(get_conn, scope="function")) -> list[dict[str, Any]]:
    return clean([_wrap(get_assignment, conn, experiment_id, u) for u in body.unit_ids])


@router.get("/experiments/{experiment_id}/results")
def results(experiment_id: str, cuped: bool = True, persist: bool = True,
            conn: Connection = Depends(get_conn, scope="function")) -> dict[str, Any]:
    return _wrap(analyze_experiment, conn, experiment_id, use_cuped=cuped, persist=persist)


@router.get("/experiments/{experiment_id}/analysis-runs")
def analysis_runs(experiment_id: str, conn: Connection = Depends(get_conn, scope="function")) -> list[dict[str, Any]]:
    rows = conn.execute(text("SELECT id, run_at, experiment_status, recommendation FROM exp.analysis_runs"
                             " WHERE experiment_id = :e ORDER BY id DESC LIMIT 100"), {"e": experiment_id}).mappings()
    return clean([dict(r) for r in rows])


class PowerRequest(BaseModel):
    metric_type: Literal["binary", "continuous"] = "binary"
    baseline: float = Field(gt=0, description="baseline rate (binary) or mean (continuous)")
    sd: float | None = Field(default=None, gt=0, description="standard deviation (continuous only)")
    mde_relative: float = Field(gt=0, le=5)
    alpha: float = Field(default=0.05, gt=0, le=0.2)
    power: float = Field(default=0.8, ge=0.5, lt=1)
    treatment_share: float = Field(default=0.5, gt=0, lt=1)
    n_treatments: int = Field(default=1, ge=1, le=5)
    daily_eligible_units: float | None = Field(default=None, gt=0)


@router.post("/experiments/power")
def power_calc(req: PowerRequest) -> dict[str, Any]:
    alpha = req.alpha / req.n_treatments
    ratio = req.treatment_share / (1 - req.treatment_share)
    try:
        if req.metric_type == "binary":
            if req.baseline >= 1:
                raise ValueError("binary baseline must be a rate in (0, 1)")
            plan = pw.sample_size_proportions(req.baseline, mde_rel=req.mde_relative, alpha=alpha, power=req.power, ratio=ratio)
            curve = [{"n_per_arm": n, "power": pw.power_proportions(req.baseline, req.baseline * (1 + req.mde_relative), n, n * ratio, alpha)}
                     for n in sorted({max(50, int(plan['n_control'] * f)) for f in (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3)})]
            mde_curve = [{"n_per_arm": n, "mde_relative": pw.mde_proportions(req.baseline, n, n * ratio, alpha, req.power) / req.baseline}
                         for n in (500, 1000, 2000, 5000, 10_000, 20_000, 50_000, 100_000)]
        else:
            if req.sd is None:
                raise ValueError("sd is required for continuous metrics")
            plan = pw.sample_size_means(req.sd, req.baseline * req.mde_relative, alpha, req.power, ratio)
            curve = [{"n_per_arm": n, "power": pw.power_means(req.sd, req.baseline * req.mde_relative, n, n * ratio, alpha)}
                     for n in sorted({max(10, int(plan['n_control'] * f)) for f in (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3)})]
            mde_curve = [{"n_per_arm": n, "mde_relative": pw.mde_means(req.sd, n, n * ratio, alpha, req.power) / req.baseline}
                         for n in (500, 1000, 2000, 5000, 10_000, 20_000, 50_000, 100_000)]
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    n_total = plan["n_control"] + plan["n_treatment"] * req.n_treatments
    return clean({"plan": plan, "n_total_all_arms": n_total, "per_comparison_alpha": alpha,
                  "estimated_days": pw.duration_days(n_total, req.daily_eligible_units) if req.daily_eligible_units else None,
                  "power_curve": curve, "mde_curve": mde_curve,
                  "notes": ["fixed-horizon design: analyse once at the planned sample size",
                            "with several treatments α is Bonferroni-split across comparisons for planning"]})


class SimRequest(BaseModel):
    n_users: int = Field(default=10_000, ge=100, le=500_000)
    control_rate: float = Field(default=0.10, gt=0, lt=1)
    treatment_rate: float = Field(default=0.11, gt=0, lt=1)
    treatment_share: float = Field(default=0.5, gt=0, lt=1)
    duration_days: int = Field(default=14, ge=1, le=90)
    alpha: float = Field(default=0.05, gt=0, le=0.2)
    n_reps: int = Field(default=1000, ge=100, le=20_000)
    seed: int = 0


@router.post("/simulation/experiment", tags=["simulation"])
def simulate(req: SimRequest) -> dict[str, Any]:
    return clean(simulate_experiment(**req.model_dump()))


@router.get("/simulation/validation", tags=["simulation"])
def validation_report() -> dict[str, Any]:
    p = REPORTS / "statistical_validation.json"
    if not p.exists():
        raise HTTPException(404, "validation report not generated yet: run `python -m scripts.validate_stats`")
    return json.loads(p.read_text(encoding="utf-8"))
