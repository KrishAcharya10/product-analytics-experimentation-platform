"""Experiment management: definitions, lifecycle and persisted (sticky) assignment."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.analytics.common import clean
from app.experiments.assignment import VariantSpec, assign
from app.experiments.metrics import METRICS

STATUSES = ("draft", "running", "stopped", "completed")
TRANSITIONS = {
    "draft": {"running"},
    "running": {"stopped", "completed"},
    "stopped": {"completed"},
    "completed": set(),
}


class VariantIn(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    weight: float = Field(gt=0)
    is_control: bool = False
    description: str | None = None


class ExperimentIn(BaseModel):
    experiment_id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    name: str = Field(min_length=3, max_length=120)
    hypothesis: str = Field(min_length=10, max_length=1000)
    description: str | None = None
    owner: str | None = None
    randomization_unit: Literal["user_id"] = "user_id"
    traffic_fraction: float = Field(default=1.0, gt=0, le=1)
    variants: list[VariantIn] = Field(min_length=2, max_length=6)
    primary_metric: str
    secondary_metrics: list[str] = Field(default_factory=list)
    guardrail_metrics: list[str] = Field(default_factory=list)
    alpha: float = Field(default=0.05, gt=0, le=0.2)
    power: float = Field(default=0.8, ge=0.5, lt=1)
    mde_relative: float = Field(default=0.05, gt=0, le=2)
    baseline_rate: float | None = Field(default=None, gt=0, lt=1)
    guardrail_margin: float = Field(default=0.02, ge=0, le=0.5)
    planned_start: datetime | None = None
    planned_end: datetime | None = None
    min_runtime_days: int = Field(default=7, ge=1, le=120)
    metric_window_days: int = Field(default=14, ge=1, le=90)
    expected_daily_units: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check(self) -> "ExperimentIn":
        controls = [v for v in self.variants if v.is_control]
        if len(controls) != 1:
            raise ValueError("exactly one variant must be the control")
        keys = [v.key for v in self.variants]
        if len(set(keys)) != len(keys):
            raise ValueError("variant keys must be unique")
        for m in [self.primary_metric, *self.secondary_metrics, *self.guardrail_metrics]:
            if m not in METRICS:
                raise ValueError(f"unknown metric '{m}'. Known: {sorted(METRICS)}")
        if self.primary_metric in self.secondary_metrics + self.guardrail_metrics:
            raise ValueError("the primary metric cannot also be secondary or guardrail")
        if self.planned_start and self.planned_end and self.planned_end <= self.planned_start:
            raise ValueError("planned_end must be after planned_start")
        return self


class ExperimentError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


def _variants(conn: Connection, experiment_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(text(
        "SELECT variant_key AS key, weight, is_control, description FROM exp.variants WHERE experiment_id = :id"
        " ORDER BY is_control DESC, variant_key"), {"id": experiment_id}).mappings()]


def get_experiment(conn: Connection, experiment_id: str) -> dict[str, Any]:
    row = conn.execute(text("SELECT * FROM exp.experiments WHERE experiment_id = :id"), {"id": experiment_id}).mappings().first()
    if row is None:
        raise ExperimentError(404, f"experiment '{experiment_id}' not found")
    e = dict(row)
    e["variants"] = _variants(conn, experiment_id)
    e["history"] = [dict(r) for r in conn.execute(text(
        "SELECT from_status, to_status, changed_at, note FROM exp.status_history WHERE experiment_id = :id ORDER BY id"),
        {"id": experiment_id}).mappings()]
    counts = conn.execute(text("""
        SELECT v.variant_key,
               (SELECT count(*) FROM exp.assignments a WHERE a.experiment_id = v.experiment_id AND a.variant_key = v.variant_key) AS assigned,
               (SELECT count(*) FROM exp.exposures x WHERE x.experiment_id = v.experiment_id AND x.variant_key = v.variant_key) AS exposed
        FROM exp.variants v WHERE v.experiment_id = :id"""), {"id": experiment_id}).mappings().all()
    e["unit_counts"] = [dict(c) for c in counts]
    return clean(e)


def list_experiments(conn: Connection) -> list[dict[str, Any]]:
    rows = conn.execute(text("""
        SELECT e.experiment_id, e.name, e.status, e.primary_metric, e.started_at, e.ended_at, e.planned_end,
               (SELECT count(*) FROM exp.exposures x WHERE x.experiment_id = e.experiment_id) AS exposed_units,
               (SELECT recommendation FROM exp.analysis_runs r WHERE r.experiment_id = e.experiment_id ORDER BY id DESC LIMIT 1)
                   AS last_recommendation
        FROM exp.experiments e ORDER BY e.created_at DESC""")).mappings().all()
    return clean([dict(r) for r in rows])


def create_experiment(conn: Connection, body: ExperimentIn) -> dict[str, Any]:
    exists = conn.execute(text("SELECT 1 FROM exp.experiments WHERE experiment_id = :id"), {"id": body.experiment_id}).first()
    if exists:
        raise ExperimentError(409, f"experiment '{body.experiment_id}' already exists")
    data = body.model_dump(exclude={"variants"})
    cols = ", ".join(data)
    conn.execute(text(f"INSERT INTO exp.experiments ({cols}) VALUES ({', '.join(':' + c for c in data)})"), data)
    for v in body.variants:
        conn.execute(text("INSERT INTO exp.variants (experiment_id, variant_key, weight, is_control, description)"
                          " VALUES (:e, :k, :w, :c, :d)"),
                     {"e": body.experiment_id, "k": v.key, "w": v.weight, "c": v.is_control, "d": v.description})
    conn.execute(text("INSERT INTO exp.status_history (experiment_id, to_status, note) VALUES (:e, 'draft', 'created')"),
                 {"e": body.experiment_id})
    return get_experiment(conn, body.experiment_id)


EDITABLE_WHILE_RUNNING = {"description", "owner", "planned_end"}


def update_experiment(conn: Connection, experiment_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    e = get_experiment(conn, experiment_id)
    if e["status"] in ("stopped", "completed"):
        raise ExperimentError(409, "a finished experiment cannot be edited")
    if e["status"] == "running":
        illegal = set(changes) - EDITABLE_WHILE_RUNNING
        if illegal:
            raise ExperimentError(409, f"cannot change {sorted(illegal)} while running: changing allocation, metrics "
                                       f"or thresholds mid-flight invalidates the analysis (reassignment / p-hacking)")
    merged = {**{k: v for k, v in e.items() if k in ExperimentIn.model_fields}, **changes}
    merged["variants"] = changes.get("variants", e["variants"])
    body = ExperimentIn.model_validate(merged)
    data = body.model_dump(exclude={"variants", "experiment_id"})
    conn.execute(text(f"UPDATE exp.experiments SET {', '.join(f'{c} = :{c}' for c in data)}, updated_at = now()"
                      f" WHERE experiment_id = :experiment_id"), {**data, "experiment_id": experiment_id})
    if "variants" in changes:
        conn.execute(text("DELETE FROM exp.variants WHERE experiment_id = :e"), {"e": experiment_id})
        for v in body.variants:
            conn.execute(text("INSERT INTO exp.variants (experiment_id, variant_key, weight, is_control, description)"
                              " VALUES (:e, :k, :w, :c, :d)"),
                         {"e": experiment_id, "k": v.key, "w": v.weight, "c": v.is_control, "d": v.description})
    return get_experiment(conn, experiment_id)


def transition(conn: Connection, experiment_id: str, to_status: str, note: str | None = None,
               at: datetime | None = None) -> dict[str, Any]:
    e = get_experiment(conn, experiment_id)
    if to_status not in TRANSITIONS.get(e["status"], set()):
        raise ExperimentError(409, f"cannot move from '{e['status']}' to '{to_status}'")
    at = at or datetime.now(timezone.utc)
    sets = "status = :s, updated_at = now()"
    if to_status == "running":
        sets += ", started_at = :at"
    if to_status in ("stopped", "completed") and e["ended_at"] is None:
        sets += ", ended_at = :at"
    conn.execute(text(f"UPDATE exp.experiments SET {sets} WHERE experiment_id = :id"),
                 {"s": to_status, "at": at, "id": experiment_id})
    conn.execute(text("INSERT INTO exp.status_history (experiment_id, from_status, to_status, note, changed_at)"
                      " VALUES (:e, :f, :t, :n, :at)"),
                 {"e": experiment_id, "f": e["status"], "t": to_status, "n": note, "at": at})
    return get_experiment(conn, experiment_id)


def get_assignment(conn: Connection, experiment_id: str, unit_id: str) -> dict[str, Any]:
    """Deterministic assignment, persisted on first request so later config changes cannot move the unit."""
    e = conn.execute(text("SELECT status, traffic_fraction FROM exp.experiments WHERE experiment_id = :id"),
                     {"id": experiment_id}).mappings().first()
    if e is None:
        raise ExperimentError(404, f"experiment '{experiment_id}' not found")
    stored = conn.execute(text("SELECT variant_key, bucket, assigned_at FROM exp.assignments"
                               " WHERE experiment_id = :e AND unit_id = :u"), {"e": experiment_id, "u": unit_id}).mappings().first()
    if stored:
        return {"experiment_id": experiment_id, "unit_id": unit_id, "enrolled": True, "variant": stored["variant_key"],
                "bucket": stored["bucket"], "source": "stored", "assigned_at": stored["assigned_at"]}
    if e["status"] != "running":
        return {"experiment_id": experiment_id, "unit_id": unit_id, "enrolled": False, "variant": None,
                "reason": f"experiment is {e['status']}"}
    variants = [VariantSpec(v["key"], v["weight"]) for v in _variants(conn, experiment_id)]
    a = assign(experiment_id, unit_id, variants, e["traffic_fraction"])
    if not a.enrolled:
        return {"experiment_id": experiment_id, "unit_id": unit_id, "enrolled": False, "variant": None, "reason": a.reason}
    row = conn.execute(text("""
        INSERT INTO exp.assignments (experiment_id, unit_id, variant_key, bucket, assigned_at)
        VALUES (:e, :u, :v, :b, now())
        ON CONFLICT (experiment_id, unit_id) DO UPDATE SET experiment_id = EXCLUDED.experiment_id
        RETURNING variant_key, bucket, assigned_at"""),
                       {"e": experiment_id, "u": unit_id, "v": a.variant, "b": a.bucket}).mappings().one()
    return {"experiment_id": experiment_id, "unit_id": unit_id, "enrolled": True, "variant": row["variant_key"],
            "bucket": row["bucket"], "source": "hashed", "assigned_at": row["assigned_at"]}
