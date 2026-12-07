"""Revenue analytics. Every definition is listed in docs/METRIC_DEFINITIONS.md.

* Revenue              sum of order revenue (USD, fixed FX), orders deduplicated by order_id
* AOV                  revenue / orders
* ARPU                 revenue / active users in the period
* ARPPU                revenue / buyers (paying users) in the period
* Realised LTV(N)      mean cumulative revenue per user in their first N days, only for users
                       observed for at least N days (no extrapolation)
* Heuristic LTV        monthly revenue per buyer × gross margin / monthly buyer churn — shown only as
                       a rough cross-check because it assumes constant churn and spend
* MRR                  sum of monthly-normalised prices of memberships active at month end
                       (annual price / 12)
* Subscription churn   memberships cancelled in month / memberships active at start of month
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import pandas as pd
from sqlalchemy.engine import Connection

from app.analytics.common import USER_DIMENSIONS, Filters, clean, data_bounds, frame, resolve_range, safe_div

GROSS_MARGIN = 0.30   # documented assumption for heuristic LTV


def revenue(conn: Connection, f: Filters, ltv_days: int = 90) -> dict[str, Any]:
    start, end = resolve_range(conn, f, default_days=180)
    _, data_end = data_bounds(conn)
    user_sql, params = f.user_sql("u")
    params.update({"start": start, "end": end})

    monthly = frame(conn, f"""
        WITH o AS (SELECT date_trunc('month', o.order_date)::date AS month, count(*) AS orders,
                          count(DISTINCT o.user_id) AS buyers, sum(o.revenue_usd) AS revenue
                   FROM core.orders o JOIN core.users u ON u.user_id = o.user_id
                   WHERE o.order_date BETWEEN :start AND :end {user_sql} GROUP BY 1),
             a AS (SELECT date_trunc('month', d.activity_date)::date AS month, count(DISTINCT d.user_id) AS active_users
                   FROM analytics.user_daily d JOIN core.users u ON u.user_id = d.user_id
                   WHERE d.activity_date BETWEEN :start AND :end {user_sql} GROUP BY 1)
        SELECT a.month, a.active_users, COALESCE(o.orders, 0) orders, COALESCE(o.buyers, 0) buyers,
               COALESCE(o.revenue, 0) revenue
        FROM a LEFT JOIN o USING (month) ORDER BY 1""", params)
    monthly["aov"] = monthly["revenue"] / monthly["orders"].where(monthly["orders"] > 0)
    monthly["arpu"] = monthly["revenue"] / monthly["active_users"].where(monthly["active_users"] > 0)
    monthly["arppu"] = monthly["revenue"] / monthly["buyers"].where(monthly["buyers"] > 0)
    monthly["buyer_conversion"] = monthly["buyers"] / monthly["active_users"].where(monthly["active_users"] > 0)

    tot = frame(conn, f"""
        SELECT count(*) orders, count(DISTINCT o.user_id) buyers, COALESCE(sum(o.revenue_usd), 0) revenue
        FROM core.orders o JOIN core.users u ON u.user_id = o.user_id
        WHERE o.order_date BETWEEN :start AND :end {user_sql}""", params).iloc[0].to_dict()
    active = frame(conn, f"""SELECT count(DISTINCT d.user_id) n FROM analytics.user_daily d
                             JOIN core.users u ON u.user_id = d.user_id
                             WHERE d.activity_date BETWEEN :start AND :end {user_sql}""", params).iloc[0]["n"]
    totals = {"revenue": tot["revenue"], "orders": tot["orders"], "buyers": tot["buyers"], "active_users": active,
              "aov": safe_div(tot["revenue"], tot["orders"]), "arpu": safe_div(tot["revenue"], active),
              "arppu": safe_div(tot["revenue"], tot["buyers"])}

    by_dim = {}
    for dim in ("channel", "segment", "device", "region"):
        col = USER_DIMENSIONS[dim]
        d = frame(conn, f"""
            SELECT {col} AS grp, count(*) AS orders, count(DISTINCT o.user_id) AS buyers, sum(o.revenue_usd) AS revenue
            FROM core.orders o JOIN core.users u ON u.user_id = o.user_id
            WHERE o.order_date BETWEEN :start AND :end {user_sql} GROUP BY 1 ORDER BY revenue DESC""", params)
        d["aov"] = d["revenue"] / d["orders"]
        d["share_of_revenue"] = d["revenue"] / d["revenue"].sum() if len(d) else None
        by_dim[dim] = d.to_dict("records")

    return clean({"start": start, "end": end, "totals": totals, "monthly": monthly.to_dict("records"),
                  "by_dimension": by_dim, "ltv": ltv(conn, f, ltv_days, data_end),
                  "subscriptions": subscriptions(conn, f, start, end)})


def ltv(conn: Connection, f: Filters, horizon_days: int, data_end) -> dict[str, Any]:
    """Realised cumulative revenue per user by days since signup, per acquisition channel."""
    user_sql, params = f.user_sql("u")
    params.update({"h": horizon_days, "cutoff": data_end - timedelta(days=horizon_days)})
    curve = frame(conn, f"""
        WITH cohort AS (SELECT u.user_id, u.acquisition_channel AS channel, u.signup_date FROM core.users u
                        WHERE u.signup_date <= :cutoff {user_sql}),
             rev AS (SELECT c.channel, (o.order_date - c.signup_date) / 30 AS m, sum(o.revenue_usd) r
                     FROM cohort c JOIN core.orders o ON o.user_id = c.user_id
                     WHERE o.order_date - c.signup_date < :h GROUP BY 1, 2),
             n AS (SELECT channel, count(*) users FROM cohort GROUP BY 1)
        SELECT n.channel, n.users, rev.m AS month_index, COALESCE(rev.r, 0) AS revenue
        FROM n LEFT JOIN rev USING (channel) ORDER BY 1, 3""", params)
    out = []
    for ch, g in curve.groupby("channel"):
        users = int(g["users"].iloc[0])
        g = g.dropna(subset=["month_index"]).sort_values("month_index")
        cum, pts = 0.0, []
        for m in range(0, (horizon_days + 29) // 30):
            cum += float(g.loc[g["month_index"] == m, "revenue"].sum())
            pts.append({"days": min((m + 1) * 30, horizon_days), "cumulative_revenue_per_user": cum / users})
        out.append({"channel": ch, "users": users, "ltv": cum / users, "curve": pts})
    out.sort(key=lambda r: -r["ltv"])

    # Heuristic LTV cross-check: monthly revenue per buyer × margin / monthly buyer churn.
    h = frame(conn, f"""
        WITH m AS (SELECT o.user_id, date_trunc('month', o.order_date)::date AS month, sum(o.revenue_usd) r
                   FROM core.orders o JOIN core.users u ON u.user_id = o.user_id WHERE true {user_sql} GROUP BY 1, 2)
        SELECT avg(r) AS revenue_per_buyer_month,
               1 - avg(CASE WHEN EXISTS (SELECT 1 FROM m m2 WHERE m2.user_id = m.user_id
                                         AND m2.month = (m.month + interval '1 month')::date) THEN 1.0 ELSE 0.0 END)
                   AS monthly_buyer_churn
        FROM m WHERE m.month < date_trunc('month', CAST(:de AS date))""", dict(params, de=data_end)).iloc[0].to_dict()
    heuristic = None
    if h["monthly_buyer_churn"]:
        heuristic = h["revenue_per_buyer_month"] * GROSS_MARGIN / h["monthly_buyer_churn"]
    return {"horizon_days": horizon_days, "by_channel": out,
            "heuristic": {"revenue_per_buyer_month": h["revenue_per_buyer_month"],
                          "monthly_buyer_churn": h["monthly_buyer_churn"], "gross_margin": GROSS_MARGIN,
                          "ltv_gross_profit": heuristic,
                          "caveat": "assumes constant spend and churn; buyer churn = buyers in month m with no order in m+1"}}


def subscriptions(conn: Connection, f: Filters, start, end) -> dict[str, Any]:
    user_sql, params = f.user_sql("u")
    params.update({"start": start, "end": end})
    df = frame(conn, f"""
        WITH months AS (SELECT generate_series(date_trunc('month', CAST(:start AS date)),
                                               date_trunc('month', CAST(:end AS date)), interval '1 month')::date AS m),
             s AS (SELECT s.*, CASE WHEN s.billing_period = 'annual' THEN s.price_usd / 12 ELSE s.price_usd END AS mrr
                   FROM core.subscriptions s JOIN core.users u ON u.user_id = s.user_id
                   WHERE s.started_at IS NOT NULL {user_sql})
        SELECT months.m AS month,
          (SELECT COALESCE(sum(mrr), 0) FROM s WHERE s.started_at < months.m + interval '1 month'
                AND (s.cancelled_at IS NULL OR s.cancelled_at >= months.m + interval '1 month')) AS mrr_end,
          (SELECT count(*) FROM s WHERE s.started_at < months.m + interval '1 month'
                AND (s.cancelled_at IS NULL OR s.cancelled_at >= months.m + interval '1 month')) AS subscribers_end,
          (SELECT count(*) FROM s WHERE s.started_at < months.m
                AND (s.cancelled_at IS NULL OR s.cancelled_at >= months.m)) AS subscribers_start,
          (SELECT COALESCE(sum(mrr), 0) FROM s WHERE s.started_at >= months.m AND s.started_at < months.m + interval '1 month') AS new_mrr,
          (SELECT COALESCE(sum(mrr), 0) FROM s WHERE s.cancelled_at >= months.m AND s.cancelled_at < months.m + interval '1 month'
                AND s.started_at < months.m) AS churned_mrr,
          (SELECT count(*) FROM s WHERE s.cancelled_at >= months.m AND s.cancelled_at < months.m + interval '1 month'
                AND s.started_at < months.m) AS cancelled_from_start
        FROM months ORDER BY 1""", params)
    df["subscription_churn_rate"] = df["cancelled_from_start"] / df["subscribers_start"].where(df["subscribers_start"] > 0)
    plans = frame(conn, f"""
        SELECT s.plan, s.billing_period, count(*) AS subscriptions, count(*) FILTER (WHERE s.cancelled_at IS NULL) AS active
        FROM core.subscriptions s JOIN core.users u ON u.user_id = s.user_id WHERE s.started_at IS NOT NULL {user_sql}
        GROUP BY 1, 2 ORDER BY 3 DESC""", params)
    return {"monthly": df.to_dict("records"), "plans": plans.to_dict("records"),
            "definitions": {"mrr": "monthly-normalised price of memberships active at month end (annual/12)",
                            "churn_rate": "memberships cancelled during the month that were active at its start / active at start",
                            "note": "the final month may be partial"}}


def campaigns(conn: Connection, f: Filters, value_days: int = 90) -> dict[str, Any]:
    """Which acquisition campaigns bring valuable customers? Users are grouped by signup campaign and
    measured over a fixed window after signup, so older campaigns are not favoured by longer exposure."""
    start, end = resolve_range(conn, f, default_days=365)
    _, data_end = data_bounds(conn)
    user_sql, params = f.user_sql("u")
    cutoff = min(end, data_end - timedelta(days=value_days))
    params.update({"start": start, "cutoff": cutoff, "vd": value_days})
    df = frame(conn, f"""
        WITH c AS (SELECT u.user_id, u.acquisition_channel, u.campaign, u.signup_date FROM core.users u
                   WHERE u.signup_date BETWEEN :start AND :cutoff AND u.signup_source = 'event' {user_sql}),
             o AS (SELECT c.user_id, count(*) orders, sum(o.revenue_usd) revenue, min(o.order_date - c.signup_date) first_order_day
                   FROM c JOIN core.orders o ON o.user_id = c.user_id AND o.order_date - c.signup_date < :vd GROUP BY 1),
             r AS (SELECT DISTINCT c.user_id FROM c JOIN analytics.user_daily d ON d.user_id = c.user_id
                   AND d.activity_date - c.signup_date BETWEEN 28 AND 55)
        SELECT c.acquisition_channel AS channel, c.campaign, count(*) AS users,
               avg((o.user_id IS NOT NULL)::int) AS buyer_rate,
               avg((o.first_order_day < 30)::int) FILTER (WHERE true) AS purchase_within_30d,
               COALESCE(sum(o.revenue), 0) / count(*) AS revenue_per_user,
               avg((r.user_id IS NOT NULL)::int) AS retention_week_4_7
        FROM c LEFT JOIN o USING (user_id) LEFT JOIN r USING (user_id)
        GROUP BY 1, 2 ORDER BY revenue_per_user DESC""", params)
    df["purchase_within_30d"] = df["purchase_within_30d"].fillna(0)
    return clean({"start": start, "signup_cutoff": cutoff, "value_window_days": value_days,
                  "campaigns": df.to_dict("records"),
                  "definition": f"users who signed up between start and cutoff; revenue_per_user = revenue in first "
                                f"{value_days} days / users; retention_week_4_7 = active on days 28–55 after signup"})
