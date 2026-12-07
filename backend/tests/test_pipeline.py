"""Integration tests: raw → core → analytics transformation."""
from sqlalchemy import text

from app.db import connect
from app.pipeline.transform import replay
from tests.conftest import T0, days, ev, load, purchase, transform


def q(db_url, sql, **p):
    with connect(db_url) as c:
        return c.execute(text(sql), p).all()


def test_content_duplicates_and_orders_are_deduplicated(clean_db):
    a = ev("page_viewed", "u1", T0)
    double_fire = dict(a, event_id="00000000-0000-4000-8000-000000000001")
    p1 = purchase("u1", T0, "o1", 20)
    p1_again = dict(p1, event_id="00000000-0000-4000-8000-000000000002")    # same order, new event id
    load(clean_db, [ev("user_signed_up", "u1", T0, anon="a1"), a, double_fire, p1, p1_again])
    r = transform(clean_db)
    assert r.n_raw == 5 and r.n_inserted == 3 and r.n_content_duplicates == 2
    assert q(clean_db, "SELECT count(*), sum(revenue_usd) FROM core.orders")[0] == (1, 20)


def test_identity_stitching_is_retroactive(clean_db):
    load(clean_db, [ev("page_viewed", None, T0, anon="a1", session="s0")])
    transform(clean_db)
    assert q(clean_db, "SELECT actor_id, user_id FROM core.events") == [("anon:a1", None)]
    load(clean_db, [ev("user_signed_up", "u1", T0 + days(1), anon="a1")])
    r = transform(clean_db)
    assert r.n_identity_stitched == 1
    assert {row[0] for row in q(clean_db, "SELECT actor_id FROM core.events")} == {"u1"}
    # The stitched pre-signup day now counts as activity for the user.
    assert q(clean_db, "SELECT count(*) FROM analytics.user_daily WHERE user_id = 'u1'")[0][0] == 2


def test_late_event_rebuilds_affected_aggregates(clean_db):
    load(clean_db, [ev("user_signed_up", "u1", T0, anon="a1"), ev("page_viewed", "u1", T0 + days(2), session="s2")])
    transform(clean_db)
    assert q(clean_db, "SELECT active_users FROM analytics.daily_metrics WHERE metric_date = :d", d=(T0 + days(1)).date()) == []
    late = ev("product_viewed", "u1", T0 + days(1), session="s1b")
    r = load(clean_db, [late], received_at=T0 + days(6))
    assert r["late"] == 1
    run = transform(clean_db)
    assert run.n_late == 1
    assert q(clean_db, "SELECT n_product_views FROM analytics.user_daily WHERE user_id='u1' AND activity_date = :d",
             d=(T0 + days(1)).date()) == [(1,)]
    assert q(clean_db, "SELECT active_users FROM analytics.daily_metrics WHERE metric_date = :d", d=(T0 + days(1)).date()) == [(1,)]


def test_inferred_user_is_upgraded_by_late_signup(clean_db):
    load(clean_db, [ev("page_viewed", "u2", T0 + days(1), device="iOS", region="EU")])
    transform(clean_db)
    assert q(clean_db, "SELECT signup_source, acquisition_channel, device_type, region FROM core.users") == \
        [("inferred", "unknown", "mobile", "europe")]
    load(clean_db, [ev("user_signed_up", "u2", T0, {"acquisition_channel": "Referral"}, anon="a2", device="ios")],
         received_at=T0 + days(3))
    transform(clean_db)
    assert q(clean_db, "SELECT signup_source, acquisition_channel, signup_date FROM core.users") == \
        [("event", "referral", T0.date())]


def test_normalisation_upcast_fx_and_rejection(clean_db):
    load(clean_db, [
        ev("user_signed_up", "u1", T0, anon="a1"),
        ev("purchase_completed", "u1", T0, {"order_id": "o1", "amount": 30.0}, version=1),
        purchase("u1", T0, "o2", 50.0, currency="EUR"),
        purchase("u1", T0, "o3", 0.0),
        ev("page_viewed", "u1", T0, device="  Android "),
    ])
    r = transform(clean_db)
    assert r.n_rejected == 1
    assert q(clean_db, "SELECT order_id, revenue_usd FROM core.orders ORDER BY 1") == [("o1", 30), ("o2", 54)]
    props = q(clean_db, "SELECT properties FROM core.events WHERE order_id = 'o1'")[0][0]
    assert props["currency"] == "USD" and props["upcast_from_version"] == 1 and "amount" not in props
    assert q(clean_db, "SELECT reason FROM core.rejected_events") == [("non_positive_revenue",)]
    assert ("mobile",) in q(clean_db, "SELECT device_type FROM core.events WHERE event_name = 'page_viewed'")


def test_rerun_is_noop_and_replay_matches_incremental(clean_db):
    batch1 = [ev("user_signed_up", "u1", T0, anon="a1"), ev("page_viewed", "u1", T0 + days(1), session="x")]
    batch2 = [ev("page_viewed", None, T0 - days(1), anon="a1", session="y"), purchase("u1", T0 + days(2), "o9", 12)]
    load(clean_db, batch1)
    transform(clean_db)
    load(clean_db, batch2, received_at=T0 + days(3))
    transform(clean_db)
    assert transform(clean_db).n_raw == 0
    snapshot_sql = ("SELECT (SELECT count(*) FROM core.events), (SELECT count(*) FROM core.sessions),"
                    " (SELECT sum(n_events) FROM analytics.user_daily), (SELECT sum(revenue_usd) FROM analytics.daily_metrics),"
                    " (SELECT string_agg(user_id || activity_date, ',' ORDER BY activity_date) FROM analytics.user_daily)")
    incremental = q(clean_db, snapshot_sql)
    with connect(clean_db) as c:
        replay(c)
    assert q(clean_db, snapshot_sql) == incremental


def test_sessions_and_exposures(clean_db):
    load(clean_db, [
        ev("user_signed_up", "u1", T0, anon="a1", session="s1"),
        ev("page_viewed", "u1", T0 + days(0.001), session="s1"),
        ev("experiment_exposure", "u1", T0, {"experiment_id": "e1", "variant": "control"}, session="s1"),
        ev("experiment_exposure", "u1", T0 + days(1), {"experiment_id": "e1", "variant": "treatment"}, session="s2"),
    ])
    transform(clean_db)
    assert q(clean_db, "SELECT n_events, n_page_views, duration_s FROM core.sessions WHERE session_id = 's1'") == [(3, 1, 86)]
    assert q(clean_db, "SELECT variant_key, n_exposures, n_variant_conflicts FROM exp.exposures") == [("control", 2, 1)]
    # Exposure events are not user activity.
    assert q(clean_db, "SELECT n_events FROM analytics.user_daily WHERE activity_date = :d", d=(T0 + days(1)).date()) == []
