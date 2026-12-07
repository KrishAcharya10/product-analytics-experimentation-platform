"""Calendar activity metrics: DAU / WAU / MAU, stickiness, new vs returning users,
weekly growth accounting and session statistics.

Active user (all metrics): an identified user with ≥1 qualifying event that day
(every user event except the system-emitted experiment_exposure).
WAU / MAU are *rolling* 7- and 28-day distinct-user counts ending on each date.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.engine import Connection

from app.analytics.common import Filters, clean, frame, resolve_range, ts


def _rolling_distinct(df: pd.DataFrame, dates: pd.DatetimeIndex, window: int) -> np.ndarray:
    """Distinct users active within [d-window+1, d] for every d, in O(n log n).

    Each user's activity days are merged into coverage segments [a, last+window-1];
    a difference array over the date axis then counts overlapping segments."""
    if df.empty:
        return np.zeros(len(dates), dtype=int)
    d = df.sort_values(["user_id", "d"])
    day = (d["d"] - dates[0]).dt.days.to_numpy()
    uid = d["user_id"].to_numpy()
    new_seg = np.ones(len(d), dtype=bool)
    new_seg[1:] = (uid[1:] != uid[:-1]) | (day[1:] - day[:-1] >= window)
    seg = np.cumsum(new_seg)
    seg_start = pd.Series(day).groupby(seg).min().to_numpy()
    seg_end = pd.Series(day).groupby(seg).max().to_numpy() + window - 1
    n = len(dates)
    diff = np.zeros(n + window + 1, dtype=int)
    np.add.at(diff, np.clip(seg_start, 0, n + window), 1)
    np.add.at(diff, np.clip(seg_end + 1, 0, n + window), -1)
    return np.cumsum(diff)[:n]


def activity(conn: Connection, f: Filters) -> dict[str, Any]:
    start, end = resolve_range(conn, f, default_days=90)
    user_sql, params = f.user_sql("u")
    lookback = start - timedelta(days=27)
    params.update({"lb": lookback, "end": end})
    df = frame(conn, f"""
        SELECT d.user_id, d.activity_date AS d, d.n_sessions, (u.signup_date = d.activity_date) AS is_new
        FROM analytics.user_daily d JOIN core.users u ON u.user_id = d.user_id
        WHERE d.activity_date BETWEEN :lb AND :end {user_sql}""", params)
    dates = pd.date_range(lookback, end, freq="D")
    if df.empty:
        return clean({"start": start, "end": end, "daily": [], "growth_accounting": [], "sessions": {}})
    df["d"] = pd.to_datetime(df["d"])
    dau = df.groupby("d").size().reindex(dates, fill_value=0)
    new = df[df["is_new"]].groupby("d").size().reindex(dates, fill_value=0)
    wau = _rolling_distinct(df, dates, 7)
    mau = _rolling_distinct(df, dates, 28)
    keep = dates >= pd.Timestamp(start)
    daily = [{"date": d.date(), "dau": int(a), "new_users_active": int(n), "returning_users_active": int(a - n),
              "wau": int(w), "mau": int(m), "stickiness_dau_mau": (a / m) if m else None}
             for d, a, n, w, m, k in zip(dates, dau.values, new.values, wau, mau, keep) if k]

    # Weekly growth accounting on ISO weeks fully or partially inside the range.
    df["week"] = df["d"] - pd.to_timedelta(df["d"].dt.weekday, unit="D")
    wk = df.groupby(["user_id", "week"]).size().reset_index()[["user_id", "week"]]
    signup = frame(conn, "SELECT user_id, signup_date FROM core.users WHERE user_id = ANY(:ids)",
                   {"ids": wk["user_id"].unique().tolist()})
    signup["signup_week"] = pd.to_datetime(signup["signup_date"]) - pd.to_timedelta(pd.to_datetime(signup["signup_date"]).dt.weekday, unit="D")
    sw = signup.set_index("user_id")["signup_week"]
    by_user = wk.groupby("user_id")["week"].apply(lambda s: set(s))
    weeks = sorted(wk["week"].unique())
    ga = []
    for i, w in enumerate(weeks):
        if w < pd.Timestamp(start) - pd.Timedelta(days=6):
            continue
        prev = w - pd.Timedelta(days=7)
        active_now = set(wk.loc[wk["week"] == w, "user_id"])
        active_prev = set(wk.loc[wk["week"] == prev, "user_id"])
        new_u = {u for u in active_now if sw.get(u) == w}
        retained = (active_now & active_prev) - new_u
        resurrected = active_now - active_prev - new_u
        churned = active_prev - active_now
        ga.append({"week": pd.Timestamp(w).date(), "active": len(active_now), "new": len(new_u),
                   "retained": len(retained), "resurrected": len(resurrected), "churned": -len(churned),
                   "quick_ratio": ((len(new_u) + len(resurrected)) / len(churned)) if churned else None})
    # The first week has no "previous week" inside the lookback window in some cases; it is still valid
    # because the lookback starts 27 days earlier.

    params2 = dict(params, s=ts(start), e=ts(end + timedelta(days=1)))
    sess = frame(conn, f"""
        SELECT count(*) AS sessions, avg(s.duration_s) AS avg_duration_s,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY s.duration_s) AS median_duration_s,
               avg(s.n_events) AS avg_events, avg(s.has_purchase::int) AS purchase_session_rate,
               count(DISTINCT s.user_id) AS users
        FROM core.sessions s JOIN core.users u ON u.user_id = s.user_id
        WHERE s.started_at >= :s AND s.started_at < :e {user_sql}""", params2).iloc[0].to_dict()
    sess["sessions_per_active_user"] = (sess["sessions"] / sess["users"]) if sess["users"] else None
    by_device = frame(conn, f"""
        SELECT s.device_type, count(*) AS sessions, avg(s.duration_s) AS avg_duration_s,
               avg(s.has_purchase::int) AS purchase_session_rate
        FROM core.sessions s JOIN core.users u ON u.user_id = s.user_id
        WHERE s.started_at >= :s AND s.started_at < :e {user_sql}
        GROUP BY 1 ORDER BY 2 DESC""", params2).to_dict("records")
    return clean({"start": start, "end": end, "daily": daily, "growth_accounting": ga,
                  "sessions": sess, "sessions_by_device": by_device,
                  "definitions": {
                      "active_user": "identified user with ≥1 user event (experiment_exposure excluded)",
                      "wau_mau": "rolling 7 / 28-day distinct active users ending on the date",
                      "stickiness": "DAU / MAU (28-day)",
                      "growth_accounting": "new = signed up that ISO week; retained = active this and previous week; "
                                           "resurrected = active this week, not previous week, signed up earlier; "
                                           "churned = active previous week, not this week",
                  }})
