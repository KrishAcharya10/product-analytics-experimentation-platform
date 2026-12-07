"""Unit tests for event validation (no database)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.ingestion.validation import InvalidEvent, ValidatedEvent, validate_event
from tests.conftest import ev

NOW = datetime(2026, 6, 10, tzinfo=timezone.utc)


def v(raw, received_at=None):
    return validate_event(raw, now=NOW, received_at=received_at or NOW, max_future_skew_s=300,
                          max_event_age_days=730, late_threshold_s=6 * 3600)


def test_valid_event_passes_and_keeps_known_properties():
    r = v(ev("product_viewed", "u1", NOW - timedelta(minutes=1)))
    assert isinstance(r, ValidatedEvent)
    assert r.properties == {"product_id": "p1", "category": "home", "price": 10.0}
    assert not r.is_late


@pytest.mark.parametrize("mutate,code", [
    (lambda e: e["properties"].pop("product_id"), "missing_required:product_id"),
    (lambda e: e["properties"].update(price="ten"), "type_error:price"),
    (lambda e: e["properties"].update(price=-1), "range_error:price"),
    (lambda e: e.update(event_name="product_viewedd"), "unknown_event"),
    (lambda e: e.update(schema_version=7), "unsupported_schema_version"),
    (lambda e: e.pop("user_id"), "missing_identity"),
])
def test_invalid_events_get_specific_codes(mutate, code):
    e = ev("product_viewed", "u1", NOW)
    mutate(e)
    r = v(e)
    assert isinstance(r, InvalidEvent)
    assert code in r.error_codes


def test_enum_and_user_required_identity():
    e = ev("purchase_completed", None, NOW, {"order_id": "o", "revenue": 5, "currency": "XYZ", "n_items": 1},
           version=2, anon="a1")
    r = v(e)
    assert isinstance(r, InvalidEvent)
    assert "enum_error:currency" in r.error_codes and "missing_user_id" in r.error_codes


def test_envelope_errors_bad_uuid_and_timestamp():
    e = ev("page_viewed", "u1", NOW)
    e["event_id"] = "not-a-uuid"
    e["timestamp"] = "yesterday"
    r = v(e)
    assert isinstance(r, InvalidEvent)
    assert {"envelope_error:event_id", "envelope_error:timestamp"} <= set(r.error_codes)
    assert v("just a string").error_codes == ["not_an_object"]


def test_future_and_too_old_timestamps_rejected():
    assert "future_timestamp" in v(ev("page_viewed", "u1", NOW + timedelta(hours=1))).error_codes
    assert v(ev("page_viewed", "u1", NOW + timedelta(seconds=200))).event_name == "page_viewed"  # within skew
    assert "timestamp_too_old" in v(ev("page_viewed", "u1", NOW - timedelta(days=800))).error_codes


def test_late_event_is_flagged_not_rejected():
    r = v(ev("page_viewed", "u1", NOW - timedelta(days=2)))
    assert isinstance(r, ValidatedEvent) and r.is_late


def test_late_relative_to_received_time_not_wall_clock():
    # A historical event received promptly is not late.
    t = NOW - timedelta(days=100)
    r = v(ev("page_viewed", "u1", t), received_at=t + timedelta(seconds=3))
    assert isinstance(r, ValidatedEvent) and not r.is_late


def test_pii_and_unknown_properties_are_stripped():
    e = ev("user_signed_up", "u1", NOW, {"email": "a@b.com", "favourite_colour": "red"}, anon="a1")
    e["context"]["ip"] = "1.2.3.4"
    e["phone"] = "123"
    r = v(e)
    assert isinstance(r, ValidatedEvent)
    assert "email" not in r.properties and "favourite_colour" not in r.properties
    assert "ip" not in r.context
    assert r.pii_stripped == 3
    assert "unknown_property:favourite_colour" in r.warnings


def test_search_query_is_scrubbed():
    r = v(ev("search_performed", "u1", NOW, {"query": "mail me at bob@example.com 4111 1111 1111 1111"}))
    assert "bob@example.com" not in r.properties["query"]
    assert "[redacted_email]" in r.properties["query"] and "[redacted_number]" in r.properties["query"]


def test_naive_timestamp_assumed_utc_and_epoch_millis_accepted():
    e = ev("page_viewed", "u1", NOW)
    e["timestamp"] = "2026-06-09T10:00:00"
    r = v(e)
    assert r.event_time == datetime(2026, 6, 9, 10, tzinfo=timezone.utc)
    assert "naive_timestamp_assumed_utc" in r.warnings
    e["timestamp"] = int(datetime(2026, 6, 9, tzinfo=timezone.utc).timestamp() * 1000)
    assert v(e).event_time == datetime(2026, 6, 9, tzinfo=timezone.utc)


def test_legacy_v1_purchase_is_valid():
    e = ev("purchase_completed", "u1", NOW, {"order_id": "o1", "amount": 12.5}, version=1)
    assert isinstance(v(e), ValidatedEvent)
    e2 = ev("purchase_completed", "u1", NOW, {"order_id": "o1", "amount": 12.5}, version=2)
    assert "missing_required:revenue" in v(e2).error_codes
