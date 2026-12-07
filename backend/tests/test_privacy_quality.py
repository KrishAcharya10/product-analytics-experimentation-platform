"""User deletion, retention and data-quality checks."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.db import connect
from app.privacy.service import run_retention
from app.quality.checks import run_checks
from tests.conftest import T0, days, ev, load, purchase, transform


def counts(db, user):
    with connect(db) as c:
        return {t: c.execute(text(f"SELECT count(*) FROM {t} WHERE {col} = :u"), {"u": user}).scalar()
                for t, col in (("raw.events", "user_id"), ("core.events", "user_id"), ("core.users", "user_id"),
                               ("core.orders", "user_id"), ("analytics.user_daily", "user_id"), ("exp.exposures", "unit_id"))}


def test_delete_user_everywhere_and_refuse_future_events(client, clean_db):
    load(clean_db, [ev("page_viewed", None, T0, anon="anon1", session="s0"), ev("user_signed_up", "u1", T0, anon="anon1"),
                    purchase("u1", T0, "o1", 10), ev("experiment_exposure", "u1", T0, {"experiment_id": "e", "variant": "control"}),
                    ev("user_signed_up", "u2", T0, anon="anon2")])
    transform(clean_db)
    assert counts(clean_db, "u1")["core.events"] == 4
    r = client.delete("/v1/privacy/users/u1").json()
    assert r["linked_anonymous_ids"] == 1
    assert all(v == 0 for v in counts(clean_db, "u1").values())
    with connect(clean_db) as c:
        assert c.execute(text("SELECT count(*) FROM core.events WHERE anonymous_id = 'anon1'")).scalar() == 0
        assert c.execute(text("SELECT active_users, revenue_usd FROM analytics.daily_metrics WHERE metric_date = :d"),
                         {"d": T0.date()}).one() == (1, 0)
        assert c.execute(text("SELECT count(*) FROM ops.deleted_users")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM ops.deleted_users WHERE user_hash = 'u1'")).scalar() == 0  # hashed
    late = client.post("/v1/events", json=ev("page_viewed", "u1", datetime.now(timezone.utc)))
    assert late.status_code == 422 and late.json()["errors"][0]["errors"] == ["deleted_user"]
    assert counts(clean_db, "u2")["core.users"] == 1


def test_retention_only_purges_processed_old_raw_events(clean_db):
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    old, older = now - timedelta(days=450), now - timedelta(days=500)
    load(clean_db, [ev("page_viewed", "u1", older - timedelta(minutes=1))], received_at=older)
    transform(clean_db)
    load(clean_db, [ev("page_viewed", "u1", old - timedelta(minutes=1))], received_at=old)    # old but not yet processed
    with connect(clean_db) as c:
        r = run_retention(c, now=now)
    assert r["rows_deleted"]["raw.events"] == 1
    with connect(clean_db) as c:
        assert c.execute(text("SELECT count(*) FROM raw.events")).scalar() == 1
        assert c.execute(text("SELECT count(*) FROM core.events")).scalar() == 1       # derived data kept


def test_quality_checks_detect_problems(clean_db):
    evs = [ev("user_signed_up", "u1", T0, anon="a1"), ev("page_viewed", "u3", T0)]         # u3 has no signup
    evs += [purchase("u1", T0, "o1", 10)]                                                      # purchase without checkout
    bad = ev("page_viewed", "u1", T0)
    bad["properties"] = {}
    load(clean_db, evs + [bad, evs[0]])
    transform(clean_db)
    with connect(clean_db) as c:
        res = {r["check_name"]: r for r in run_checks(c)}
    assert res["invalid_event_rate"]["observed"] == 0.2 and res["invalid_event_rate"]["status"] == "fail"
    assert res["duplicate_event_rate"]["status"] == "fail"
    assert res["purchase_without_checkout"]["observed"] == 1.0
    assert res["users_missing_signup_event"]["observed"] == 0.5
    assert res["pipeline_backlog"]["observed"] == 0
