"""Churn-risk model (predictive, not causal).

Purpose: rank currently-active users by their risk of going inactive, so retention
work can be targeted. Feature importances describe what *predicts* churn in this
data; they say nothing about what would *change* it — that requires an experiment.

Snapshot design (prevents leakage)
----------------------------------
For a cutoff date T:
  population  users with tenure ≥ 14 days who were active in [T−28, T)
  features    computed only from data before T
  label       churned = no qualifying activity in [T, T+28)
Training cutoffs and the test cutoff are separated so that the last training label
window ends before the test cutoff: no training label uses information from the
test period. A validation cutoff (the last training snapshot) is used to choose
the decision threshold; models are then refitted on all training snapshots.

Models: (1) recency heuristic (rank by days since last activity, no fitting),
(2) logistic regression on recency only, (3) logistic regression on all features,
(4) histogram gradient boosting. Metrics: ROC-AUC, PR-AUC, precision / recall / F1
at the validation-chosen threshold, Brier score, expected calibration error,
reliability curve, top-decile lift.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy.engine import Connection

from app.analytics.common import clean, data_bounds, frame

REPORT = Path(__file__).resolve().parents[2] / "reports" / "ml_churn.json"
HORIZON = 28
NUMERIC = ["days_since_active", "active_days_7", "active_days_28", "active_days_90", "sessions_28", "product_views_28",
           "add_to_cart_28", "orders_90", "revenue_90", "distinct_features_28", "tenure_days", "is_subscriber",
           "trend_7_vs_28"]
CATEGORICAL = ["channel", "segment", "device"]


def _load(conn: Connection) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    daily = frame(conn, """SELECT user_id, activity_date AS d, n_sessions, n_product_views, n_add_to_cart, n_orders,
                                  revenue_usd::float AS revenue FROM analytics.user_daily""")
    daily["d"] = pd.to_datetime(daily["d"])
    users = frame(conn, """SELECT user_id, signup_date, acquisition_channel AS channel, customer_segment AS segment,
                                  device_type AS device FROM core.users""")
    users["signup_date"] = pd.to_datetime(users["signup_date"])
    feats = frame(conn, "SELECT user_id, event_date AS d, feature_name FROM core.events WHERE event_name = 'feature_used'")
    feats["d"] = pd.to_datetime(feats["d"])
    subs = frame(conn, "SELECT user_id, started_at, cancelled_at FROM core.subscriptions WHERE started_at IS NOT NULL")
    for c in ("started_at", "cancelled_at"):
        subs[c] = pd.to_datetime(subs[c], utc=True).dt.tz_localize(None)
    return daily, users, feats, subs


def snapshot(daily, users, feats, subs, T: pd.Timestamp) -> pd.DataFrame:
    before = daily[(daily["d"] < T) & (daily["d"] >= T - pd.Timedelta(days=90))]
    w28 = before[before["d"] >= T - pd.Timedelta(days=28)]
    w7 = before[before["d"] >= T - pd.Timedelta(days=7)]
    pop = users[(users["signup_date"] <= T - pd.Timedelta(days=14)) & users["user_id"].isin(w28["user_id"])].copy()
    g90, g28 = before.groupby("user_id"), w28.groupby("user_id")
    pop = pop.set_index("user_id")
    pop["days_since_active"] = (T - g90["d"].max()).dt.days
    pop["active_days_7"] = w7.groupby("user_id").size()
    pop["active_days_28"] = g28.size()
    pop["active_days_90"] = g90.size()
    pop["sessions_28"] = g28["n_sessions"].sum()
    pop["product_views_28"] = g28["n_product_views"].sum()
    pop["add_to_cart_28"] = g28["n_add_to_cart"].sum()
    pop["orders_90"] = g90["n_orders"].sum()
    pop["revenue_90"] = g90["revenue"].sum()
    f28 = feats[(feats["d"] < T) & (feats["d"] >= T - pd.Timedelta(days=28))]
    pop["distinct_features_28"] = f28.groupby("user_id")["feature_name"].nunique()
    pop["tenure_days"] = (T - pop["signup_date"]).dt.days
    active_sub = subs[(subs["started_at"] < T) & (subs["cancelled_at"].isna() | (subs["cancelled_at"] >= T))]
    pop["is_subscriber"] = pop.index.isin(active_sub["user_id"]).astype(int)
    pop = pop.fillna({c: 0 for c in NUMERIC})
    pop["trend_7_vs_28"] = (pop["active_days_7"] * 4) / pop["active_days_28"].clip(lower=1)
    after = daily[(daily["d"] >= T) & (daily["d"] < T + pd.Timedelta(days=HORIZON))]
    pop["churned"] = (~pop.index.isin(after["user_id"])).astype(int)
    pop["cutoff"] = T
    return pop.reset_index()


def _ece(y: np.ndarray, p: np.ndarray, bins: int = 10) -> tuple[float, list[dict[str, float]]]:
    q = np.quantile(p, np.linspace(0, 1, bins + 1))
    idx = np.clip(np.searchsorted(q, p, side="right") - 1, 0, bins - 1)
    curve, ece = [], 0.0
    for b in range(bins):
        m = idx == b
        if m.sum() == 0:
            continue
        mp, my = float(p[m].mean()), float(y[m].mean())
        ece += m.mean() * abs(mp - my)
        curve.append({"bin": b, "mean_predicted": mp, "observed_rate": my, "n": int(m.sum())})
    return float(ece), curve


def _metrics(y: np.ndarray, score: np.ndarray, threshold: float | None, is_prob: bool) -> dict[str, Any]:
    from sklearn.metrics import average_precision_score, brier_score_loss, f1_score, precision_score, recall_score, roc_auc_score
    out: dict[str, Any] = {"roc_auc": float(roc_auc_score(y, score)), "pr_auc": float(average_precision_score(y, score))}
    order = np.argsort(-score)
    top = order[: max(1, len(order) // 10)]
    out["top_decile_churn_rate"] = float(y[top].mean())
    out["top_decile_lift"] = float(y[top].mean() / y.mean())
    if threshold is not None:
        pred = (score >= threshold).astype(int)
        out.update({"threshold": float(threshold), "precision": float(precision_score(y, pred, zero_division=0)),
                    "recall": float(recall_score(y, pred)), "f1": float(f1_score(y, pred))})
    if is_prob:
        ece, curve = _ece(y, score)
        out.update({"brier": float(brier_score_loss(y, score)), "ece": ece, "calibration_curve": curve})
    return out


def _best_threshold(y: np.ndarray, p: np.ndarray) -> float:
    from sklearn.metrics import precision_recall_curve
    prec, rec, thr = precision_recall_curve(y, p)
    f1 = 2 * prec * rec / np.clip(prec + rec, 1e-12, None)
    return float(thr[np.argmax(f1[:-1])])


def train_and_evaluate(conn: Connection, seed: int = 0) -> dict[str, Any]:
    from sklearn.compose import ColumnTransformer
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.inspection import permutation_importance
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import OneHotEncoder, StandardScaler

    lo, hi = data_bounds(conn)
    daily, users, feats, subs = _load(conn)
    test_T = pd.Timestamp(hi) - pd.Timedelta(days=HORIZON - 1)          # last cutoff with a full label window
    last_train_T = test_T - pd.Timedelta(days=HORIZON)                    # its label window ends at test_T
    train_Ts = [last_train_T - pd.Timedelta(days=HORIZON * k) for k in (3, 2, 1, 0)]
    train_Ts = [t for t in train_Ts if t >= pd.Timestamp(lo) + pd.Timedelta(days=60)]
    if len(train_Ts) < 2:
        raise ValueError("not enough history for temporal train/validation/test snapshots")
    snaps = {T: snapshot(daily, users, feats, subs, T) for T in train_Ts + [test_T]}
    fit_df = pd.concat([snaps[T] for T in train_Ts[:-1]])
    val_df = snaps[train_Ts[-1]]
    train_all = pd.concat([snaps[T] for T in train_Ts])
    test_df = snaps[test_T]

    pre = ColumnTransformer([("num", StandardScaler(), NUMERIC),
                             ("cat", OneHotEncoder(handle_unknown="ignore", min_frequency=20), CATEGORICAL)])
    models = {
        "logistic_recency_only": lambda: make_pipeline(
            ColumnTransformer([("num", StandardScaler(), ["days_since_active"])]), LogisticRegression(max_iter=1000)),
        "logistic_all_features": lambda: make_pipeline(pre, LogisticRegression(max_iter=2000, C=1.0)),
        "gradient_boosting": lambda: make_pipeline(
            ColumnTransformer([("num", "passthrough", NUMERIC),
                               ("cat", OneHotEncoder(handle_unknown="ignore", min_frequency=20, sparse_output=False), CATEGORICAL)]),
            HistGradientBoostingClassifier(max_iter=300, learning_rate=0.05, max_leaf_nodes=31, l2_regularization=1.0,
                                           early_stopping=True, validation_fraction=0.15, random_state=seed)),
    }
    y_test = test_df["churned"].to_numpy()
    results = [{"model": "heuristic_recency_rank", "description": "score = days since last activity (no training)",
                **_metrics(y_test, test_df["days_since_active"].to_numpy(float), None, False)}]
    fitted = {}
    for name, make in models.items():
        m = make().fit(fit_df, fit_df["churned"])
        thr = _best_threshold(val_df["churned"].to_numpy(), m.predict_proba(val_df)[:, 1])
        m = make().fit(train_all, train_all["churned"])
        p = m.predict_proba(test_df)[:, 1]
        fitted[name] = m
        results.append({"model": name, **_metrics(y_test, p, thr, True)})
    best = max(results[1:], key=lambda r: r["pr_auc"])
    imp = permutation_importance(fitted[best["model"]], test_df[NUMERIC + CATEGORICAL], y_test, scoring="average_precision",
                                 n_repeats=5, random_state=seed)
    importance = sorted([{"feature": f, "importance": float(m), "std": float(s)}
                         for f, m, s in zip(NUMERIC + CATEGORICAL, imp.importances_mean, imp.importances_std)],
                        key=lambda r: -r["importance"])
    report = clean({
        "task": f"P(no activity in next {HORIZON} days) for users active in the last 28 days with tenure ≥ 14 days",
        "snapshots": {"train_cutoffs": [str(t.date()) for t in train_Ts[:-1]], "validation_cutoff": str(train_Ts[-1].date()),
                      "test_cutoff": str(test_T.date()), "label_horizon_days": HORIZON},
        "sizes": {"train": len(fit_df), "validation": len(val_df), "train_refit": len(train_all), "test": len(test_df)},
        "base_rate": {"train": float(train_all["churned"].mean()), "test": float(y_test.mean())},
        "features": {"numeric": NUMERIC, "categorical": CATEGORICAL},
        "models": results, "best_model_by_pr_auc": best["model"], "permutation_importance": importance,
        "interpretation": ("Predictive associations only. Importance measures how much the model relies on a feature "
                           "for ranking, not the causal effect of changing it."),
    })
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return report


def load_report() -> dict[str, Any] | None:
    return json.loads(REPORT.read_text(encoding="utf-8")) if REPORT.exists() else None
