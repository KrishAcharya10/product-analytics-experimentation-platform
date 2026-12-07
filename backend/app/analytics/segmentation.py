"""Customer segmentation as of a reference date (default: last day of data).

* RFM (purchasers in the trailing 365 days)
    R = days since last order, F = orders, M = revenue.
    Scores 1–5 from the empirical CDF: score = ceil(5 · cume_dist), so ties get equal scores
    (NTILE would split identical customers across scores). Recency is scored in reverse.
    Named segments use R and FM = round((F + M) / 2) — see `rfm_segment`.
* Engagement score 0–100 (users active in trailing 90 days), from trailing-28-day behaviour:
    0.4·pct(active days) + 0.2·pct(sessions) + 0.2·pct(distinct features) + 0.2·pct(orders),
    where pct is the percentile rank among those users. Users with no activity in 28 days score 0.
* Lifecycle (all users):
    new ≤14 days since signup; active: last activity ≤14 days ago; at_risk 15–30; dormant 31–90; churned >90.
* Behavioural segment (priority rules over trailing 90 days): repeat_buyer, one_time_buyer,
    engaged_browser, feature_explorer, casual, one_visit.
* K-means (optional extension): see `kmeans_segments`.
"""
from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.engine import Connection

from app.analytics.common import Filters, clean, data_bounds, frame


def score_cdf(values: pd.Series, reverse: bool = False) -> pd.Series:
    """1–5 score from the empirical CDF; equal values always receive the same score."""
    v = -values if reverse else values
    cd = v.rank(method="max", pct=True)
    return np.clip(np.ceil(cd * 5), 1, 5).astype(int)


def rfm_segment(r: int, f: int, m: int) -> str:
    fm = int(math.floor((f + m) / 2 + 0.5))
    if r >= 4 and fm >= 4:
        return "Champions"
    if r >= 3 and fm >= 4:
        return "Loyal"
    if r >= 4 and fm >= 2:
        return "Potential loyalists"
    if r >= 4:
        return "New customers"
    if r == 3 and fm <= 2:
        return "Needs attention"
    if r == 3:
        return "Promising"
    if r <= 2 and fm >= 4:
        return "Cannot lose them" if r == 1 else "At risk"
    if r <= 2 and fm == 3:
        return "At risk"
    return "Hibernating" if r == 2 else "Lost"


def _user_features(conn: Connection, f: Filters, ref, days: int) -> pd.DataFrame:
    user_sql, params = f.user_sql("u")
    params.update({"ref": ref, "lo": ref - timedelta(days=days - 1)})
    return frame(conn, f"""
        WITH d AS (SELECT d.user_id, count(*) AS active_days, sum(d.n_sessions) AS sessions,
                          sum(d.n_product_views) AS product_views, sum(d.n_add_to_cart) AS add_to_cart,
                          sum(d.n_searches) AS searches, sum(d.n_orders) AS orders, sum(d.revenue_usd) AS revenue,
                          max(d.activity_date) AS last_active
                   FROM analytics.user_daily d WHERE d.activity_date BETWEEN :lo AND :ref GROUP BY 1),
             fe AS (SELECT user_id, count(DISTINCT feature_name) AS distinct_features FROM core.events
                    WHERE event_name = 'feature_used' AND event_date BETWEEN :lo AND :ref GROUP BY 1)
        SELECT u.user_id, u.acquisition_channel AS channel, u.customer_segment AS segment, u.device_type AS device,
               u.signup_date, d.active_days, d.sessions, d.product_views, d.add_to_cart, d.searches, d.orders,
               d.revenue, d.last_active, COALESCE(fe.distinct_features, 0) AS distinct_features
        FROM core.users u JOIN d USING (user_id) LEFT JOIN fe USING (user_id)
        WHERE u.signup_date <= :ref {user_sql}""", params)


