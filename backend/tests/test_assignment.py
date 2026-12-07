"""Deterministic assignment: stability, allocation ratios, traffic, independence."""
import numpy as np
import pytest
from scipy import stats

from app.experiments.assignment import VariantSpec, assign, choose_variant, hash_bucket

AB = [VariantSpec("control", 1), VariantSpec("treatment", 1)]
IDS = [f"user_{i}" for i in range(40_000)]


def test_same_unit_always_gets_same_variant():
    first = [assign("exp1", u, AB).variant for u in IDS[:2000]]
    again = [assign("exp1", u, AB).variant for u in IDS[:2000]]
    assert first == again


def test_bucket_is_uniform():
    b = np.array([hash_bucket("exp1", u) for u in IDS])
    counts, _ = np.histogram(b, bins=50, range=(0, 1))
    assert stats.chisquare(counts).pvalue > 0.001
    assert 0 <= b.min() and b.max() < 1


@pytest.mark.parametrize("weights", [[1, 1], [0.2, 0.8], [1, 1, 1], [0.1, 0.3, 0.6]])
def test_allocation_matches_configured_ratios(weights):
    specs = [VariantSpec(f"v{i}", w) for i, w in enumerate(weights)]
    got = [assign("alloc", u, specs).variant for u in IDS]
    obs = np.array([got.count(f"v{i}") for i in range(len(weights))])
    exp = np.array(weights) / sum(weights) * len(IDS)
    assert stats.chisquare(obs, exp).pvalue > 0.001
    assert np.allclose(obs / len(IDS), np.array(weights) / sum(weights), atol=0.01)


def test_assignments_independent_across_experiments():
    a = np.array([assign("exp_a", u, AB).variant == "treatment" for u in IDS])
    b = np.array([assign("exp_b", u, AB).variant == "treatment" for u in IDS])
    table = [[np.sum(a & b), np.sum(a & ~b)], [np.sum(~a & b), np.sum(~a & ~b)]]
    assert stats.chi2_contingency(table)[1] > 0.001


def test_traffic_fraction_enrols_expected_share_and_does_not_move_variants():
    full = {u: assign("t", u, AB, 1.0).variant for u in IDS[:10_000]}
    part = {u: assign("t", u, AB, 0.3) for u in IDS[:10_000]}
    enrolled = [u for u, a in part.items() if a.enrolled]
    assert abs(len(enrolled) / 10_000 - 0.3) < 0.02
    # Units enrolled at 30% traffic have the same variant they get at 100% traffic.
    assert all(part[u].variant == full[u] for u in enrolled)
    # Ramping 30% → 60% keeps everyone already enrolled.
    ramp = {u: assign("t", u, AB, 0.6) for u in enrolled}
    assert all(a.enrolled and a.variant == full[u] for u, a in ramp.items())


def test_choose_variant_boundaries():
    specs = [VariantSpec("a", 1), VariantSpec("b", 3)]
    assert choose_variant(0.0, specs) == "a"
    assert choose_variant(0.2499, specs) == "a"
    assert choose_variant(0.25, specs) == "b"
    assert choose_variant(0.9999999999, specs) == "b"


def test_invalid_config_rejected():
    with pytest.raises(ValueError):
        assign("x", "u", [])
    with pytest.raises(ValueError):
        assign("x", "u", AB, traffic_fraction=0)
