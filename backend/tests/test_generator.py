from datetime import date, datetime, timedelta, timezone

from datagen.generator import EventGenerator, GeneratorConfig


def _events(seed: int):
    cfg = GeneratorConfig(n_users=150, seed=seed, start=date(2026, 3, 1), end=date(2026, 4, 30))
    return cfg, list(EventGenerator(cfg).generate())


def test_generator_is_reproducible():
    _, a = _events(5)
    _, b = _events(5)
    assert [e.payload for e in a] == [e.payload for e in b]


def test_no_sessions_start_after_the_configured_end():
    cfg, evs = _events(6)
    end = datetime(cfg.end.year, cfg.end.month, cfg.end.day, tzinfo=timezone.utc) + timedelta(days=1)
    starts = [datetime.fromisoformat(e.payload["timestamp"]) for e in evs
              if isinstance(e.payload, dict) and e.payload.get("event_name") == "session_started"
              and isinstance(e.payload.get("timestamp"), str) and e.payload["timestamp"].endswith("+00:00")]
    assert starts and max(starts) < end
