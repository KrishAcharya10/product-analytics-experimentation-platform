"""Cohort retention.

Cohort retention answers "of the users who started in period P, what share came
back k periods later?" — a fixed denominator followed over *their own* time.
It is deliberately different from DAU/WAU/MAU (activity.py), which count whoever
is active on a calendar date regardless of when they started; a growing
acquisition rate can lift DAU while every cohort retains worse.

* Cohort anchor: signup time (acquisition cohort) or first occurrence of an event
  (first-activity cohort, e.g. first purchase).
* Period index k is measured relative to each user's own anchor date:
  day k = anchor + k days; week k = days [7k, 7k+6]; month k = days [30k, 30k+29].
* Classic (bounded) retention: user counted in period k if active in period k.
  Unbounded (rolling) retention: user counted in period k if active in period k OR later.
* A cohort cell is reported only when the period has fully elapsed for every member of
  the cohort (otherwise it is null and marked incomplete) — partial periods would bias
  recent cohorts downward.
* Retention curve: cohort-size-weighted mean over cohorts complete at k.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy.engine import Connection

from app.analytics.common import Filters, clean, data_bounds, frame, resolve_range

PERIOD_DAYS = {"day": 1, "week": 7, "month": 30}


class CohortRequest(BaseModel):
    cohort_type: Literal["acquisition", "first_event"] = "acquisition"
    anchor_event: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*$")
    return_event: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]*$",
                                     description="None = any qualifying activity")
    granularity: Literal["day", "week", "month"] = "week"
    periods: int = Field(default=12, ge=1, le=60)
    mode: Literal["classic", "unbounded"] = "classic"
    filters: Filters = Field(default_factory=Filters)


def _cohort_members(conn: Connection, req: CohortRequest, start, end) -> pd.DataFrame:
    user_sql, params = req.filters.user_sql("u")
    params.update({"start": start, "end": end})
    if req.cohort_type == "acquisition":
        sql = f"""SELECT u.user_id, u.signup_date AS anchor FROM core.users u
                  WHERE u.signup_date BETWEEN :start AND :end {user_sql}"""
    else:
        params["anchor_event"] = req.anchor_event or "purchase_completed"
        sql = f"""SELECT a.user_id, a.anchor FROM (
                      SELECT user_id, min(event_date) AS anchor FROM core.events
                      WHERE event_name = :anchor_event AND user_id IS NOT NULL GROUP BY user_id) a
                  JOIN core.users u ON u.user_id = a.user_id
                  WHERE a.anchor BETWEEN :start AND :end {user_sql}"""
    return frame(conn, sql, params)


def _activity(conn: Connection, req: CohortRequest, start, horizon_end) -> pd.DataFrame:
    params = {"start": start, "hend": horizon_end}
    if req.return_event is None:
        sql = "SELECT user_id, activity_date AS d FROM analytics.user_daily WHERE activity_date BETWEEN :start AND :hend"
    else:
        params["ev"] = req.return_event
        sql = """SELECT DISTINCT user_id, event_date AS d FROM core.events
                 WHERE event_name = :ev AND user_id IS NOT NULL AND event_date BETWEEN :start AND :hend"""
    return frame(conn, sql, params)


def retention(conn: Connection, req: CohortRequest) -> dict[str, Any]:
    start, end = resolve_range(conn, req.filters, default_days=180)
    _, data_end = data_bounds(conn)
    L = PERIOD_DAYS[req.granularity]
    members = _cohort_members(conn, req, start, end)
    empty = {"definition": _definition(req), "start": start, "end": end, "cohorts": [], "curve": []}
    if members.empty:
        return clean(empty)
    members["anchor"] = pd.to_datetime(members["anchor"])
    horizon_end = min(data_end, end + timedelta(days=L * (req.periods + 1)))
    act = _activity(conn, req, start, horizon_end)
    act["d"] = pd.to_datetime(act["d"])

    m = act.merge(members, on="user_id")
    m = m[m["d"] >= m["anchor"]]
    m["k"] = ((m["d"] - m["anchor"]).dt.days // L).astype(int)
    m = m[m["k"] <= req.periods].drop_duplicates(["user_id", "k"])

    # Calendar cohort label: signup day / ISO week (Monday) / calendar month.
    if req.granularity == "day":
        members["cohort"] = members["anchor"]
    elif req.granularity == "week":
        members["cohort"] = members["anchor"] - pd.to_timedelta(members["anchor"].dt.weekday, unit="D")
    else:
        members["cohort"] = members["anchor"].dt.to_period("M").dt.to_timestamp()
    cohort_of = members.set_index("user_id")["cohort"]
    last_anchor = members.groupby("cohort")["anchor"].max()
    sizes = members.groupby("cohort").size()

    if req.mode == "unbounded":
        maxk = m.groupby("user_id")["k"].max()
        recs = [(u, k) for u, mk in maxk.items() for k in range(0, mk + 1)]
        m = pd.DataFrame(recs, columns=["user_id", "k"]) if recs else pd.DataFrame(columns=["user_id", "k"])
    m["cohort"] = m["user_id"].map(cohort_of)
    counts = m.groupby(["cohort", "k"]).size()

    data_end_ts = pd.Timestamp(data_end)
    cohorts, curve_num, curve_den = [], np.zeros(req.periods + 1), np.zeros(req.periods + 1)
    for c in sorted(sizes.index):
        size = int(sizes[c])
        cells = []
        for k in range(req.periods + 1):
            complete = last_anchor[c] + pd.Timedelta(days=L * (k + 1) - 1) <= data_end_ts
            retained = int(counts.get((c, k), 0))
            cells.append({"period": k, "retained": retained if complete else None,
                          "rate": (retained / size) if complete else None, "complete": bool(complete)})
            if complete:
                curve_num[k] += retained
                curve_den[k] += size
        cohorts.append({"cohort": c.date().isoformat(), "size": size, "periods": cells})
    curve = [{"period": k, "rate": (curve_num[k] / curve_den[k]) if curve_den[k] else None,
              "cohort_users": int(curve_den[k])} for k in range(req.periods + 1)]
    return clean({"definition": _definition(req), "start": start, "end": end, "data_end": data_end,
                  "cohorts": cohorts, "curve": curve})


def _definition(req: CohortRequest) -> dict[str, Any]:
    return {
        "cohort_type": req.cohort_type,
        "anchor": "signup date" if req.cohort_type == "acquisition" else f"first {req.anchor_event or 'purchase_completed'}",
        "return_event": req.return_event or "any qualifying activity (all user events except experiment_exposure)",
        "granularity": req.granularity, "period_days": PERIOD_DAYS[req.granularity], "mode": req.mode,
        "note": "Cohort retention follows a fixed group of users over their own lifetime; it is not DAU/MAU.",
    }
