"""Generate a synthetic dataset and load it through the ingestion validator.

    python -m datagen.load --users 20000 --seed 42 [--reset] [--ndjson data/events.ndjson]

Events are produced user by user and ingested in chunks of `--chunk` events,
each chunk sorted by simulated received_at so raw.events.seq follows arrival
order within a chunk. Every event goes through the same validation, PII
minimisation and idempotency logic as the REST API (bulk COPY path).
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import date
from pathlib import Path

from app.db import connect, migrate, reset_database
from app.ingestion.service import bulk_ingest
from datagen.generator import EventGenerator, GeneratorConfig

REPORTS = Path(__file__).resolve().parent.parent / "reports"


def load(n_users: int, seed: int, chunk: int = 50_000, reset: bool = False, ndjson: str | None = None,
         url: str | None = None, start: date | None = None, end: date | None = None, verbose: bool = True) -> dict:
    if reset:
        reset_database(url)
    else:
        migrate(url)
    cfg = GeneratorConfig(n_users=n_users, seed=seed)
    if start:
        cfg.start = start
    if end:
        cfg.end = end
    gen = EventGenerator(cfg)
    totals = {"received": 0, "accepted": 0, "duplicates": 0, "invalid": 0, "late": 0, "pii_fields_stripped": 0}
    t0 = time.perf_counter()
    sink = open(ndjson, "w", encoding="utf-8") if ndjson else None
    buf = []

    def flush() -> None:
        buf.sort(key=lambda e: e.received_at)
        with connect(url) as conn:
            r = bulk_ingest(conn, [e.payload for e in buf], [e.received_at for e in buf])
        for k in totals:
            totals[k] += r.as_dict()[k]
        if verbose:
            print(f"  loaded {totals['received']:>9,} events ({totals['received'] / (time.perf_counter() - t0):,.0f}/s)", flush=True)
        buf.clear()

    for ev in gen.generate():
        buf.append(ev)
        if sink:
            sink.write(json.dumps({"payload": ev.payload, "received_at": ev.received_at.isoformat()}) + "\n")
        if len(buf) >= chunk:
            flush()
    if buf:
        flush()
    if sink:
        sink.close()
    elapsed = time.perf_counter() - t0
    truth = gen.truth()
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "generator_truth.json").write_text(json.dumps(truth, indent=2, default=str), encoding="utf-8")
    summary = {"ingestion": totals, "seconds": round(elapsed, 1), "events_per_s": round(totals["received"] / elapsed),
               "injected_faults": truth["injected_faults"]}
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--users", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--chunk", type=int, default=50_000)
    ap.add_argument("--reset", action="store_true", help="drop and recreate all platform schemas first")
    ap.add_argument("--ndjson", help="also write the generated events to this NDJSON file")
    a = ap.parse_args()
    print(json.dumps(load(a.users, a.seed, a.chunk, a.reset, a.ndjson), indent=2))


if __name__ == "__main__":
    main()