def rfm(conn: Connection, f: Filters) -> dict[str, Any]:
    _, ref = data_bounds(conn)
    ref = min(f.end or ref, ref)
    user_sql, params = f.user_sql("u")
    params.update({"ref": ref, "lo": ref - timedelta(days=364)})
    df = frame(conn, f"""
        SELECT o.user_id, :ref - max(o.order_date) AS recency_days, count(*) AS frequency, sum(o.revenue_usd) AS monetary,
               u.acquisition_channel AS channel
        FROM core.orders o JOIN core.users u ON u.user_id = o.user_id
        WHERE o.order_date BETWEEN :lo AND :ref {user_sql} GROUP BY o.user_id, u.acquisition_channel""", params)
    if df.empty:
        return clean({"reference_date": ref, "customers": 0, "segments": []})
    df["R"] = score_cdf(df["recency_days"], reverse=True)
    df["F"] = score_cdf(df["frequency"])
    df["M"] = score_cdf(df["monetary"])
    df["segment"] = [rfm_segment(r, f_, m) for r, f_, m in zip(df["R"], df["F"], df["M"])]
    seg = df.groupby("segment").agg(customers=("user_id", "size"), avg_recency_days=("recency_days", "mean"),
                                    avg_frequency=("frequency", "mean"), avg_monetary=("monetary", "mean"),
                                    revenue=("monetary", "sum")).reset_index()
    seg["share_of_customers"] = seg["customers"] / len(df)
    seg["share_of_revenue"] = seg["revenue"] / df["monetary"].sum()
    grid = df.groupby(["R", "F"]).size().reset_index(name="customers")
    by_channel = (df.groupby(["channel", "segment"]).size().unstack(fill_value=0)
                  .apply(lambda r: r / r.sum(), axis=1).reset_index().to_dict("records"))
    return clean({"reference_date": ref, "window_days": 365, "customers": len(df),
                  "segments": seg.sort_values("revenue", ascending=False).to_dict("records"),
                  "rf_grid": grid.to_dict("records"), "segment_mix_by_channel": by_channel,
                  "score_thresholds": {
                      "recency_days": _thresholds(df, "recency_days", "R"),
                      "frequency": _thresholds(df, "frequency", "F"),
                      "monetary": _thresholds(df, "monetary", "M")}})


def _thresholds(df: pd.DataFrame, col: str, score: str) -> list[dict[str, Any]]:
    g = df.groupby(score)[col].agg(["min", "max", "size"]).reset_index()
    return [{"score": int(r[score]), "min": r["min"], "max": r["max"], "customers": int(r["size"])} for _, r in g.iterrows()]


def engagement_and_lifecycle(conn: Connection, f: Filters) -> dict[str, Any]:
    _, ref = data_bounds(conn)
    ref = min(f.end or ref, ref)
    d28 = _user_features(conn, f, ref, 28)
    d90 = _user_features(conn, f, ref, 90)

    # Engagement score among users active in the trailing 90 days.
    base = d90[["user_id", "channel", "segment", "device"]].merge(
        d28[["user_id", "active_days", "sessions", "distinct_features", "orders"]], on="user_id", how="left").fillna(
        {"active_days": 0, "sessions": 0, "distinct_features": 0, "orders": 0})
    if base.empty:
        return clean({"reference_date": ref, "engagement": {}, "lifecycle": {}, "behavioural": {}})
    pct = lambda s: s.rank(method="average", pct=True)
    score = 100 * (0.4 * pct(base["active_days"]) + 0.2 * pct(base["sessions"])
                   + 0.2 * pct(base["distinct_features"]) + 0.2 * pct(base["orders"]))
    base["engagement_score"] = np.where(base["active_days"] > 0, score, 0.0)
    base["tier"] = pd.cut(base["engagement_score"], bins=[-0.1, 0.0, 25, 50, 75, 100],
                          labels=["dormant_28d", "low", "casual", "core", "power"])
    hist, edges = np.histogram(base["engagement_score"], bins=20, range=(0, 100))
    tiers = base.groupby("tier", observed=False).size().reset_index(name="users")
    tier_by_segment = (base.groupby(["segment", "tier"], observed=False).size().unstack(fill_value=0)
                       .apply(lambda r: r / r.sum() if r.sum() else r, axis=1).reset_index().to_dict("records"))

    # Lifecycle across all users signed up before ref.
    user_sql, params = f.user_sql("u")
    params["ref"] = ref
    life = frame(conn, f"""
        SELECT u.user_id, u.acquisition_channel AS channel, :ref - u.signup_date AS days_since_signup,
               :ref - max(d.activity_date) AS days_since_active
        FROM core.users u LEFT JOIN analytics.user_daily d ON d.user_id = u.user_id AND d.activity_date <= :ref
        WHERE u.signup_date <= :ref {user_sql} GROUP BY u.user_id, u.acquisition_channel, u.signup_date""", params)

    def stage(r) -> str:
        if r.days_since_signup <= 14:
            return "new"
        dsa = r.days_since_active if pd.notna(r.days_since_active) else 10**6
        if dsa <= 14:
            return "active"
        if dsa <= 30:
            return "at_risk"
        if dsa <= 90:
            return "dormant"
        return "churned"
    life["stage"] = [stage(r) for r in life.itertuples()]
    order = ["new", "active", "at_risk", "dormant", "churned"]
    stages = life.groupby("stage").size().reindex(order, fill_value=0).reset_index(name="users")
    stages["share"] = stages["users"] / stages["users"].sum()
    stage_by_channel = (life.groupby(["channel", "stage"]).size().unstack(fill_value=0).reindex(columns=order, fill_value=0)
                        .apply(lambda r: r / r.sum(), axis=1).reset_index().to_dict("records"))

    # Behavioural segments (trailing 90 days, priority order).
    def behaviour(r) -> str:
        if r.orders >= 2:
            return "repeat_buyer"
        if r.orders == 1:
            return "one_time_buyer"
        if r.product_views >= 10:
            return "engaged_browser"
        if r.distinct_features >= 3:
            return "feature_explorer"
        if r.active_days >= 2:
            return "casual"
        return "one_visit"
    d90["behaviour"] = [behaviour(r) for r in d90.itertuples()]
    beh = d90.groupby("behaviour").agg(users=("user_id", "size"), avg_active_days=("active_days", "mean"),
                                       avg_revenue=("revenue", "mean"), avg_product_views=("product_views", "mean")).reset_index()
    beh["share"] = beh["users"] / beh["users"].sum()

    return clean({
        "reference_date": ref,
        "engagement": {"users_scored": len(base), "tiers": tiers.to_dict("records"),
                       "histogram": [{"bin_start": float(edges[i]), "users": int(hist[i])} for i in range(len(hist))],
                       "tier_mix_by_segment": tier_by_segment,
                       "weights": {"active_days": 0.4, "sessions": 0.2, "distinct_features": 0.2, "orders": 0.2}},
        "lifecycle": {"stages": stages.to_dict("records"), "by_channel": stage_by_channel},
        "behavioural": {"segments": beh.sort_values("users", ascending=False).to_dict("records")},
    })


