# Experimentation methodology

The engine runs **fixed-horizon, user-randomised A/B(/n) tests**. Its job is to refuse to interpret a result when the
experiment is not valid, and otherwise to report effects with honest uncertainty. Implementation:
`backend/app/experiments/` (`assignment.py`, `stats.py`, `power.py`, `metrics.py`, `analysis.py`, `service.py`).
Every statistical claim here is checked by simulation in [STATISTICAL_VALIDATION.md](STATISTICAL_VALIDATION.md).

## Lifecycle

```mermaid
stateDiagram-v2
  [*] --> draft: POST /v1/experiments (validated design)
  draft --> running: start (assignments served)
  running --> stopped: stop early (recorded)
  running --> completed: planned end reached
  stopped --> completed
  completed --> [*]
```

Every transition is written to `exp.status_history`. The design is pre-registered at creation: hypothesis, primary
metric (exactly one), secondary metrics, guardrails, α, power, relative MDE, minimum runtime and metric window. The
primary metric cannot also be a secondary or guardrail metric.

## Assignment

```
traffic_bucket = SHA-256("{experiment_id}:traffic:{unit_id}")[0:8] / 2^64        ∈ [0, 1)
variant_bucket = SHA-256("{experiment_id}:variant:{unit_id}")[0:8] / 2^64
enrolled       = traffic_bucket < traffic_fraction
variant        = the variant whose cumulative-weight interval contains variant_bucket
```

- **Deterministic**: the same unit always gets the same variant, on any server, without coordination.
- **Independent across experiments**: the experiment id is part of the hash input, so assignments in two concurrent
  experiments are uncorrelated (χ² test in the validation report).
- **Separate salts** for traffic and variant: changing the traffic fraction changes *who* is enrolled, never the
  variant of someone already enrolled.
- **Sticky**: the first assignment is persisted in `exp.assignments`; later weight edits cannot move a unit.
- **Unit = user**. Anonymous visitors are not randomised: a logged-out visitor who signs up mid-test would otherwise
  have two units.

## Exposure, not assignment, defines the analysis population

A user is analysed only if an `experiment_exposure` event shows they actually *saw* the variant (logged by the SDK
once per session when the variant is rendered). Analysing assignments instead would dilute the effect with users who
never reached the changed surface. The transformation layer keeps the **first** exposure per (experiment, user) and
counts users exposed to more than one variant (`n_variant_conflicts`); they stay in their first variant
(intent-to-treat on first exposure).

Metric window: each user's metrics are computed over `metric_window_days` (default 14) after **their own** first
exposure, so early and late enrollees contribute equally long windows. The CUPED covariate uses the 28 days *before*
first exposure, which the treatment cannot have influenced.

## Validity checks (run before any metric is interpreted)

| Check | Method | Consequence |
|---|---|---|
| Sample ratio mismatch | χ² goodness of fit of exposed users per variant vs configured weights, **p < 0.001** | `invalid` recommendation, critical warning |
| Exposure integrity | recompute every exposed user's variant from the hash and compare with the logged variant; > 1% mismatch | `invalid` |
| Variant conflicts | users exposed to several variants | warning |
| Unknown variants | exposures to variants not in the config | excluded + warning |
| Runtime | (analysis end − start) < `min_runtime_days` | warning: weekly seasonality not averaged out |
| Peeking | each analysis of a *running* experiment is counted; status `running` always yields `keep_running` | warning with the measured false-positive inflation |
| Sample size | smallest arm < required n for the planned MDE and power | warning: non-significance is not evidence of no effect; significant estimates are inflated |
| Novelty | inverse-variance weighted slope of the effect across exposure weeks; significant and opposite in sign to the overall effect | warning: long-run effect may be smaller |
| External validity | always | standing caveat |

Why p < 0.001 for SRM: the check runs on every analysis of every experiment. At 0.05 one valid experiment in twenty
would be flagged; 0.001 keeps false alarms rare while still detecting real logging losses at realistic sample sizes
(see section 6 of the validation report for its power — and its blind spot on small experiments, which the
exposure-integrity check covers).

## Statistical tests

| Metric type | Test | Interval |
|---|---|---|
| Binary | two-proportion z-test with pooled SE | Wald CI on the difference (unpooled SE); relative lift CI via the delta method on log(p_t / p_c) |
| Binary, any expected cell count < 10 | Fisher's exact test | Newcombe hybrid score interval |
| Continuous | Welch's t-test (unequal variances, Welch–Satterthwaite df) | t interval; plus a percentile bootstrap CI (1,000 resamples) as a cross-check |
| Continuous with CUPED | Welch on Y − θ(X − X̄), θ = Cov(X, Y)/Var(X), applied only if variance falls by > 1% | lift stays relative to the *unadjusted* control mean |
| Ratio (AOV) | z-test with delta-method variance of Σnum/Σden, user as the unit | normal interval |

Notes:

