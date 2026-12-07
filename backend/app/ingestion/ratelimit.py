"""In-process token-bucket rate limiter, keyed by client (write key or IP).

Tokens are *events*, not requests, so a client cannot bypass the limit by
packing more events per batch. Single-process only: a multi-replica deployment
would move the buckets to Redis (or rate-limit at the gateway) — documented in
ENGINEERING_DECISIONS.md.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    def __init__(self, rate_per_s: float, burst: float):
        self.rate, self.burst = rate_per_s, burst
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def acquire(self, key: str, cost: float = 1.0) -> tuple[bool, float]:
        """Take `cost` tokens. Returns (allowed, seconds_until_enough_tokens)."""
        now = time.monotonic()
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                b = self._buckets[key] = _Bucket(self.burst, now)
            b.tokens = min(self.burst, b.tokens + (now - b.updated) * self.rate)
            b.updated = now
            if cost > self.burst:
                return False, float("inf")
            if b.tokens >= cost:
                b.tokens -= cost
                return True, 0.0
            return False, (cost - b.tokens) / self.rate

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
