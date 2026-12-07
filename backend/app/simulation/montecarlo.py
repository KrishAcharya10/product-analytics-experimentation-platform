"""Monte Carlo validation of the experimentation engine.

Each study draws many synthetic experiments with a *known* truth and runs them
through the engine's own test functions (app.experiments.stats / power /
assignment). Agreement between nominal and empirical behaviour is the evidence
that the engine is calibrated; disagreement is reported, not hidden.

Monte Carlo error: an empirical rate from N simulations has standard error
sqrt(r(1−r)/N); every rate is reported with a 95% Wilson interval.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
from scipy import stats

from app.experiments import power as pw
from app.experiments.assignment import VariantSpec, assign, hash_bucket
from app.experiments.stats import (binary_test, cuped_adjust, srm_pvalues, two_proportion_ztest, welch_from_moments,
                                   z_crit)


def wilson(k: float, n: int, alpha: float = 0.05) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    z = z_crit(alpha)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return float(c - h), float(c + h)


def _rate(hits: np.ndarray) -> dict[str, Any]:
    k, n = int(np.sum(hits)), int(np.size(hits))
    lo, hi = wilson(k, n)
    return {"rate": k / n, "ci95": [lo, hi], "n_sims": n}


# ----------------------------------------------------------------- binary
def binary_null(p: float, n: int, n_sims: int, alpha: float, rng) -> dict[str, Any]:
    xc, xt = rng.binomial(n, p, n_sims), rng.binomial(n, p, n_sims)
    r = two_proportion_ztest(xc, n, xt, n, alpha)
    cover = (r["ci_low"] <= 0) & (r["ci_high"] >= 0)
    return {"baseline": p, "n_per_arm": n, "nominal_alpha": alpha, "false_positive": _rate(r["p_value"] < alpha),
            "ci_coverage": _rate(cover), "p_value_uniformity_ks_p": float(stats.kstest(r["p_value"], "uniform").pvalue)}


def binary_power(p: float, rel_lift: float, n: int, n_sims: int, alpha: float, rng) -> dict[str, Any]:
    pt = p * (1 + rel_lift)
    xc, xt = rng.binomial(n, p, n_sims), rng.binomial(n, pt, n_sims)
    r = two_proportion_ztest(xc, n, xt, n, alpha)
    true_diff = pt - p
    return {"baseline": p, "relative_lift": rel_lift, "n_per_arm": n,
            "analytic_power": pw.power_proportions(p, pt, n, n, alpha),
            "empirical_power": _rate(r["p_value"] < alpha),
            "diff_ci_coverage": _rate((r["ci_low"] <= true_diff) & (r["ci_high"] >= true_diff)),
            "rel_ci_coverage": _rate((r["rel_ci_low"] <= rel_lift) & (r["rel_ci_high"] >= rel_lift)),
            "mean_estimated_rel_lift": float(np.nanmean(r["rel"])),
            "mean_rel_lift_when_significant": float(np.nanmean(r["rel"][r["p_value"] < alpha])) if np.any(r["p_value"] < alpha) else None}


def sample_size_check(p: float, rel_lift: float, alpha: float, target_power: float, n_sims: int, rng) -> dict[str, Any]:
    plan = pw.sample_size_proportions(p, mde_rel=rel_lift, alpha=alpha, power=target_power)
    res = binary_power(p, rel_lift, plan["n_control"], n_sims, alpha, rng)
    return {"plan": plan, "target_power": target_power, "empirical_power": res["empirical_power"]}


# ----------------------------------------------------------------- continuous (skewed revenue)
def _revenue(rng, size, p_buy: float, mu: float, sigma: float, mult: float = 1.0) -> np.ndarray:
    buy = rng.random(size) < p_buy
    return np.where(buy, rng.lognormal(mu, sigma, size) * mult, 0.0)


def continuous_study(n: int, n_sims: int, alpha: float, rng, rel_lift: float = 0.0, p_buy: float = 0.2,
                     mu: float = 3.6, sigma: float = 1.0, chunk: int = 2000) -> dict[str, Any]:
    """Zero-inflated lognormal revenue per user (≈80% zeros, heavy right tail)."""
    true_mean_c = p_buy * np.exp(mu + sigma ** 2 / 2)
    true_diff = true_mean_c * rel_lift
    sig, cov = [], []
    for start in range(0, n_sims, chunk):
        m = min(chunk, n_sims - start)
        yc = _revenue(rng, (m, n), p_buy, mu, sigma)
        yt = _revenue(rng, (m, n), p_buy, mu, sigma, 1 + rel_lift)
        r = welch_from_moments(yc.mean(1), yc.var(1, ddof=1), n, yt.mean(1), yt.var(1, ddof=1), n, alpha)
        sig.append(r["p_value"] < alpha)
        cov.append((r["ci_low"] <= true_diff) & (r["ci_high"] >= true_diff))
    sig, cov = np.concatenate(sig), np.concatenate(cov)
    key = "false_positive" if rel_lift == 0 else "empirical_power"
    out = {"n_per_arm": n, "relative_lift": rel_lift, "distribution": f"{1 - p_buy:.0%} zeros, lognormal(μ={mu}, σ={sigma}) otherwise",
           key: _rate(sig), "ci_coverage": _rate(cov)}
    if rel_lift:
        sd = np.sqrt(p_buy * np.exp(2 * mu + 2 * sigma ** 2) - true_mean_c ** 2)
        out["analytic_power"] = pw.power_means(sd, true_diff, n, n, alpha)
    return out


# ----------------------------------------------------------------- ratio metric (delta method)
def ratio_coverage(n: int, n_sims: int, alpha: float, rng) -> dict[str, Any]:
    """AOV-style metric: orders ~ Poisson(0.6) per user, order value lognormal; same truth in both arms."""
    from app.experiments.stats import ratio_test
    def revenue(orders: np.ndarray) -> np.ndarray:
        # Sum of `orders[i]` lognormal order values per user, vectorised via a cumulative sum.
        values = rng.lognormal(3.8, 0.7, int(orders.sum()))
        ends = np.cumsum(orders)
        csum = np.concatenate([[0.0], np.cumsum(values)])
        return csum[ends] - csum[ends - orders]

    cover, sig = [], []
    for _ in range(n_sims):
        oc, ot = rng.poisson(0.6, n), rng.poisson(0.6, n)
        r = ratio_test(revenue(oc), oc, revenue(ot), ot, alpha)
        cover.append(r.ci_low <= 0 <= r.ci_high)
        sig.append(r.p_value < alpha)
    return {"n_per_arm": n, "false_positive": _rate(np.array(sig)), "ci_coverage": _rate(np.array(cover))}


# ----------------------------------------------------------------- SRM
def srm_study(n_total: int, n_sims: int, rng, loss_rates=(0.0, 0.005, 0.01, 0.02, 0.05), threshold: float = 0.001) -> dict[str, Any]:
    """Treatment units are lost from logging at `loss` rate (e.g. a bug in exposure tracking)."""
    out = []
    for loss in loss_rates:
        t_assigned = rng.binomial(n_total, 0.5, n_sims)
        c = n_total - t_assigned
        t = rng.binomial(t_assigned, 1 - loss)
        p = srm_pvalues(c, t, 0.5)
        out.append({"treatment_logging_loss": loss, "detection_rate_p<0.001": _rate(p < threshold),
                    "detection_rate_p<0.05": _rate(p < 0.05)})
    return {"n_total": n_total, "expected_split": "50/50", "results": out}


# ----------------------------------------------------------------- peeking
def peeking_study(p: float, n_per_day: int, days: int, n_sims: int, alpha: float, rng) -> dict[str, Any]:
    """A/A experiments analysed daily; 'peeking' stops at the first p < alpha."""
    xc = rng.binomial(n_per_day, p, (n_sims, days)).cumsum(1)
    xt = rng.binomial(n_per_day, p, (n_sims, days)).cumsum(1)
    n = n_per_day * np.arange(1, days + 1)
    r = two_proportion_ztest(xc, n, xt, n, alpha)
    sig = r["p_value"] < alpha
    by_looks = {}
    for looks in (1, 2, 5, 10, days):
        idx = np.unique(np.linspace(days - 1, 0, looks).round().astype(int)) if looks > 1 else np.array([days - 1])
        by_looks[str(looks)] = _rate(sig[:, idx].any(1))
    return {"baseline": p, "units_per_arm_per_day": n_per_day, "days": days, "fixed_horizon": _rate(sig[:, -1]),
            "stop_at_first_significant_by_number_of_looks": by_looks}


# ----------------------------------------------------------------- multiple comparisons
def multiplicity_study(k: int, n: int, p: float, n_sims: int, alpha: float, rng) -> dict[str, Any]:
    xc, xt = rng.binomial(n, p, (n_sims, k)), rng.binomial(n, p, (n_sims, k))
    pv = two_proportion_ztest(xc, n, xt, n, alpha)["p_value"]
    any_raw = (pv < alpha).any(1)
    # Holm step-down, vectorised: reject sorted p_(i) while p_(i) ≤ α/(k−i).
    ps = np.sort(pv, 1)
    thresholds = alpha / (k - np.arange(k))
    holm_any = ps[:, 0] <= thresholds[0]
    bonf_any = (pv < alpha / k).any(1)
    return {"independent_null_metrics": k, "n_per_arm": n,
            "family_wise_error_uncorrected": _rate(any_raw), "family_wise_error_holm": _rate(holm_any),
            "family_wise_error_bonferroni": _rate(bonf_any), "theoretical_uncorrected": 1 - (1 - alpha) ** k}


# ----------------------------------------------------------------- CUPED
def cuped_study(n: int, n_sims: int, alpha: float, rho: float, rng, rel_lift: float = 0.0) -> dict[str, Any]:
    raw_sig, cup_sig, vr = [], [], []
    for _ in range(n_sims):
        x = rng.normal(10, 3, 2 * n)
        y = 10 + rho * (x - 10) + rng.normal(0, 3 * np.sqrt(1 - rho ** 2), 2 * n)
        y[n:] *= (1 + rel_lift)
        ya, _, v = cuped_adjust(y, x)
        for arr, store in ((y, raw_sig), (ya, cup_sig)):
            r = welch_from_moments(arr[:n].mean(), arr[:n].var(ddof=1), n, arr[n:].mean(), arr[n:].var(ddof=1), n, alpha)
            store.append(r["p_value"] < alpha)
        vr.append(v)
    key = "false_positive" if rel_lift == 0 else "power"
    return {"rho_pre_post": rho, "n_per_arm": n, "relative_lift": rel_lift, f"{key}_unadjusted": _rate(np.array(raw_sig)),
            f"{key}_cuped": _rate(np.array(cup_sig)), "mean_variance_reduction": float(np.mean(vr)),
            "theoretical_variance_reduction": rho ** 2}


# ----------------------------------------------------------------- assignment
def assignment_study(n_units: int = 200_000) -> dict[str, Any]:
    ids = [f"u_{i:08d}" for i in range(n_units)]
    t0 = time.perf_counter()
    buckets = np.array([hash_bucket("exp_a", u) for u in ids])
    per_s = n_units / (time.perf_counter() - t0)
    counts, _ = np.histogram(buckets, bins=100, range=(0, 1))
    uniform_p = float(stats.chisquare(counts).pvalue)
    allocations = []
    for weights in ([0.5, 0.5], [0.2, 0.8], [1 / 3, 1 / 3, 1 / 3], [0.1, 0.45, 0.45]):
        specs = [VariantSpec(f"v{i}", w) for i, w in enumerate(weights)]
        got = np.array([assign("alloc_test", u, specs).variant for u in ids[:100_000]])
        obs = np.array([(got == f"v{i}").sum() for i in range(len(weights))])
        allocations.append({"weights": [round(w, 4) for w in weights], "observed_share": (obs / obs.sum()).round(5).tolist(),
                            "chi2_p": float(stats.chisquare(obs, np.array(weights) * obs.sum()).pvalue)})
    a = np.array([assign("exp_a", u, [VariantSpec("c", 1), VariantSpec("t", 1)]).variant for u in ids[:100_000]])
    b = np.array([assign("exp_b", u, [VariantSpec("c", 1), VariantSpec("t", 1)]).variant for u in ids[:100_000]])
    table = [[int(((a == x) & (b == y)).sum()) for y in ("c", "t")] for x in ("c", "t")]
    indep_p = float(stats.chi2_contingency(table)[1])
    stable = all(assign("exp_a", u, [VariantSpec("c", 1), VariantSpec("t", 1)]).variant == v for u, v in zip(ids[:5000], a[:5000]))
    return {"units": n_units, "hash_throughput_per_s": per_s, "bucket_uniformity_chi2_p_100_bins": uniform_p,
            "allocation": allocations, "cross_experiment_independence": {"table": table, "chi2_p": indep_p},
            "deterministic_reassignment_identical": stable}


# ----------------------------------------------------------------- configurable single experiment (API / dashboard)
def simulate_experiment(n_users: int, control_rate: float, treatment_rate: float, treatment_share: float = 0.5,
                        duration_days: int = 14, alpha: float = 0.05, n_reps: int = 1000, seed: int = 0,
                        experiment_id: str = "sim_experiment") -> dict[str, Any]:
    """One full simulated experiment through the real assignment hash and test, plus repeated
    simulations of the same design for empirical power / false-positive rate / CI coverage."""
    rng = np.random.default_rng(seed)
    specs = [VariantSpec("control", 1 - treatment_share), VariantSpec("treatment", treatment_share)]
    ids = [f"sim_{seed}_{i}" for i in range(n_users)]
    variant = np.array([assign(experiment_id, u, specs).variant for u in ids])
    day = rng.integers(0, duration_days, n_users)                     # arrival day
    is_t = variant == "treatment"
    conv = rng.random(n_users) < np.where(is_t, treatment_rate, control_rate)
    n_c, n_t = int((~is_t).sum()), int(is_t.sum())
    res = binary_test(int(conv[~is_t].sum()), n_c, int(conv[is_t].sum()), n_t, alpha)
    srm_p = float(srm_pvalues(n_c, n_t, treatment_share))
    daily = []
    for d in range(duration_days):
        m = day <= d
        c, t = m & ~is_t, m & is_t
        if c.sum() > 1 and t.sum() > 1:
            r = two_proportion_ztest(conv[c].sum(), c.sum(), conv[t].sum(), t.sum(), alpha)
            daily.append({"day": d + 1, "n": int(m.sum()), "p_value": float(r["p_value"]), "difference": float(r["diff"]),
                          "ci_low": float(r["ci_low"]), "ci_high": float(r["ci_high"])})
    # Repeated experiments with the same design (vectorised; binomial arm sizes model random assignment).
    nt_r = rng.binomial(n_users, treatment_share, n_reps)
    nc_r = n_users - nt_r
    xc, xt = rng.binomial(nc_r, control_rate), rng.binomial(nt_r, treatment_rate)
    rr = two_proportion_ztest(xc, nc_r, xt, nt_r, alpha)
    diff = treatment_rate - control_rate
    xt0 = rng.binomial(nt_r, control_rate)
    r0 = two_proportion_ztest(xc, nc_r, xt0, nt_r, alpha)
    n_c_exp, n_t_exp = n_users * (1 - treatment_share), n_users * treatment_share
    analytic = pw.power_proportions(control_rate, treatment_rate, n_c_exp, n_t_exp, alpha) if diff else None
    plan = None
    if diff and 0 < treatment_rate < 1:
        try:
            plan = pw.sample_size_proportions(control_rate, mde_abs=diff, alpha=alpha, power=0.8,
                                              ratio=treatment_share / (1 - treatment_share))
        except ValueError:
            plan = None
    return {
        "config": {"n_users": n_users, "control_rate": control_rate, "treatment_rate": treatment_rate,
                   "treatment_share": treatment_share, "duration_days": duration_days, "alpha": alpha,
                   "true_difference": diff, "true_relative_lift": diff / control_rate if control_rate else None},
        "single_run": {"result": res.as_dict(), "srm_p_value": srm_p, "daily": daily,
                       "times_significant_during_daily_looks": int(sum(d["p_value"] < alpha for d in daily))},
        "repeated": {"n_reps": n_reps, "empirical_power" if diff else "empirical_false_positive": _rate(rr["p_value"] < alpha),
                     "analytic_power": analytic, "ci_coverage": _rate((rr["ci_low"] <= diff) & (rr["ci_high"] >= diff)),
                     "false_positive_same_design_null": _rate(r0["p_value"] < alpha),
                     "estimate_distribution": {"mean": float(np.mean(rr["diff"])), "sd": float(np.std(rr["diff"])),
                                               "p05": float(np.quantile(rr["diff"], 0.05)), "p95": float(np.quantile(rr["diff"], 0.95))}},
        "sample_size_for_80pct_power": plan,
    }


# ----------------------------------------------------------------- full validation suite
def run_validation(n_sims: int = 20_000, seed: int = 2026, alpha: float = 0.05, quick: bool = False) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    t0 = time.perf_counter()
    small = max(200, n_sims // 5)
    out: dict[str, Any] = {"seed": seed, "alpha": alpha, "n_sims": n_sims}
    out["binary_null"] = [binary_null(p, n, n_sims, alpha, rng) for p, n in
                          ((0.05, 1000), (0.05, 10_000), (0.20, 2000), (0.60, 3000))]
    out["binary_power"] = [binary_power(0.10, lift, n, n_sims, alpha, rng) for lift, n in
                           ((0.05, 15_000), (0.10, 15_000), (0.10, 5000), (0.20, 2000))]
    out["sample_size_formula"] = [sample_size_check(p, l, alpha, 0.8, n_sims, rng) for p, l in ((0.10, 0.10), (0.60, 0.05), (0.03, 0.20))]
    out["continuous_skewed"] = [continuous_study(n, small if not quick else 200, alpha, rng) for n in (50, 200, 1000, 5000)]
    out["continuous_skewed"].append(continuous_study(5000, small if not quick else 200, alpha, rng, rel_lift=0.10))
    out["ratio_metric"] = ratio_coverage(2000, min(small, 5000) if not quick else 100, alpha, rng)
    out["srm"] = srm_study(10_000, n_sims, rng)
    out["srm_large"] = srm_study(200_000, n_sims, rng)
    out["peeking"] = peeking_study(0.10, 500, 20, n_sims, alpha, rng)
    out["multiple_comparisons"] = multiplicity_study(10, 5000, 0.1, n_sims, alpha, rng)
    out["cuped"] = [cuped_study(1000, small, alpha, rho, rng) for rho in (0.5, 0.8)] + \
                   [cuped_study(1000, small, alpha, 0.7, rng, rel_lift=0.02)]
    out["assignment"] = assignment_study(50_000 if quick else 200_000)
    out["runtime_s"] = time.perf_counter() - t0
    return out