- **Why pooled SE for the p-value but unpooled for the CI**: under H₀ the rates are equal, so pooling is the correct
  null variance; the CI describes the alternative, where they differ.
- **Why the delta method for ratios**: orders from one user are correlated. Treating orders as independent
  (a t-test on order values) understates the variance and inflates false positives.
- **Why Welch, not Student**: variances differ whenever the treatment changes spread; Welch costs nothing when they
  do not.
- **Skewed revenue**: the validation report shows Welch remains calibrated from a few hundred users per arm for
  revenue-like data (80% zeros, lognormal tail); at smaller n it is conservative.

## Multiple comparisons

- Primary metric: Holm adjustment across treatment arms (A/B/n).
- Secondary metrics: Holm across all secondary metric × arm comparisons; secondary results are labelled exploratory.
- Guardrails are *not* corrected: correction would make it harder to detect harm, the opposite of their purpose.
- A warning is added whenever more than three comparisons are made.

## Guardrails: non-inferiority, not significance

A guardrail **passes** only if its CI rules out harm larger than the margin (default 2% relative). For a
higher-is-better metric: `fail` if the whole relative CI is below 0, `pass` if the lower bound is above −margin,
otherwise `inconclusive`. Mirrored for lower-is-better metrics (e.g. cancellation rate). A non-significant guardrail
is therefore not automatically "safe".

## Power and sample size

```
n_control = (z_{1−α/2} · √(p̄(1−p̄)(1 + 1/k)) + z_{1−β} · √(p₁(1−p₁) + p₂(1−p₂)/k))² / (p₂ − p₁)²
n_treat   = k · n_control                    (k = treatment / control allocation ratio)
```

Means: `n_control = (z_{1−α/2} + z_{1−β})² σ² (1 + 1/k) / δ²`. MDE is obtained by inverting power numerically.
Cross-checked against statsmodels (Cohen's h) in the tests, and simulated in the validation report (the formula's n
gives 80.0–80.2% simulated power). With several treatment arms, planning uses α / (number of arms).

## Decision rules

| Recommendation | When |
|---|---|
| `invalid` | SRM or exposure-integrity failure: metric results are not shown as interpretable |
| `keep_running` | experiment still running (fixed horizon) |
| `do_not_ship` | primary metric significantly worse (after Holm) |
| `investigate_tradeoff` | primary significantly better but a guardrail failed |
| `ship_candidate` | primary significantly better, no failed guardrail; reasons list the lift and CI, plus caveats (under-powered → likely inflated, inconclusive guardrails, CI includes trivially small effects) |
| `no_detectable_effect` | none of the above; reports the MDE the sample could detect, so "no effect" is not over-claimed |

The output is a *recommendation*; launch decisions also weigh cost, strategy and effects outside the metric window.

## Results on the seeded dataset (seed 42, 20,000 users)

The generator knows the true effects, so the engine can be checked against them
(`backend/reports/generator_truth.json`, analysis via `GET /v1/experiments/{id}/results`):

| Experiment | Truth | Engine result | Assessment |
|---|---|---|---|
| `onboarding_tour` | active-days λ × 1.08; **30% of mobile treatment exposures not logged** | SRM p = 5 × 10⁻⁸ → `invalid` | correct: the logging bug is caught and the biased metric result is withheld |
| `pricing_page_aa` | A/A, no effect | +1.0% (CI −8.9% to +12.1%), p = 0.84 → `no_detectable_effect` | correct |
| `checkout_redesign_v2` | × 1.10 on P(purchase \| checkout) | +4.4% (CI −1.2% to +10.2%), p = 0.12 → `no_detectable_effect` | **a miss (Type II error)**. The CI contains the truth. The planned 8% MDE had 81% power, but the effect on the 14-day "any purchase" metric is smaller than the 10% per-checkout effect because users with several checkouts often buy anyway. The engine reports that effects below ~7.9% could not be reliably detected, so it does not claim "no effect" |
| `recs_carousel` | carousel_b × 1.12 on add-to-cart, carousel_a none | carousel_b +5.8% (p = 0.084, Holm 0.17); carousel_a −2.3% → `no_detectable_effect` + `insufficient_sample` warning (55% power) | correct given the sample: the test was under-powered and says so |

These are single realisations; the Monte Carlo report gives the long-run error rates. Note: the seed was not tuned to
make results look better. The checkout miss is kept because it shows the behaviour that matters: under-powered tests
miss real effects, and the tool must not turn "not significant" into "no effect".

## Known limitations

- Fixed-horizon only: no sequential testing (mSPRT / alpha spending). Peeking is detected and warned about, not corrected.
- No variance-reduction beyond CUPED with a single covariate; no stratification or regression adjustment.
- No interference handling (marketplaces, social features) and no cluster randomisation.
- No heterogeneous-treatment-effect analysis; segment breakdowns of experiment results are deliberately absent to
  avoid uncorrected subgroup fishing.
- Long-term effects beyond the metric window and holdouts are out of scope.
- Bayesian reporting is not offered; all inference is frequentist.
