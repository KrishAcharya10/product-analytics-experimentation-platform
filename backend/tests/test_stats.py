"""Statistical calculations checked against SciPy / statsmodels reference implementations
and against hand-computed values."""
import numpy as np
import pytest
from scipy import stats
from statsmodels.stats.multitest import multipletests
from statsmodels.stats.proportion import confint_proportions_2indep, proportions_ztest

from app.experiments.stats import (adjust_pvalues, binary_test, bootstrap_mean_diff_ci, continuous_test, cuped_adjust,
                                   ratio_test, srm_test, two_proportion_ztest, welch_from_moments)


def test_two_proportion_matches_statsmodels():
    x_c, n_c, x_t, n_t = 480, 5000, 545, 5000
    r = binary_test(x_c, n_c, x_t, n_t)
    z_ref, p_ref = proportions_ztest([x_t, x_c], [n_t, n_c])
    assert r.statistic == pytest.approx(z_ref, rel=1e-9)
    assert r.p_value == pytest.approx(p_ref, rel=1e-9)
    lo, hi = confint_proportions_2indep(x_t, n_t, x_c, n_c, method="wald", compare="diff")
    assert (r.ci_low, r.ci_high) == pytest.approx((lo, hi), rel=1e-9)
    assert r.difference == pytest.approx(0.013)
    assert r.relative_lift == pytest.approx(0.013 / 0.096)
    assert r.assumptions_ok and "z-test" in r.method


def test_hand_computed_z():
    # p_c = 0.10, p_t = 0.12, n = 2000 each; pooled p = 0.11
    r = two_proportion_ztest(200, 2000, 240, 2000)
    se = np.sqrt(0.11 * 0.89 * (2 / 2000))
    assert float(r["z"]) == pytest.approx(0.02 / se)
    assert float(r["p_value"]) == pytest.approx(2 * stats.norm.sf(0.02 / se))


def test_relative_lift_ci_contains_point_and_is_asymmetric():
    r = binary_test(100, 1000, 130, 1000)
    assert r.rel_ci_low < r.relative_lift < r.rel_ci_high
    assert (r.rel_ci_high - r.relative_lift) > (r.relative_lift - r.rel_ci_low)  # log-scale interval


def test_small_counts_fall_back_to_fisher_and_newcombe():
    r = binary_test(2, 40, 7, 40)
    assert not r.assumptions_ok
    assert "Fisher" in r.method
    assert r.p_value == pytest.approx(stats.fisher_exact([[7, 33], [2, 38]])[1])
    lo, hi = confint_proportions_2indep(7, 40, 2, 40, method="newcomb", compare="diff")
    assert (r.ci_low, r.ci_high) == pytest.approx((lo, hi))


def test_welch_matches_scipy():
    rng = np.random.default_rng(1)
    a, b = rng.normal(10, 2, 300), rng.normal(10.5, 4, 500)
    r = continuous_test(a, b)
    ref = stats.ttest_ind(b, a, equal_var=False)
    assert r.statistic == pytest.approx(ref.statistic, rel=1e-9)
    assert r.p_value == pytest.approx(ref.pvalue, rel=1e-9)
    ci = ref.confidence_interval(0.95)
    assert (r.ci_low, r.ci_high) == pytest.approx((ci.low, ci.high), rel=1e-9)


def test_welch_vectorised_equals_scalar():
    rng = np.random.default_rng(2)
    a, b = rng.normal(0, 1, (5, 100)), rng.normal(0.2, 1, (5, 100))
    v = welch_from_moments(a.mean(1), a.var(1, ddof=1), 100, b.mean(1), b.var(1, ddof=1), 100)
    for i in range(5):
        assert v["p_value"][i] == pytest.approx(stats.ttest_ind(b[i], a[i], equal_var=False).pvalue)


def test_ratio_delta_method_matches_bootstrap():
    rng = np.random.default_rng(3)
    n = 3000
    oc, ot = rng.poisson(0.7, n), rng.poisson(0.7, n)
    rc = np.array([rng.lognormal(3.5, 0.6, k).sum() for k in oc])
    rt = np.array([rng.lognormal(3.5, 0.6, k).sum() for k in ot])
    r = ratio_test(rc, oc, rt, ot)
    # Bootstrap SE of the difference in ratios, resampling users.
    B = 1500
    ic, it = rng.integers(0, n, (B, n)), rng.integers(0, n, (B, n))
    d = rt[it].sum(1) / ot[it].sum(1) - rc[ic].sum(1) / oc[ic].sum(1)
    se_delta = (r.ci_high - r.ci_low) / (2 * 1.959964)
    assert se_delta == pytest.approx(d.std(), rel=0.08)


def test_srm_matches_scipy_and_detects_imbalance():
    ok = srm_test([5000, 5050], [0.5, 0.5])
    assert ok["p_value"] == pytest.approx(stats.chisquare([5000, 5050]).pvalue)
    assert ok["p_value"] > 0.001
    bad = srm_test([5000, 4600], [0.5, 0.5])
    assert bad["p_value"] < 0.001
    three = srm_test([3300, 3400, 3300], [1, 1, 1])
    assert three["expected"] == pytest.approx([3333.33, 3333.33, 3333.33], rel=1e-4)


def test_holm_matches_statsmodels():
    p = [0.01, 0.04, 0.03, 0.20]
    assert adjust_pvalues(p) == pytest.approx(list(multipletests(p, method="holm")[1]))


def test_cuped_theta_and_unbiasedness():
    rng = np.random.default_rng(4)
    x = rng.normal(0, 1, 20_000)
    y = 2.0 * x + rng.normal(0, 1, 20_000)
    y_adj, theta, vr = cuped_adjust(y, x)
    assert theta == pytest.approx(2.0, abs=0.03)
    assert y_adj.mean() == pytest.approx(y.mean())          # mean preserved
    assert vr == pytest.approx(0.8, abs=0.02)                # 1 − 1/5


def test_bootstrap_ci_brackets_difference():
    rng = np.random.default_rng(5)
    a, b = rng.exponential(1, 2000), rng.exponential(1.2, 2000)
    lo, hi = bootstrap_mean_diff_ci(a, b)
    assert lo < b.mean() - a.mean() < hi
