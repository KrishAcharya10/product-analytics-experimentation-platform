"""Ordered conversion funnels with a conversion window.

Definition (documented in docs/ANALYTICS_METHODOLOGY.md):

* An actor (identified user, or anonymous visitor before identification) *enters*
  the funnel at their FIRST step-1 event inside [start, end].
* Step k is reached if the actor performs step k's event at or after the time
  they reached step k-1, and no later than entry time + conversion window.
  Steps must happen in order; intermediate unrelated events are allowed.
* Only the first entry is evaluated (a later, separate attempt by the same actor
  does not count) — this is the "unique conversion" convention.
* Attribution: breakdowns by channel / campaign / segment / region / device use the
  user's first-touch acquisition attributes; `entry_device` uses the device of the
  entry event itself. Anonymous actors have no first-touch attributes and are
  reported as 'anonymous' (and excluded whenever user filters are applied).
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy.engine import Connection

from app.analytics.common import USER_DIMENSIONS, Filters, clean, previous_period, resolve_range, rows, ts


class FunnelStep(BaseModel):
    event_name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    label: str | None = None
    property_filter: dict[str, Any] | None = None


class FunnelRequest(BaseModel):
    steps: list[FunnelStep] = Field(min_length=2, max_length=10)
    window_days: int = Field(default=7, ge=1, le=90)
    breakdown: Literal["channel", "campaign", "segment", "region", "device", "entry_device"] | None = None
    compare_previous: bool = False
    filters: Filters = Field(default_factory=Filters)

    @field_validator("steps")
    @classmethod
    def _labels(cls, v: list[FunnelStep]) -> list[FunnelStep]:
        for s in v:
            s.label = s.label or s.event_name
        return v


DEFAULT_FUNNEL = [
    FunnelStep(event_name="user_signed_up", label="Sign up"),
    FunnelStep(event_name="product_viewed", label="Product view"),
    FunnelStep(event_name="add_to_cart", label="Add to cart"),
    FunnelStep(event_name="checkout_started", label="Checkout"),
    FunnelStep(event_name="purchase_completed", label="Purchase"),
]


def _build_sql(req: FunnelRequest) -> tuple[str, dict[str, Any]]:
    f = req.filters
    user_sql, params = f.user_sql("u")
    join_users = "JOIN core.users u ON u.user_id = e.user_id" if f.has_user_filters() else ""
    params["w"] = req.window_days
    ctes = []
    s0 = req.steps[0]
    params["e1"] = s0.event_name
    pf = ""
    if s0.property_filter:
        params["p1"] = json.dumps(s0.property_filter)
        pf = " AND e.properties @> CAST(:p1 AS jsonb)"
    ctes.append(f"""s1 AS (
        SELECT DISTINCT ON (e.actor_id) e.actor_id, e.user_id, e.event_time AS t1, e.device_type AS entry_device
        FROM core.events e {join_users}
        WHERE e.event_name = :e1 AND e.event_time >= :start AND e.event_time < :end_excl {pf} {user_sql}
        ORDER BY e.actor_id, e.event_time)""")
    for k, st in enumerate(req.steps[1:], start=2):
        params[f"e{k}"] = st.event_name
        pf = ""
        if st.property_filter:
            params[f"p{k}"] = json.dumps(st.property_filter)
            pf = f" AND e.properties @> CAST(:p{k} AS jsonb)"
        ctes.append(f"""s{k} AS (
        SELECT p.actor_id, min(e.event_time) AS t{k}
        FROM s{k - 1} p JOIN s1 ON s1.actor_id = p.actor_id
        JOIN core.events e ON e.actor_id = p.actor_id AND e.event_name = :e{k}
             AND e.event_time >= p.t{k - 1} AND e.event_time <= s1.t1 + make_interval(days => :w) {pf}
        GROUP BY p.actor_id)""")
    if req.breakdown is None:
        dim = "'all'"
    elif req.breakdown == "entry_device":
        dim = "s1.entry_device"
    else:
        dim = f"COALESCE({USER_DIMENSIONS[req.breakdown]}, 'anonymous')"
    n = len(req.steps)
    selects = [f"count(s{k}.actor_id) AS n{k}" for k in range(1, n + 1)]
    for k in range(2, n + 1):
        delta = f"extract(epoch FROM s{k}.t{k} - s{k - 1}.t{k - 1})"
        selects.append(f"percentile_cont(0.5) WITHIN GROUP (ORDER BY {delta}) AS med{k}")
        selects.append(f"percentile_cont(0.9) WITHIN GROUP (ORDER BY {delta}) AS p90_{k}")
        selects.append(f"avg({delta}) AS avg{k}")
    joins = " ".join(f"LEFT JOIN s{k} ON s{k}.actor_id = s1.actor_id" for k in range(2, n + 1))
    sql = (f"WITH {', '.join(ctes)} SELECT {dim} AS dim, {', '.join(selects)} FROM s1 {joins}"
           f" LEFT JOIN core.users u ON u.user_id = s1.user_id GROUP BY 1 ORDER BY 2 DESC")
    return sql, params


def _shape(req: FunnelRequest, r: dict[str, Any]) -> dict[str, Any]:
    n = len(req.steps)
    steps = []
    first = r["n1"] or 0
    for k in range(1, n + 1):
        cnt = r[f"n{k}"] or 0
        prev = r[f"n{k - 1}"] if k > 1 else cnt
        steps.append({
            "step": k, "label": req.steps[k - 1].label, "event_name": req.steps[k - 1].event_name,
            "users": cnt,
            "conversion_from_previous": (cnt / prev) if prev else None,
            "conversion_from_start": (cnt / first) if first else None,
            "drop_off": (prev - cnt) if k > 1 else 0,
            "drop_off_rate": ((prev - cnt) / prev) if (k > 1 and prev) else None,
            "median_time_from_previous_s": r.get(f"med{k}"),
            "p90_time_from_previous_s": r.get(f"p90_{k}"),
            "mean_time_from_previous_s": r.get(f"avg{k}"),
        })
    return {"entered": first, "converted": r[f"n{n}"] or 0,
            "overall_conversion": (r[f"n{n}"] / first) if first else None, "steps": steps}


def _total(req: FunnelRequest, groups: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine breakdown groups: counts add up; time percentiles cannot be summed, so they are
    taken from a separate un-broken-down query by the caller when needed."""
    n = len(req.steps)
    tot = {f"n{k}": sum(g[f"n{k}"] or 0 for g in groups) for k in range(1, n + 1)}
    return tot


