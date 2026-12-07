"""Statistical tests for experiment analysis.

Functions accept NumPy arrays where it is natural, so the Monte Carlo validation
(app/simulation) runs the *same code* that analyses real experiments over
hundreds of thousands of simulated experiments at once.

Conventions
-----------
* Two-sided tests; `alpha` is the family-wise level for a single comparison.
* Difference = treatment − control. Relative lift = difference / control.
* Binary metrics:   pooled-variance z statistic for the p-value (H0: p_t = p_c),
                    unpooled (Wald) standard error for the confidence interval,
                    log-ratio delta method for the relative-lift interval.
                    When expected counts are small (< 10 successes or failures in
                    either arm) the normal approximation is unreliable and the
                    analysis falls back to Fisher's exact test + Newcombe interval.
* Continuous:       Welch's t-test (unequal variances) with Welch–Satterthwaite df.
* Ratio metrics:    delta-method variance of a ratio of means (e.g. AOV = revenue / orders,
                    where the randomisation unit is the user, not the order).
* CUPED:            variance reduction with a pre-exposure covariate; θ estimated on the
                    pooled sample.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Sequence

import numpy as np
from scipy import stats

MIN_EXPECTED = 10


@dataclass
class TestResult:
    metric_type: str
    method: str
    control_value: float
    treatment_value: float
    n_control: int
    n_treatment: int
    difference: float
    ci_low: float
    ci_high: float
    relative_lift: float | None
    rel_ci_low: float | None
    rel_ci_high: float | None
    p_value: float
    statistic: float
    assumptions_ok: bool
    notes: list[str]

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, float) and not np.isfinite(v):
                d[k] = None
        return d


def z_crit(alpha: float) -> float:
    return float(stats.norm.ppf(1 - alpha / 2))


# ------------------------------------------------------------------ binary
def two_proportion_ztest(x_c, n_c, x_t, n_t, alpha: float = 0.05) -> dict[str, np.ndarray]:
    """Vectorised two-proportion z-test. Returns arrays (or scalars) of the same shape."""
    x_c, n_c, x_t, n_t = (np.asarray(a, dtype=float) for a in (x_c, n_c, x_t, n_t))
    p_c, p_t = x_c / n_c, x_t / n_t
    diff = p_t - p_c
    p_pool = (x_c + x_t) / (n_c + n_t)
    se_pool = np.sqrt(p_pool * (1 - p_pool) * (1 / n_c + 1 / n_t))
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(se_pool > 0, diff / se_pool, 0.0)
    p = 2 * stats.norm.sf(np.abs(z))
    se = np.sqrt(p_c * (1 - p_c) / n_c + p_t * (1 - p_t) / n_t)
    zc = z_crit(alpha)
    with np.errstate(divide="ignore", invalid="ignore"):
        rel = diff / p_c
        se_log = np.sqrt((1 - p_t) / x_t + (1 - p_c) / x_c)
        log_r = np.log(p_t / p_c)
    return {"p_control": p_c, "p_treatment": p_t, "diff": diff, "z": z, "p_value": p,
            "ci_low": diff - zc * se, "ci_high": diff + zc * se, "se": se, "rel": rel,
            "rel_ci_low": np.exp(log_r - zc * se_log) - 1, "rel_ci_high": np.exp(log_r + zc * se_log) - 1}


def binary_test(x_c: int, n_c: int, x_t: int, n_t: int, alpha: float = 0.05) -> TestResult:
    notes: list[str] = []
    p_pool = (x_c + x_t) / (n_c + n_t) if (n_c + n_t) else 0.0
    exp_min = min(n_c * p_pool, n_c * (1 - p_pool), n_t * p_pool, n_t * (1 - p_pool))
    r = two_proportion_ztest(x_c, n_c, x_t, n_t, alpha)
    rel, rlo, rhi = float(r["rel"]), float(r["rel_ci_low"]), float(r["rel_ci_high"])
    if exp_min >= MIN_EXPECTED:
        return TestResult("binary", "two-proportion z-test (pooled SE for p-value, unpooled Wald CI)",
                          float(r["p_control"]), float(r["p_treatment"]), n_c, n_t, float(r["diff"]),
                          float(r["ci_low"]), float(r["ci_high"]), rel, rlo, rhi, float(r["p_value"]),
                          float(r["z"]), True, notes)
    from statsmodels.stats.proportion import confint_proportions_2indep
    notes.append(f"smallest expected cell count {exp_min:.1f} < {MIN_EXPECTED}: normal approximation not used")
    _, p = stats.fisher_exact([[x_t, n_t - x_t], [x_c, n_c - x_c]])
    lo, hi = confint_proportions_2indep(x_t, n_t, x_c, n_c, method="newcomb", compare="diff", alpha=alpha)
    return TestResult("binary", "Fisher exact test + Newcombe hybrid score CI", x_c / n_c, x_t / n_t, n_c, n_t,
                      x_t / n_t - x_c / n_c, float(lo), float(hi), rel if np.isfinite(rel) else None,
                      rlo if np.isfinite(rlo) else None, rhi if np.isfinite(rhi) else None, float(p), float("nan"),
                      False, notes)


# ------------------------------------------------------------------ continuous
def welch_from_moments(m_c, v_c, n_c, m_t, v_t, n_t, alpha: float = 0.05) -> dict[str, np.ndarray]:
    """Vectorised Welch t-test from group means, *sample* variances (ddof=1) and sizes."""
    m_c, v_c, n_c, m_t, v_t, n_t = (np.asarray(a, dtype=float) for a in (m_c, v_c, n_c, m_t, v_t, n_t))
    a, b = v_c / n_c, v_t / n_t
    se = np.sqrt(a + b)
    diff = m_t - m_c
    with np.errstate(divide="ignore", invalid="ignore"):
        df = (a + b) ** 2 / (a ** 2 / (n_c - 1) + b ** 2 / (n_t - 1))
        t = np.where(se > 0, diff / se, 0.0)
        rel = diff / m_c
        se_rel = np.sqrt(b / m_c ** 2 + (m_t ** 2) * a / m_c ** 4)
    df = np.where(np.isfinite(df), df, np.maximum(n_c + n_t - 2, 1))
    p = 2 * stats.t.sf(np.abs(t), df)
    tc = stats.t.ppf(1 - alpha / 2, df)
    zc = z_crit(alpha)
    return {"diff": diff, "se": se, "df": df, "t": t, "p_value": p, "ci_low": diff - tc * se, "ci_high": diff + tc * se,
            "rel": rel, "rel_ci_low": rel - zc * se_rel, "rel_ci_high": rel + zc * se_rel}


def continuous_test(y_c: np.ndarray, y_t: np.ndarray, alpha: float = 0.05, method_note: str = "") -> TestResult:
    y_c, y_t = np.asarray(y_c, float), np.asarray(y_t, float)
    n_c, n_t = len(y_c), len(y_t)
    notes = []
    if min(n_c, n_t) < 2:
        raise ValueError("need at least two units per group")
    r = welch_from_moments(y_c.mean(), y_c.var(ddof=1), n_c, y_t.mean(), y_t.var(ddof=1), n_t, alpha)
    skew = max(abs(stats.skew(y_c)), abs(stats.skew(y_t))) if min(n_c, n_t) > 2 else 0.0
    ok = True
    if skew > 2 and min(n_c, n_t) < 30 * skew ** 2 / 4:
        ok = False
        notes.append(f"heavy skew ({skew:.1f}) for this sample size: CLT approximation may be poor; see bootstrap CI")
    if method_note:
        notes.append(method_note)
    return TestResult("continuous", "Welch t-test", float(y_c.mean()), float(y_t.mean()), n_c, n_t,
                      float(r["diff"]), float(r["ci_low"]), float(r["ci_high"]), float(r["rel"]),
                      float(r["rel_ci_low"]), float(r["rel_ci_high"]), float(r["p_value"]), float(r["t"]), ok, notes)


def cuped_adjust(y: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, float, float]:
    """CUPED: y_adj = y − θ(x − mean(x)), θ = cov(x, y) / var(x) on the pooled sample.
    Returns (adjusted y, θ, variance reduction fraction). The covariate must be measured
    *before* exposure so it cannot be affected by the treatment."""
    y, x = np.asarray(y, float), np.asarray(x, float)
    vx = x.var(ddof=1)
    if vx <= 0:
        return y, 0.0, 0.0
    theta = float(np.cov(x, y, ddof=1)[0, 1] / vx)
    y_adj = y - theta * (x - x.mean())
    vy = y.var(ddof=1)
    return y_adj, theta, float(1 - y_adj.var(ddof=1) / vy) if vy > 0 else 0.0


def bootstrap_mean_diff_ci(y_c: np.ndarray, y_t: np.ndarray, alpha: float = 0.05, n_boot: int = 2000,
                           seed: int = 0) -> tuple[float, float]:
    """Percentile bootstrap CI for the difference in means (robustness check for skewed metrics)."""
    rng = np.random.default_rng(seed)
    y_c, y_t = np.asarray(y_c, float), np.asarray(y_t, float)
    bc = rng.integers(0, len(y_c), size=(n_boot, len(y_c)))
    bt = rng.integers(0, len(y_t), size=(n_boot, len(y_t)))
    d = y_t[bt].mean(axis=1) - y_c[bc].mean(axis=1)
    return float(np.quantile(d, alpha / 2)), float(np.quantile(d, 1 - alpha / 2))


# ------------------------------------------------------------------ ratio metrics
def ratio_test(num_c, den_c, num_t, den_t, alpha: float = 0.05) -> TestResult:
    """Ratio-of-means metric R = Σnum / Σden per group with user-level randomisation.
    Var(R̂) ≈ (1/n)[Var(num)/μd² − 2μn·Cov(num,den)/μd³ + μn²·Var(den)/μd⁴] (delta method)."""
    def moments(num, den):
        num, den = np.asarray(num, float), np.asarray(den, float)
        n = len(num)
        mn, md = num.mean(), den.mean()
        vn, vd = num.var(ddof=1), den.var(ddof=1)
        cov = np.cov(num, den, ddof=1)[0, 1]
        var_r = (vn / md ** 2 - 2 * mn * cov / md ** 3 + mn ** 2 * vd / md ** 4) / n
        return mn / md, var_r, n
    r_c, v_c, n_c = moments(num_c, den_c)
    r_t, v_t, n_t = moments(num_t, den_t)
    diff = r_t - r_c
    se = np.sqrt(v_c + v_t)
    z = diff / se if se > 0 else 0.0
    p = 2 * stats.norm.sf(abs(z))
    zc = z_crit(alpha)
    rel = diff / r_c
    se_rel = np.sqrt(v_t / r_c ** 2 + r_t ** 2 * v_c / r_c ** 4)
    return TestResult("ratio", "delta-method z-test for a ratio of means", float(r_c), float(r_t), n_c, n_t,
                      float(diff), float(diff - zc * se), float(diff + zc * se), float(rel),
                      float(rel - zc * se_rel), float(rel + zc * se_rel), float(p), float(z), True,
                      ["randomisation unit is the user; units with a zero denominator contribute zero to both sums"])


# ------------------------------------------------------------------ SRM
def srm_test(observed: Sequence[int], weights: Sequence[float]) -> dict[str, Any]:
    """Chi-square goodness-of-fit of observed unit counts against configured allocation."""
    obs = np.asarray(observed, float)
    w = np.asarray(weights, float)
    w = w / w.sum()
    exp = obs.sum() * w
    chi2, p = stats.chisquare(obs, exp)
    return {"observed": obs.astype(int).tolist(), "expected": exp.tolist(),
            "observed_share": (obs / obs.sum()).tolist() if obs.sum() else None, "expected_share": w.tolist(),
            "chi2": float(chi2), "p_value": float(p)}


def srm_pvalues(obs_c, obs_t, w_t: float) -> np.ndarray:
    """Vectorised two-group SRM p-value (chi-square with 1 df)."""
    obs_c, obs_t = np.asarray(obs_c, float), np.asarray(obs_t, float)
    n = obs_c + obs_t
    e_t, e_c = n * w_t, n * (1 - w_t)
    chi2 = (obs_t - e_t) ** 2 / e_t + (obs_c - e_c) ** 2 / e_c
    return stats.chi2.sf(chi2, 1)


# ------------------------------------------------------------------ multiplicity
def adjust_pvalues(pvals: Sequence[float], method: str = "holm") -> list[float]:
    from statsmodels.stats.multitest import multipletests
    if not len(pvals):
        return []
    return [float(p) for p in multipletests(list(pvals), method=method)[1]]