KMEANS_FEATURES = ["active_days", "sessions", "product_views", "orders", "revenue", "distinct_features",
                   "recency_days", "cart_rate"]


def kmeans_segments(conn: Connection, f: Filters, k_min: int = 2, k_max: int = 8, seed: int = 0,
                    sample: int = 6000) -> dict[str, Any]:
    """K-means on trailing-90-day behaviour of active users.

    Features: log1p of counts / revenue (heavy right tails would otherwise dominate Euclidean
    distance), distinct features, recency (days since last activity) and cart rate
    (add_to_cart / product_views). All standardised (z-scores).
    Model selection: k in [k_min, k_max] is fitted on a fixed random sample (≤ `sample` users) and
    scored by mean silhouette; inertia is reported for the elbow view. The chosen k is then refitted
    on all users. Stability: adjusted Rand index between the final model and refits with 5 other
    seeds. (Selection on a sample cut runtime from ~11 s to ~2 s on 20k users; see BENCHMARKS.md.)"""
    from sklearn.cluster import KMeans
    from sklearn.metrics import adjusted_rand_score, silhouette_score
    from sklearn.preprocessing import StandardScaler

    _, ref = data_bounds(conn)
    ref = min(f.end or ref, ref)
    d = _user_features(conn, f, ref, 90)
    if len(d) < 50:
        return clean({"reference_date": ref, "error": "not enough active users to cluster"})
    d["recency_days"] = (pd.Timestamp(ref) - pd.to_datetime(d["last_active"])).dt.days
    d["cart_rate"] = np.where(d["product_views"] > 0, d["add_to_cart"] / d["product_views"].clip(lower=1), 0.0)
    X = d[KMEANS_FEATURES].astype(float).copy()
    for c in ["active_days", "sessions", "product_views", "orders", "revenue"]:
        X[c] = np.log1p(X[c])
    Z = StandardScaler().fit_transform(X)
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(Z), size=min(sample, len(Z)), replace=False)
    Zs = Z[idx]
    evals = []
    for k in range(k_min, k_max + 1):
        km = KMeans(n_clusters=k, n_init=4, random_state=seed).fit(Zs)
        evals.append({"k": k, "silhouette": float(silhouette_score(Zs, km.labels_)), "inertia_sample": float(km.inertia_)})
    best_k = max(evals, key=lambda e: e["silhouette"])["k"]
    best = KMeans(n_clusters=best_k, n_init=10, random_state=seed).fit(Z)
    ari = [adjusted_rand_score(best.labels_, KMeans(n_clusters=best_k, n_init=4, random_state=s).fit(Z).labels_)
           for s in range(seed + 1, seed + 6)]
    d["cluster"] = best.labels_
    prof = d.groupby("cluster")[KMEANS_FEATURES].mean()
    zc = pd.DataFrame(best.cluster_centers_, columns=KMEANS_FEATURES)
    profiles = []
    for c, row in prof.iterrows():
        z = zc.loc[c]
        top = z.abs().sort_values(ascending=False).index[:3]
        label = ", ".join(f"{'high' if z[t] > 0 else 'low'} {t.replace('_', ' ')}" for t in top)
        profiles.append({"cluster": int(c), "users": int((d["cluster"] == c).sum()),
                         "share": float((d["cluster"] == c).mean()), "label": label,
                         "means": row.to_dict(), "centroid_z": z.to_dict()})
    profiles.sort(key=lambda p: -p["users"])
    return clean({"reference_date": ref, "users": len(d), "features": KMEANS_FEATURES,
                  "preprocessing": "log1p on count/revenue features, then StandardScaler",
                  "selection": evals, "chosen_k": best_k, "stability_ari_mean": float(np.mean(ari)),
                  "stability_ari_min": float(np.min(ari)), "clusters": profiles})
