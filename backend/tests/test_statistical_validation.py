"""Monte Carlo properties of the engine (smaller versions of the full validation suite).
Tolerances are ±4 Monte Carlo standard errors so the tests are stable but still meaningful."""
import numpy as np
import pytest

from app.simulation import montecarlo as mc

N = 20_000
SE_05 = np.sqrt(0.05 * 0.95 / N)


@pytest.fixture()
def rng():
    return np.random.default_rng(123)


@pytest.mark.parametrize("p,n", [(0.05, 2000), (0.3, 3000)])
def test_false_positive_rate_is_nominal(rng, p, n):
    r = mc.binary_null(p, n, N, 0.05, rng)
    assert abs(r["false_positive"]["rate"] - 0.05) < 4 * SE_05
    assert abs(r["ci_coverage"]["rate"] - 0.95) < 4 * SE_05


def test_empirical_power_matches_analytic(rng):
    r = mc.binary_power(0.1, 0.1, 15_000, N, 0.05, rng)
    se = np.sqrt(r["analytic_power"] * (1 - r["analytic_power"]) / N)
    assert abs(r["empirical_power"]["rate"] - r["analytic_power"]) < 4 * se + 0.005
    assert abs(r["rel_ci_coverage"]["rate"] - 0.95) < 4 * SE_05


def test_winners_curse_significant_estimates_overstate_effect(rng):
    r = mc.binary_power(0.1, 0.1, 4000, N, 0.05, rng)
    assert r["mean_rel_lift_when_significant"] > 0.13


def test_srm_check_false_alarm_rate_and_detection(rng):
    # 5% treatment logging loss: chi2 ≈ 12.8 at n=20k (p≈3e-4, borderline), ≈ 32 at n=50k.
    r = mc.srm_study(50_000, N, rng, loss_rates=(0.0, 0.05))["results"]
    assert r[0]["detection_rate_p<0.001"]["rate"] < 0.003
    assert r[1]["detection_rate_p<0.001"]["rate"] > 0.9


def test_peeking_inflates_false_positives(rng):
    r = mc.peeking_study(0.1, 500, 20, 5000, 0.05, rng)
    assert abs(r["fixed_horizon"]["rate"] - 0.05) < 0.012
    assert r["stop_at_first_significant_by_number_of_looks"]["20"]["rate"] > 0.15


def test_holm_controls_family_wise_error(rng):
    r = mc.multiplicity_study(10, 3000, 0.1, N, 0.05, rng)
    assert r["family_wise_error_uncorrected"]["rate"] > 0.35
    assert r["family_wise_error_holm"]["rate"] < 0.05 + 4 * SE_05


def test_cuped_keeps_type_one_error_and_reduces_variance(rng):
    r = mc.cuped_study(500, 2000, 0.05, 0.8, rng)
    assert r["false_positive_cuped"]["rate"] < 0.075
    assert r["mean_variance_reduction"] == pytest.approx(0.64, abs=0.03)


def test_simulate_experiment_end_to_end():
    r = mc.simulate_experiment(20_000, 0.10, 0.12, n_reps=2000, seed=3)
    assert r["single_run"]["srm_p_value"] > 0.001
    assert abs(r["repeated"]["empirical_power"]["rate"] - r["repeated"]["analytic_power"]) < 0.04
    assert abs(r["repeated"]["false_positive_same_design_null"]["rate"] - 0.05) < 0.02
