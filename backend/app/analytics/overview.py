"""Executive overview: headline KPIs for a period against the preceding period of equal length."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy.engine import Connection

from app.analytics.common import Filters, clean, frame, pct_change, previous_period, resolve_range, safe_div, ts


def _kpis(conn: Connection, f: Filters, s: date, e: date) -> dict[str, Any]:
    user_sql, params = f.user_sql("u")
    params.update({"s": s, "e": e, "ts": ts(s), "te": ts(e + timedelta(days=1))})
    a = frame(conn, f"""
        SELECT count(DISTINCT d.user_id) AS active_users, COALESCE(sum(d.n_sessions), 0) AS sessions,
               count(DISTINCT d.user_id) FILTER (WHERE d.n_orders > 0) AS buyers
        FROM analytics.user_daily d JOIN core.users u ON u.user_id = d.user_id
        WHERE d.activity_date BETWEEN :s AND :e {user_sql}""", params).iloc[0].to_dict()
    o = frame(conn, f"""
        SELECT count(*) AS orders, COALESCE(sum(o.revenue_usd), 0) AS revenue
        FROM core.orders o JOIN core.users u ON u.user_id = o.user_id
        WHERE o.order_date BETWEEN :s AND :e {user_sql}""", params).iloc[0].to_dict()
    n = frame(conn, f"SELECT count(*) AS new_users FROM core.users u WHERE u.signup_date BETWEEN :s AND :e {user_sql}",
              params).iloc[0].to_dict()
    mrr = frame(conn, f"""
        SELECT COALESCE(sum(CASE WHEN s.billing_period = 'annual' THEN s.price_usd / 12 ELSE s.price_usd END), 0) AS mrr,
               count(*) AS subscribers
        FROM core.subscriptions s JOIN core.users u ON u.user_id = s.user_id
        WHERE s.started_at < :te AND (s.cancelled_at IS NULL OR s.cancelled_at >= :te) {user_sql}""", params).iloc[0].to_dict()
    k = {**a, **o, **n, **mrr}
    k["arpu"] = safe_div(k["revenue"], k["active_users"])
    k["aov"] = safe_div(k["revenue"], k["orders"])
    k["buyer_conversion"] = safe_div(k["buyers"], k["active_users"])
    k["avg_dau"] = frame(conn, f"""
        SELECT avg(c) AS v FROM (SELECT d.activity_date, count(*) c FROM analytics.user_daily d
        JOIN core.users u ON u.user_id = d.user_id WHERE d.activity_date BETWEEN :s AND :e {user_sql} GROUP BY 1) x""",
                       params).iloc[0]["v"]
    return k


def overview(conn: Connection, f: Filters) -> dict[str, Any]:
    start, end = resolve_range(conn, f, default_days=30)
    ps, pe = previous_period(start, end)
    cur, prev = _kpis(conn, f, start, end), _kpis(conn, f, ps, pe)
    kpis = [{"key": k, "current": cur[k], "previous": prev[k], "change": pct_change(cur[k], prev[k])} for k in cur]
    user_sql, params = f.user_sql("u")
    params.update({"s": start, "e": end})
    daily = frame(conn, f"""
        WITH a AS (SELECT d.activity_date AS date, count(*) AS active_users, sum(d.revenue_usd) AS revenue,
                          sum(d.n_orders) AS orders
                   FROM analytics.user_daily d JOIN core.users u ON u.user_id = d.user_id
                   WHERE d.activity_date BETWEEN :s AND :e {user_sql} GROUP BY 1),
             n AS (SELECT u.signup_date AS date, count(*) AS new_users FROM core.users u
                   WHERE u.signup_date BETWEEN :s AND :e {user_sql} GROUP BY 1)
        SELECT a.*, COALESCE(n.new_users, 0) AS new_users FROM a LEFT JOIN n USING (date) ORDER BY 1""", params)
    channels = frame(conn, f"""
        SELECT u.acquisition_channel AS channel, count(DISTINCT u.user_id) FILTER (WHERE u.signup_date BETWEEN :s AND :e) AS new_users,
               COALESCE(sum(o.revenue_usd), 0) AS revenue
        FROM core.users u LEFT JOIN core.orders o ON o.user_id = u.user_id AND o.order_date BETWEEN :s AND :e
        WHERE true {user_sql} GROUP BY 1 ORDER BY revenue DESC""", params)
    return clean({"start": start, "end": end, "previous_start": ps, "previous_end": pe, "kpis": kpis,
                  "daily": daily.to_dict("records"), "channels": channels.to_dict("records")})
