"""Analytics modules on hand-built datasets with known answers."""
from datetime import date

import numpy as np
import pandas as pd
import pytest

from app.analytics import activity, cohorts, funnels, revenue, segmentation
from app.analytics.common import Filters
from app.db import connect
from tests.conftest import T0, days, ev, load, purchase, transform

H = 1 / 24


def _funnel_dataset(db):
    evs = []
    for u, dev, ch in (("A", "desktop", "email"), ("B", "desktop", "social"), ("C", "mobile", "email"), ("D", "mobile", "social")):
        evs.append(ev("user_signed_up", u, T0, {"acquisition_channel": ch}, anon=f"a{u}", device=dev, session=f"s{u}"))
    # A: complete within the window
    evs += [ev("product_viewed", "A", T0 + days(H), session="sA"), ev("add_to_cart", "A", T0 + days(2 * H), session="sA"),
            ev("checkout_started", "A", T0 + days(3 * H), session="sA"), purchase("A", T0 + days(4 * H), "oA", 40, session="sA")]
    # B: stops at add_to_cart
    evs += [ev("product_viewed", "B", T0 + days(2 * H), session="sB"), ev("add_to_cart", "B", T0 + days(3 * H), session="sB")]
    # C: purchase happens after the 7-day window
    evs += [ev("product_viewed", "C", T0 + days(H), session="sC"), ev("add_to_cart", "C", T0 + days(2 * H), session="sC"),
            ev("checkout_started", "C", T0 + days(3 * H), session="sC"), purchase("C", T0 + days(10), "oC", 60, session="sC2")]
    # D: add_to_cart BEFORE product_viewed — out of order, so it does not count
    evs += [ev("add_to_cart", "D", T0 + days(H), session="sD"), ev("product_viewed", "D", T0 + days(2 * H), session="sD")]
    # E: never signs up
    evs += [ev("product_viewed", "E", T0, session="sE")]
    load(db, evs)
    transform(db)


def test_funnel_counts_window_and_order(clean_db):
    _funnel_dataset(clean_db)
    req = funnels.FunnelRequest(steps=funnels.DEFAULT_FUNNEL, window_days=7, breakdown="device",
                                filters=Filters(start=T0.date(), end=T0.date()))
    with connect(clean_db) as c:
        r = funnels.run_funnel(c, req)["current"]
    assert [s["users"] for s in r["steps"]] == [4, 4, 3, 2, 1]
    assert r["overall_conversion"] == pytest.approx(0.25)
    assert r["steps"][2]["drop_off"] == 1 and r["steps"][2]["drop_off_rate"] == pytest.approx(0.25)
    # Time from signup to product view: A 1h, B 2h, C 1h, D 2h → median 1.5h
    assert r["steps"][1]["median_time_from_previous_s"] == pytest.approx(1.5 * 3600, rel=1e-6)
    by = {b["group"]: [s["users"] for s in b["steps"]] for b in r["breakdown"]}
    assert by == {"desktop": [2, 2, 2, 1, 1], "mobile": [2, 2, 1, 1, 0]}
    # A 14-day window lets C's late purchase count.
    with connect(clean_db) as c:
        r14 = funnels.run_funnel(c, req.model_copy(update={"window_days": 14, "breakdown": None}))["current"]
    assert r14["steps"][-1]["users"] == 2


def test_funnel_user_filter(clean_db):
    _funnel_dataset(clean_db)
    req = funnels.FunnelRequest(steps=funnels.DEFAULT_FUNNEL, filters=Filters(start=T0.date(), end=T0.date(), channel=["email"]))
    with connect(clean_db) as c:
        r = funnels.run_funnel(c, req)["current"]
    assert [s["users"] for s in r["steps"]] == [2, 2, 2, 2, 1]


def _cohort_dataset(db):
    evs = []
    activity_days = {"U1": [0, 7, 14], "U2": [0, 8], "U3": [0], "U4": [0, 21]}
    for u, ds in activity_days.items():
        evs.append(ev("user_signed_up", u, T0, anon=f"a{u}", session=f"{u}0"))
        evs += [ev("page_viewed", u, T0 + days(d), session=f"{u}{d}") for d in ds if d]
    # A later cohort only extends the data end so weeks 0-3 of the June cohort are complete.
    evs += [ev("user_signed_up", "Z", T0 + days(45), anon="aZ", session="z")]
    load(db, evs)
    transform(db)


