"""Deterministic, stateless variant assignment.

bucket = first 64 bits of SHA-256("<experiment_id>:<salt>:<unit_id>") / 2**64, a
uniform number in [0, 1). Two independent hashes are used:

* salt "traffic"  decides whether the unit is enrolled at all (bucket < traffic_fraction)
* salt "variant"  picks the variant by walking the cumulative normalised weights

Using separate salts means changing traffic_fraction does not move enrolled
units between variants, and including experiment_id means assignments in
different experiments are statistically independent (verified in
tests/test_assignment.py and the simulation report).

The hash is a pure function, so any service can recompute an assignment
without a lookup. The platform still persists the first assignment
(exp.assignments) so a later configuration change cannot silently reassign a
unit that was already enrolled.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Sequence

_SCALE = float(2**64)


def hash_bucket(experiment_id: str, unit_id: str, salt: str = "variant") -> float:
    digest = hashlib.sha256(f"{experiment_id}:{salt}:{unit_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / _SCALE


@dataclass(frozen=True)
class VariantSpec:
    key: str
    weight: float


@dataclass(frozen=True)
class Assignment:
    enrolled: bool
    variant: str | None
    bucket: float
    reason: str


def choose_variant(bucket: float, variants: Sequence[VariantSpec]) -> str:
    total = sum(v.weight for v in variants)
    if total <= 0:
        raise ValueError("variant weights must sum to a positive number")
    cumulative = 0.0
    for v in variants:
        cumulative += v.weight / total
        if bucket < cumulative:
            return v.key
    return variants[-1].key  # guards against floating-point round-off at bucket ≈ 1


def assign(experiment_id: str, unit_id: str, variants: Sequence[VariantSpec],
           traffic_fraction: float = 1.0) -> Assignment:
    if not variants:
        raise ValueError("experiment has no variants")
    if not 0.0 < traffic_fraction <= 1.0:
        raise ValueError("traffic_fraction must be in (0, 1]")
    traffic_bucket = hash_bucket(experiment_id, unit_id, "traffic")
    if traffic_bucket >= traffic_fraction:
        return Assignment(False, None, traffic_bucket, "outside_traffic_allocation")
    bucket = hash_bucket(experiment_id, unit_id, "variant")
    return Assignment(True, choose_variant(bucket, variants), bucket, "hashed")
