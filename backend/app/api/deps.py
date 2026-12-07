"""Shared API dependencies: DB connection, filter parsing and a watermark-keyed cache."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import date
from typing import Any, Callable, Iterator

from fastapi import Query
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.analytics.common import Filters
from app.db import connect


def get_conn() -> Iterator[Connection]:
    # Used with Depends(get_conn, scope="function"): the transaction commits before the response is sent, so a client
    # that reads right after a write (pipeline run, erasure, ingestion) always sees it.
    with connect() as conn:
        yield conn


def _split(values: list[str]) -> list[str]:
    out: list[str] = []
    for v in values:
        out.extend(x.strip() for x in v.split(",") if x.strip())
    return out


def get_filters(start: date | None = None, end: date | None = None,
                channel: list[str] = Query(default=[]), campaign: list[str] = Query(default=[]),
                segment: list[str] = Query(default=[]), region: list[str] = Query(default=[]),
                device: list[str] = Query(default=[])) -> Filters:
    return Filters(start=start, end=end, channel=_split(channel), campaign=_split(campaign), segment=_split(segment),
                   region=_split(region), device=_split(device))


class ResultCache:
    """Caches analytical results until the pipeline watermark moves (new data processed)
    or the TTL expires. Keys include the function name and its JSON-serialised arguments."""

    def __init__(self, ttl_s: float = 600, max_entries: int = 256):
        self.ttl, self.max = ttl_s, max_entries
        self._data: dict[str, tuple[float, int, Any]] = {}
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    def get_or_compute(self, conn: Connection, name: str, args: Any, fn: Callable[[], Any]) -> Any:
        wm = conn.execute(text("SELECT watermark_seq FROM ops.pipeline_state WHERE name = 'core_transform'")).scalar() or 0
        key = name + ":" + hashlib.sha1(json.dumps(args, sort_keys=True, default=str).encode()).hexdigest()
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit and hit[1] == wm and now - hit[0] < self.ttl:
                self.hits += 1
                return hit[2]
        self.misses += 1
        value = fn()
        with self._lock:
            if len(self._data) >= self.max:
                self._data.pop(min(self._data, key=lambda k: self._data[k][0]))
            self._data[key] = (now, wm, value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


cache = ResultCache()