def test_classic_and_unbounded_weekly_retention(clean_db):
    _cohort_dataset(clean_db)
    f = Filters(start=T0.date(), end=T0.date())
    with connect(clean_db) as c:
        classic = cohorts.retention(c, cohorts.CohortRequest(granularity="week", periods=4, filters=f))
        unb = cohorts.retention(c, cohorts.CohortRequest(granularity="week", periods=4, mode="unbounded", filters=f))
    assert len(classic["cohorts"]) == 1 and classic["cohorts"][0]["size"] == 4
    assert [p["rate"] for p in classic["cohorts"][0]["periods"][:4]] == [1.0, 0.5, 0.25, 0.25]
    assert [p["rate"] for p in unb["cohorts"][0]["periods"][:4]] == [1.0, 0.75, 0.5, 0.25]
    assert classic["curve"][1]["rate"] == 0.5


def test_incomplete_periods_are_masked(clean_db):
    _cohort_dataset(clean_db)
    with connect(clean_db) as c:
        r = cohorts.retention(c, cohorts.CohortRequest(granularity="week", periods=8, filters=Filters(start=T0.date(), end=T0.date())))
    cells = r["cohorts"][0]["periods"]
    # data ends at T0+45 → week k complete iff 7(k+1)-1 ≤ 45 → k ≤ 5
    assert [c["complete"] for c in cells] == [True] * 6 + [False] * 3
    assert cells[7]["rate"] is None


def test_revenue_definitions(clean_db):
    load(clean_db, [
        ev("user_signed_up", "A", T0, anon="aA"), ev("user_signed_up", "B", T0, anon="aB"), ev("user_signed_up", "C", T0, anon="aC"),
        purchase("A", T0, "o1", 100), purchase("B", T0 + days(1), "o2", 50, currency="EUR"),
        ev("purchase_completed", "A", T0 + days(2), {"order_id": "o3", "amount": 30.0}, version=1),
        ev("page_viewed", "C", T0 + days(1)),
    ])
    transform(clean_db)
    with connect(clean_db) as c:
        r = revenue.revenue(c, Filters(start=T0.date(), end=(T0 + days(2)).date()))
    t = r["totals"]
    assert t["revenue"] == pytest.approx(184.0)          # 100 + 50×1.08 + 30
    assert t["orders"] == 3 and t["buyers"] == 2 and t["active_users"] == 3
    assert t["aov"] == pytest.approx(184 / 3)
    assert t["arppu"] == pytest.approx(92.0)
    assert t["arpu"] == pytest.approx(184 / 3)


def test_mrr_and_subscription_churn(clean_db):
    load(clean_db, [
        ev("user_signed_up", "A", T0, anon="aA"), ev("user_signed_up", "B", T0, anon="aB"),
        ev("subscription_started", "A", T0, {"subscription_id": "s1", "plan": "plus", "price": 9.99, "billing_period": "monthly"}),
        ev("subscription_started", "B", T0, {"subscription_id": "s2", "plan": "premium", "price": 199.9, "billing_period": "annual"}),
        ev("subscription_cancelled", "A", T0 + days(40), {"subscription_id": "s1", "plan": "plus"}),
    ])
    transform(clean_db)
    with connect(clean_db) as c:
        s = revenue.subscriptions(c, Filters(), date(2026, 6, 1), date(2026, 7, 31))
    june, july = s["monthly"]
    assert june["mrr_end"] == pytest.approx(9.99 + 199.9 / 12, abs=0.01)
    assert july["mrr_end"] == pytest.approx(199.9 / 12, abs=0.01)
    assert july["subscription_churn_rate"] == pytest.approx(0.5)


def test_rfm_scoring_is_tie_safe_and_segments_follow_rules():
    s = segmentation.score_cdf(pd.Series([1, 1, 1, 1, 5, 9, 9, 20]))
    assert len(set(s[:4])) == 1                        # identical values, identical score
    assert list(segmentation.score_cdf(pd.Series([1, 2, 3, 4, 5]), reverse=True)) == [5, 4, 3, 2, 1]
    assert segmentation.rfm_segment(5, 5, 5) == "Champions"
    assert segmentation.rfm_segment(5, 1, 1) == "New customers"
    assert segmentation.rfm_segment(1, 5, 5) == "Cannot lose them"
    assert segmentation.rfm_segment(2, 4, 5) == "At risk"
    assert segmentation.rfm_segment(1, 1, 1) == "Lost"


def test_rolling_distinct_users_matches_brute_force():
    rng = np.random.default_rng(0)
    df = pd.DataFrame({"user_id": rng.integers(0, 50, 600), "d": pd.Timestamp("2026-01-01") + pd.to_timedelta(rng.integers(0, 90, 600), "D")})
    df = df.drop_duplicates()
    dates = pd.date_range("2026-01-01", "2026-03-31")
    for w in (7, 28):
        fast = activity._rolling_distinct(df, dates, w)
        slow = [df[(df["d"] > d - pd.Timedelta(days=w)) & (df["d"] <= d)]["user_id"].nunique() for d in dates]
        assert list(fast) == slow
