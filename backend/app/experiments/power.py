"""Sample size, power and minimum detectable effect (two-sided, fixed-horizon designs).

Binary metrics use the normal-approximation formula with the null variance under
H0 (pooled p̄) and the alternative variance under H1:

    n_c = [ z_{1-α/2}·sqrt(p̄q̄(1 + 1/k)) + z_{1-β}·sqrt(p1q1 + p2q2/k) ]² / δ²,   n_t = k·n_c

where k = n_t / n_c is the allocation ratio. It is cross-checked against
statsmodels' NormalIndPower with Cohen's h in tests/test_power.py and by
simulation (docs/STATISTICAL_VALIDATION.md).

Continuous metrics: n_c = (z_{1-α/2} + z_{1-β})² · σ² · (1 + 1/k) / δ².
"""
from __future__ import annotations

import math
from typing import Any

from scipy import optimize, stats


def _z(p: float) -> float:
    return float(stats.norm.ppf(p))


def sample_size_proportions(p1: float, mde_rel: float | None = None, mde_abs: float | None = None,
                            alpha: float = 0.05, power: float = 0.8, ratio: float = 1.0) -> dict[str, Any]:
    if not 0 < p1 < 1:
        raise ValueError("baseline rate must be in (0, 1)")
    delta = mde_abs if mde_abs is not None else p1 * (mde_rel or 0)
    if delta == 0:
        raise ValueError("minimum detectable effect must be non-zero")
    p2 = p1 + delta
    if not 0 < p2 < 1:
        raise ValueError("baseline + effect must stay in (0, 1)")
    k = ratio
    pbar = (p1 + k * p2) / (1 + k)
    za, zb = _z(1 - alpha / 2), _z(power)
    n_c = (za * math.sqrt(pbar * (1 - pbar) * (1 + 1 / k)) + zb * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2) / k)) ** 2 / delta ** 2
    n_c = math.ceil(n_c)
    # Cross-check with statsmodels (Cohen's h, arcsine transform).
    from statsmodels.stats.power import NormalIndPower
    from statsmodels.stats.proportion import proportion_effectsize
    h = proportion_effectsize(p2, p1)
    n_sm = NormalIndPower().solve_power(effect_size=abs(h), alpha=alpha, power=power, ratio=k, alternative="two-sided")
    return {"baseline": p1, "target": p2, "mde_abs": delta, "mde_rel": delta / p1, "alpha": alpha, "power": power,
            "ratio": k, "n_control": n_c, "n_treatment": math.ceil(k * n_c), "n_total": n_c + math.ceil(k * n_c),
            "n_control_statsmodels_cohens_h": math.ceil(n_sm)}


def power_proportions(p1: float, p2: float, n_c: float, n_t: float, alpha: float = 0.05) -> float:
    pbar = (n_c * p1 + n_t * p2) / (n_c + n_t)
    se0 = math.sqrt(pbar * (1 - pbar) * (1 / n_c + 1 / n_t))
    se1 = math.sqrt(p1 * (1 - p1) / n_c + p2 * (1 - p2) / n_t)
    za = _z(1 - alpha / 2)
    d = abs(p2 - p1)
    return float(stats.norm.cdf((d - za * se0) / se1) + stats.norm.cdf((-d - za * se0) / se1))


def mde_proportions(p1: float, n_c: float, n_t: float, alpha: float = 0.05, power: float = 0.8) -> float:
    """Smallest absolute increase detectable with the given power (solved numerically)."""
    hi = 1 - p1 - 1e-9
    if power_proportions(p1, p1 + hi, n_c, n_t, alpha) < power:
        return float("nan")
    return float(optimize.brentq(lambda d: power_proportions(p1, p1 + d, n_c, n_t, alpha) - power, 1e-9, hi))


def sample_size_means(sd: float, mde_abs: float, alpha: float = 0.05, power: float = 0.8, ratio: float = 1.0) -> dict[str, Any]:
    if sd <= 0 or mde_abs == 0:
        raise ValueError("sd must be positive and mde non-zero")
    za, zb = _z(1 - alpha / 2), _z(power)
    n_c = math.ceil((za + zb) ** 2 * sd ** 2 * (1 + 1 / ratio) / mde_abs ** 2)
    return {"sd": sd, "mde_abs": mde_abs, "alpha": alpha, "power": power, "ratio": ratio,
            "n_control": n_c, "n_treatment": math.ceil(ratio * n_c), "n_total": n_c + math.ceil(ratio * n_c)}


def power_means(sd: float, mde_abs: float, n_c: float, n_t: float, alpha: float = 0.05) -> float:
    se = sd * math.sqrt(1 / n_c + 1 / n_t)
    za = _z(1 - alpha / 2)
    return float(stats.norm.cdf(abs(mde_abs) / se - za) + stats.norm.cdf(-abs(mde_abs) / se - za))


def mde_means(sd: float, n_c: float, n_t: float, alpha: float = 0.05, power: float = 0.8) -> float:
    return float((_z(1 - alpha / 2) + _z(power)) * sd * math.sqrt(1 / n_c + 1 / n_t))


def duration_days(n_total: int, eligible_units_per_day: float, traffic_fraction: float = 1.0) -> float | None:
    if eligible_units_per_day <= 0:
        return None
    return n_total / (eligible_units_per_day * traffic_fraction)