def run_funnel(conn: Connection, req: FunnelRequest) -> dict[str, Any]:
    start, end = resolve_range(conn, req.filters, default_days=60)

    def compute(s: date, e: date) -> dict[str, Any]:
        sql, params = _build_sql(req.model_copy(update={"breakdown": None}))
        params.update({"start": ts(s), "end_excl": ts(e + timedelta(days=1))})
        overall_rows = rows(conn, sql, params)
        overall = _shape(req, overall_rows[0]) if overall_rows else _shape(req, {f"n{k}": 0 for k in range(1, 11)})
        out = {"start": s, "end": e, **overall}
        if req.breakdown:
            sql, params = _build_sql(req)
            params.update({"start": ts(s), "end_excl": ts(e + timedelta(days=1))})
            out["breakdown"] = [{"group": g["dim"], **_shape(req, g)} for g in rows(conn, sql, params)]
        return out

    result: dict[str, Any] = {"definition": {
        "steps": [s.model_dump() for s in req.steps], "window_days": req.window_days,
        "ordering": "strict (each step at or after the previous step)",
        "entry": "first step-1 event per actor inside the date range",
        "breakdown": req.breakdown, "attribution": "entry event" if req.breakdown == "entry_device" else "first-touch user attributes",
    }, "current": compute(start, end)}
    if req.compare_previous:
        ps, pe = previous_period(start, end)
        result["previous"] = compute(ps, pe)
    # Conversion windows that extend past the end of the data are truncated: flag it.
    from app.analytics.common import data_bounds
    _, data_end = data_bounds(conn)
    result["window_truncated"] = (end + timedelta(days=req.window_days)) > data_end
    return clean(result)
