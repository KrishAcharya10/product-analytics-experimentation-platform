"""Feature adoption.

Adoption metrics describe *association*, not causation. Engaged users adopt more
features and also retain better, so a raw adopter-vs-non-adopter retention gap
mixes the feature's effect with selection. `adoption_vs_retention` therefore
reports the naive gap next to a gap stratified by early engagement (active days
in the first 14 days) and states explicitly that neither is a causal estimate;
only a randomised experiment can establish one.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.engine import Connection

from app.analytics.common import USER_DIMENSIONS, Filters, clean, data_bounds, frame, resolve_range, ts


def feature_adoption(conn: Connection, f: Filters, breakdown: str = "segment") -> dict[str, Any]:
    start, end = resolve_range(conn, f, default_days=90)
    user_sql, params = f.user_sql("u")
    params.update({"s": start, "e": end})
    use = frame(conn, f"""
        SELECT e.user_id, e.feature_name, e.event_date AS d, {USER_DIMENSIONS.get(breakdown, 'u.customer_segment')} AS grp
        FROM core.events e JOIN core.users u ON u.user_id = e.user_id
        WHERE e.event_name = 'feature_used' AND e.event_date <= :e {user_sql}""", params)
    active = frame(conn, f"""
        SELECT d.user_id, {USER_DIMENSIONS.get(breakdown, 'u.customer_segment')} AS grp
        FROM analytics.user_daily d JOIN core.users u ON u.user_id = d.user_id
        WHERE d.activity_date BETWEEN :s AND :e {user_sql} GROUP BY 1, 2""", params)
    n_active = len(active)
    if use.empty or n_active == 0:
        return clean({"start": start, "end": end, "features": [], "weekly_new_adopters": [], "by_group": []})
    use["d"] = pd.to_datetime(use["d"])
    s_ts, e_ts = pd.Timestamp(start), pd.Timestamp(end)
    first = use.groupby(["feature_name", "user_id"])["d"].min().rename("first_use").reset_index()
    in_period = use[(use["d"] >= s_ts) & (use["d"] <= e_ts)]

    features = []
    for feat, g in in_period.groupby("feature_name"):
        days_per_user = g.groupby("user_id")["d"].nunique()
        users = days_per_user.index
        fu = first[(first["feature_name"] == feat)].set_index("user_id")["first_use"]
        new_adopters = int(((fu >= s_ts) & (fu <= e_ts)).sum())
        # Feature retention: share of users using it in week w who use it again in week w+1.
        wk = g.assign(w=g["d"] - pd.to_timedelta(g["d"].dt.weekday, unit="D"))[["user_id", "w"]].drop_duplicates()
        nxt = wk.assign(w=wk["w"] - pd.Timedelta(days=7))
        weeks_complete = wk["w"] + pd.Timedelta(days=13) <= e_ts
        base = wk[weeks_complete]
        repeat_next = base.merge(nxt, on=["user_id", "w"]).shape[0]
        features.append({
            "feature": feat,
            "users_in_period": int(len(users)),
            "adoption_rate": len(users) / n_active,
            "new_adopters_in_period": new_adopters,
            "repeat_usage_rate": float((days_per_user >= 2).mean()),
            "uses_per_user": float(len(g) / len(users)),
            "active_days_per_user": float(days_per_user.mean()),
            "week_over_week_feature_retention": (repeat_next / len(base)) if len(base) else None,
        })
    features.sort(key=lambda r: -r["adoption_rate"])

    weekly = first.assign(week=first["first_use"] - pd.to_timedelta(first["first_use"].dt.weekday, unit="D"))
    weekly = weekly[(weekly["week"] >= s_ts - pd.Timedelta(days=6)) & (weekly["week"] <= e_ts)]
    weekly_new = (weekly.groupby(["week", "feature_name"]).size().unstack(fill_value=0).reset_index()
                  .rename(columns={"week": "week"}))
    weekly_new["week"] = weekly_new["week"].dt.date

    grp_active = active.groupby("grp").size()
    grp = (in_period.drop_duplicates(["feature_name", "user_id"]).groupby(["grp", "feature_name"]).size()
           .unstack(fill_value=0))
    by_group = []
    for gname, row in grp.iterrows():
        denom = grp_active.get(gname, 0)
        by_group.append({"group": gname, "active_users": int(denom),
                         **{feat: (int(v) / denom if denom else None) for feat, v in row.items()}})
    return clean({"start": start, "end": end, "active_users": n_active, "breakdown": breakdown,
                  "features": features, "weekly_new_adopters": weekly_new.to_dict("records"), "by_group": by_group,
                  "definitions": {
                      "adoption_rate": "users who used the feature in the period / active users in the period",
                      "repeat_usage_rate": "share of the period's feature users who used it on ≥2 distinct days",
                      "week_over_week_feature_retention": "of users using the feature in ISO week w, share using it again in week w+1 (complete weeks only)",
                  }})


def adoption_vs_retention(conn: Connection, f: Filters) -> dict[str, Any]:
    """Retention (active on days 28–55 after signup) for users who adopted each feature within
    their first 14 days vs those who did not, naive and stratified by early engagement."""
    _, data_end = data_bounds(conn)
    user_sql, params = f.user_sql("u")
    params.update({"cutoff": data_end - timedelta(days=56)})
    df = frame(conn, f"""
        WITH c AS (SELECT u.user_id, u.signup_date FROM core.users u WHERE u.signup_date <= :cutoff {user_sql}),
             early AS (SELECT c.user_id, count(*) AS early_days FROM c JOIN analytics.user_daily d
                       ON d.user_id = c.user_id AND d.activity_date - c.signup_date BETWEEN 0 AND 13 GROUP BY 1),
             later AS (SELECT DISTINCT c.user_id FROM c JOIN analytics.user_daily d
                       ON d.user_id = c.user_id AND d.activity_date - c.signup_date BETWEEN 28 AND 55)
        SELECT c.user_id, COALESCE(early.early_days, 0) AS early_days, (later.user_id IS NOT NULL) AS retained
        FROM c LEFT JOIN early USING (user_id) LEFT JOIN later USING (user_id)""", params)
    adopt = frame(conn, f"""
        SELECT e.user_id, e.feature_name FROM core.events e JOIN core.users u ON u.user_id = e.user_id
        WHERE e.event_name = 'feature_used' AND u.signup_date <= :cutoff AND e.event_date - u.signup_date BETWEEN 0 AND 13 {user_sql}
        GROUP BY 1, 2""", params)
    if df.empty:
        return clean({"features": []})
    # Users who never came back after day 0 cannot adopt anything; restrict to users active on ≥2 early days
    # so the comparison is between users who had an opportunity to adopt.
    df = df[df["early_days"] >= 2].copy()
    df["stratum"] = pd.cut(df["early_days"], bins=[1, 3, 6, 9, 14], labels=["2-3", "4-6", "7-9", "10-14"])
    out = []
    for feat, g in adopt.groupby("feature_name"):
        df["adopted"] = df["user_id"].isin(set(g["user_id"]))
        a, n = df[df["adopted"]], df[~df["adopted"]]
        if len(a) < 30 or len(n) < 30:
            continue
        naive = a["retained"].mean() - n["retained"].mean()
        # Stratified difference, weighted by the adopters' stratum distribution (ATT-style weighting).
        diffs, weights = [], []
        for s, gs in df.groupby("stratum", observed=True):
            ga, gn = gs[gs["adopted"]], gs[~gs["adopted"]]
            if len(ga) >= 10 and len(gn) >= 10:
                diffs.append(ga["retained"].mean() - gn["retained"].mean())
                weights.append(len(ga))
        strat = float(np.average(diffs, weights=weights)) if weights else None
        out.append({"feature": feat, "adopters": int(len(a)), "non_adopters": int(len(n)),
                    "retention_adopters": float(a["retained"].mean()), "retention_non_adopters": float(n["retained"].mean()),
                    "naive_difference": float(naive), "engagement_stratified_difference": strat,
                    "share_of_gap_explained_by_engagement": (1 - strat / naive) if (strat is not None and naive) else None})
    out.sort(key=lambda r: -(r["naive_difference"] or 0))
    return clean({"features": out, "population": "users signed up ≥56 days before the data end with ≥2 active days in their first 14 days",
                  "outcome": "active on any day 28–55 after signup",
                  "caveat": "Associational only. Stratifying on early engagement removes part of the selection bias "
                            "but not unobserved confounding; causal claims require a randomised experiment."})
