"""Shared helpers for analytical queries: filters, date ranges, row conversion."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.engine import Connection

USER_DIMENSIONS = {
    "channel": "u.acquisition_channel",
    "campaign": "u.campaign",
    "segment": "u.customer_segment",
    "region": "u.region",
    "device": "u.device_type",
}
Dimension = Literal["channel", "campaign", "segment", "region", "device"]


class Filters(BaseModel):
    """User-level filters. Attributes are first-touch (taken from the signup event,
    or inferred from first activity when the signup event is missing)."""

    start: date | None = None
    end: date | None = None
    channel: list[str] = Field(default_factory=list)
    campaign: list[str] = Field(default_factory=list)
    segment: list[str] = Field(default_factory=list)
    region: list[str] = Field(default_factory=list)
    device: list[str] = Field(default_factory=list)

    def has_user_filters(self) -> bool:
        return any(getattr(self, d) for d in USER_DIMENSIONS)

    def user_sql(self, alias: str = "u") -> tuple[str, dict[str, Any]]:
        clauses, params = [], {}
        for dim, col in USER_DIMENSIONS.items():
            vals = getattr(self, dim)
            if vals:
                clauses.append(f"{col.replace('u.', alias + '.')} = ANY(:f_{dim})")
                params[f"f_{dim}"] = list(vals)
        return (" AND " + " AND ".join(clauses)) if clauses else "", params


def data_bounds(conn: Connection) -> tuple[date, date]:
    """First and last *complete* day of data. Trailing days with under half the median volume of the
    preceding week (sessions spilling past midnight, data still arriving) are excluded, so default ranges
    and charts do not end in an artificial cliff. Explicit date filters can still include them."""
    row = conn.execute(text("SELECT min(metric_date), max(metric_date) FROM analytics.daily_metrics")).one()
    if row[0] is None:
        today = datetime.now(timezone.utc).date()
        return today, today
    tail = [(r[0], r[1]) for r in conn.execute(text(
        "SELECT metric_date, events FROM analytics.daily_metrics ORDER BY metric_date DESC LIMIT 10"))]
    end = row[1]
    while len(tail) >= 8:
        prev = sorted(n for _, n in tail[1:8])
        if tail[0][1] >= 0.5 * prev[len(prev) // 2]:
            break
        tail.pop(0)
        end = tail[0][0]
    return row[0], end


def resolve_range(conn: Connection, f: Filters, default_days: int = 90) -> tuple[date, date]:
    lo, hi = data_bounds(conn)
    end = min(f.end or hi, hi)
    start = f.start or max(lo, end - timedelta(days=default_days - 1))
    if start > end:
        start = end
    return start, end


def previous_period(start: date, end: date) -> tuple[date, date]:
    n = (end - start).days + 1
    return start - timedelta(days=n), start - timedelta(days=1)


def ts(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def rows(conn: Connection, sql: str, params: dict | None = None) -> list[dict[str, Any]]:
    return [clean(dict(r)) for r in conn.execute(text(sql), params or {}).mappings().all()]


def frame(conn: Connection, sql: str, params: dict | None = None) -> pd.DataFrame:
    res = conn.execute(text(sql), params or {})
    df = pd.DataFrame(res.fetchall(), columns=list(res.keys()))
    for c in df.columns:
        if df[c].dtype == object and len(df) and isinstance(df[c].iloc[0], Decimal):
            df[c] = df[c].astype(float)
    return df


def clean(obj: Any) -> Any:
    """Make query results JSON-friendly (Decimal → float, NaN → None, numpy → python)."""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return None if (np.isnan(v) or np.isinf(v)) else v
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    return obj


def safe_div(a: float | None, b: float | None) -> float | None:
    if a is None or b in (None, 0):
        return None
    return a / b


def pct_change(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev in (None, 0):
        return None
    return (cur - prev) / abs(prev)
