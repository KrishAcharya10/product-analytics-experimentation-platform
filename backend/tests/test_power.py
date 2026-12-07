"""Power / sample-size calculations: reference values, internal consistency, and simulation."""
import numpy as np
import pytest

from app.experiments import power as pw
from app.experiments.stats import two_proportion_ztest


def test_sample_size_reference_value():
    # Classic example: baseline 10%, detect 10% → 11% (two-sided α=0.05, 80% power) ≈ 14,750 per arm.
    r = pw.sample_size_proportions(0.10, mde_rel=0.10)
    assert 14_600 <= r["n_control"] <= 14_900
    # Cohen's h approximation from statsmodels agrees within 2%.
    assert r["n_control"] == pytest.approx(r["n_control_statsmodels_cohens_h"], rel=0.02)


def test_power_at_planned_n_is_target():
    r = pw.sample_size_proportions(0.2, mde_rel=0.05, power=0.9)
    assert pw.power_proportions(0.2, 0.21, r["n_control"], r["n_treatment"]) == pytest.approx(0.9, abs=0.005)


def test_mde_inverts_power():
    d = pw.mde_proportions(0.1, 5000, 5000)
    assert pw.power_proportions(0.1, 0.1 + d, 5000, 5000) == pytest.approx(0.8, abs=1e-6)


def test_unequal_allocation_needs_more_units():
    eq = pw.sample_size_proportions(0.1, mde_rel=0.1, ratio=1)
    uneq = pw.sample_size_proportions(0.1, mde_rel=0.1, ratio=0.25)
    assert uneq["n_total"] > eq["n_total"]


def test_continuous_formula_and_inverse():
    r = pw.sample_size_means(sd=10, mde_abs=1)
    # (1.96 + 0.8416)^2 * 100 * 2 / 1 ≈ 1570
    assert r["n_control"] == pytest.approx(1570, abs=2)
    assert pw.power_means(10, 1, r["n_control"], r["n_control"]) == pytest.approx(0.8, abs=0.005)
    assert pw.mde_means(10, r["n_control"], r["n_control"]) == pytest.approx(1, rel=0.002)


def test_planned_sample_achieves_power_in_simulation():
    rng = np.random.default_rng(11)
    plan = pw.sample_size_proportions(0.3, mde_rel=0.08)
    n = plan["n_control"]
    xc, xt = rng.binomial(n, 0.3, 20_000), rng.binomial(n, 0.3 * 1.08, 20_000)
    emp = (two_proportion_ztest(xc, n, xt, n)["p_value"] < 0.05).mean()
    assert emp == pytest.approx(0.8, abs=0.015)


def test_invalid_inputs():
    with pytest.raises(ValueError):
        pw.sample_size_proportions(0.95, mde_rel=0.1)
    with pytest.raises(ValueError):
        pw.sample_size_proportions(0.1, mde_rel=0)
