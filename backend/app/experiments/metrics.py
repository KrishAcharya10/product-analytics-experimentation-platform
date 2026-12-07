"""Experiment metric registry and the per-unit metric query.

Every metric is computed per randomisation unit (user) over the unit's metric
window: [first exposure, min(first exposure + metric_window_days, experiment end)).
Pre-exposure covariates for CUPED are measured over the 28 days *before* the
unit's first exposure, so they cannot be affected by the treatment.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pandas as pd
from sqlalchemy.engine import Connection

from app.analytics.common import frame


@dataclass(frozen=True)
class MetricDef:
    key: str
    label: str
    kind: str                       # binary | continuous | ratio
    column: str                     # per-unit column (numerator for ratio metrics)
    direction: str = "increase"     # which direction is good
    denominator: str | None = None  # ratio metrics only
    covariate: str | None = None    # pre-exposure covariate for CUPED (continuous only)
    description: str = ""


METRICS: dict[str, MetricDef] = {m.key: m for m in [
    MetricDef("purchase_conversion", "Purchase conversion", "binary", "purchased",
              description="share of exposed users with ≥1 purchase_completed in the metric window"),
    MetricDef("add_to_cart_conversion", "Add-to-cart conversion", "binary", "added_to_cart",
              description="share of exposed users with ≥1 add_to_cart in the metric window"),
    MetricDef("subscription_conversion", "Membership conversion", "binary", "subscribed",
              description="share of exposed users starting a membership in the metric window"),
    MetricDef("subscription_cancellation_rate", "Membership cancellation rate", "binary", "cancelled",
              direction="decrease", description="share of exposed users cancelling a membership in the metric window"),
    MetricDef("revenue_per_user", "Revenue per user", "continuous", "revenue", covariate="pre_revenue",
              description="USD revenue per exposed user in the metric window (zeros included)"),
    MetricDef("orders_per_user", "Orders per user", "continuous", "orders", covariate="pre_orders",
              description="orders per exposed user in the metric window"),
    MetricDef("sessions_per_user", "Sessions per user", "continuous", "sessions", covariate="pre_sessions",
              description="distinct sessions per exposed user in the metric window"),
    MetricDef("active_days_per_user", "Active days per user", "continuous", "active_days", covariate="pre_active_days",
              description="distinct active days per exposed user in the metric window"),
    MetricDef("average_order_value", "Average order value", "ratio", "revenue", denominator="orders",
              description="Σ revenue / Σ orders over exposed users (delta-method variance)"),
]}


def unit_metrics(conn: Connection, experiment_id: str, analysis_end: datetime, window_days: int) -> pd.DataFrame:
    return frame(conn, """
        WITH x AS (
            SELECT unit_id, variant_key, first_exposure_at, n_exposures, n_variant_conflicts,
                   LEAST(first_exposure_at + make_interval(days => :w), CAST(:end AS timestamptz)) AS window_end
            FROM exp.exposures WHERE experiment_id = :id AND first_exposure_at < :end),
        post AS (
            SELECT x.unit_id,
                   bool_or(e.event_name = 'purchase_completed') AS purchased,
                   bool_or(e.event_name = 'add_to_cart') AS added_to_cart,
                   bool_or(e.event_name = 'subscription_started') AS subscribed,
                   bool_or(e.event_name = 'subscription_cancelled') AS cancelled,
                   COALESCE(sum(e.revenue_usd) FILTER (WHERE e.event_name = 'purchase_completed'), 0) AS revenue,
                   count(*) FILTER (WHERE e.event_name = 'purchase_completed') AS orders,
                   count(DISTINCT e.session_id) FILTER (WHERE e.event_name <> 'experiment_exposure') AS sessions,
                   count(DISTINCT e.event_date) FILTER (WHERE e.event_name <> 'experiment_exposure') AS active_days
            FROM x JOIN core.events e ON e.user_id = x.unit_id
                 AND e.event_time >= x.first_exposure_at AND e.event_time < x.window_end
            GROUP BY x.unit_id),
        pre AS (
            SELECT x.unit_id, sum(d.revenue_usd) AS pre_revenue, sum(d.n_orders) AS pre_orders,
                   sum(d.n_sessions) AS pre_sessions, count(*) AS pre_active_days
            FROM x JOIN analytics.user_daily d ON d.user_id = x.unit_id
                 AND d.activity_date >= (x.first_exposure_at - interval '28 days')::date
                 AND d.activity_date < x.first_exposure_at::date
            GROUP BY x.unit_id)
        SELECT x.unit_id, x.variant_key, x.first_exposure_at, x.n_exposures, x.n_variant_conflicts,
               COALESCE(post.purchased, false)::int AS purchased, COALESCE(post.added_to_cart, false)::int AS added_to_cart,
               COALESCE(post.subscribed, false)::int AS subscribed, COALESCE(post.cancelled, false)::int AS cancelled,
               COALESCE(post.revenue, 0)::float AS revenue, COALESCE(post.orders, 0) AS orders,
               COALESCE(post.sessions, 0) AS sessions, COALESCE(post.active_days, 0) AS active_days,
               COALESCE(pre.pre_revenue, 0)::float AS pre_revenue, COALESCE(pre.pre_orders, 0) AS pre_orders,
               COALESCE(pre.pre_sessions, 0) AS pre_sessions, COALESCE(pre.pre_active_days, 0) AS pre_active_days
        FROM x LEFT JOIN post USING (unit_id) LEFT JOIN pre USING (unit_id)""",
                 {"id": experiment_id, "end": analysis_end, "w": window_days})
