# Technical interview walkthrough

A 10–15 minute narrative for presenting the project, followed by likely questions with answers grounded in the code
and the measured results.

## The two-minute version

> "I built a product analytics and experimentation platform end to end: a TypeScript SDK and a FastAPI ingestion
> service that validates events against a versioned schema registry; PostgreSQL with an immutable raw layer and an
> incremental, replayable transformation into clean and aggregated layers; analytics for funnels, cohorts,
> segmentation, revenue and feature adoption; and an experimentation engine with deterministic assignment, validity
> checks and the standard tests. To make it verifiable I generate a synthetic business with **known** true effects
> and injected data faults, so I can check every method against the truth — and I validated the statistics by
> running the production code through Monte Carlo simulations. The dashboard is React and only renders server
> results."

## Walkthrough (follow the data)

1. **Event contract** — open `backend/app/ingestion/event_schemas.json` and `docs/EVENT_TAXONOMY.md` (generated from
   it). Points: versioned schemas, identity rules, PII denylist, unknown properties stripped.
2. **Ingestion** — `app/ingestion/service.py`. Each event validated independently; idempotency through the
   client-generated `event_id` and `ON CONFLICT DO NOTHING`; rate limiting counts events not requests; invalid events
   stored with error codes rather than dropped. Show the SDK retrying with the *same* ids (SDK tests).
3. **Transformation** — `app/pipeline/transform.py`. Watermark on arrival `seq` so late events are never missed;
   identity stitching backfills pre-signup events; content dedup catches double-fires that idempotency cannot;
   only affected (user, date) pairs are recomputed; replay reproduces the incremental result (test).
4. **Data quality** — the generator injects ten kinds of faults; `docs/DATA_QUALITY.md` reconciles them. Highlight:
   the volume-anomaly check finds exactly the three days of the injected tracking outage (robust z ≈ −8).
5. **Analytics** — pick funnels (strict order, first entry, window) and cohorts (incomplete periods masked rather
   than shown as zero). Then the feature-adoption table: stratifying by engagement removes ~60% of the naive
   retention gap, yet the one feature with a real causal effect is indistinguishable from four without one. That is
   the argument for experiments.
6. **Experimentation** — `app/experiments/analysis.py`. Validity first (SRM, exposure integrity vs the hash,
   runtime, peeking), then tests (z / Fisher, Welch + CUPED, delta method), Holm, non-inferiority guardrails, power,
   novelty trend, and a decision with reasons.
7. **Results against ground truth** — onboarding: the injected logging bug is caught by SRM (p = 5 × 10⁻⁸) and the
   result is withheld. Checkout: a real +10% per-checkout effect is *missed* (+4.4%, p = 0.12) — and the tool says
   "effects below ~7.9% could not be detected" instead of "no effect". A/A: no effect found.
8. **Statistical validation** — `docs/STATISTICAL_VALIDATION.md`: false-positive rates 4.7–5.2%, CI coverage
   94.8–95.3%, simulated power matches analytic within 1 pp, peeking at 20 looks gives 24.5% false positives,
   Holm brings 10-metric FWER from 40% to 5.1%, CUPED variance reduction equals ρ².
9. **Performance** — `docs/BENCHMARKS.md`, all from a script; mention index deferral on replay and the
   watermark-keyed result cache.

## Likely questions

**Why PostgreSQL rather than a warehouse or Kafka?**
At this volume a single PostgreSQL gives transactions across ingest, transform and erasure, `ON CONFLICT`
idempotency and `COPY`. The layering (raw → core → analytics) is the same one would use with Kafka and a columnar
warehouse; `ARCHITECTURE.md` lists what changes at which scale.

**How do you guarantee exactly-once processing?**
At-least-once delivery from the SDK (retries) + idempotent writes by `event_id` gives effectively-once storage. The
transform processes `seq > watermark` and advances the watermark in the same transaction as its writes, so a crash
re-processes the whole increment or none of it.

**What happens when an event arrives three days late?**
It gets the next `seq`, is flagged `is_late`, and the next run recomputes that user's affected day, their sessions
and that date's daily metrics. Historical numbers change; the DQ page shows the lag distribution.

**Why is SRM's threshold 0.001?**
It runs on every analysis; at 0.05 one valid experiment in twenty would be flagged. The validation report shows the
trade-off: at 200k units a 2% exposure loss is caught 88% of the time; at 10k units almost never — which is why the
exposure-integrity check (logged variant vs recomputed hash) exists too.

**Why pooled SE for the test but unpooled for the CI?**
The p-value is computed under H₀ (equal rates) where pooling is correct; the interval describes the alternative.

**How do you handle revenue's skew?**
Welch's t-test on per-user revenue (zeros included). Simulations show it is calibrated from a few hundred users per
arm for this distribution and conservative below. A bootstrap CI is reported alongside; CUPED reduces variance by
ρ² (validated).

**Why the delta method for AOV?**
AOV is a ratio of sums over users; orders from one user are correlated. Treating orders as independent understates
variance. The delta method keeps the user as the randomisation and analysis unit.

**What if someone checks results daily?**
Every analysis of a running experiment is counted; the recommendation stays `keep_running` until the planned end,
and the warning quotes the simulated inflation (≈ 5× at 20 looks). Sequential testing is the listed extension.

**Isn't a non-significant result evidence of no effect?**
No. The checkout experiment is the example: real effect, not detected. The engine reports the detectable effect
size for the achieved sample so "no detectable effect" is not read as "no effect".

**How would you tell whether a feature causes retention?**
Not from adoption data: the stratified analysis still shows ~7–10 pp gaps for features with zero causal effect.
Randomise exposure to the feature (or an encouragement design) and measure retention as the primary metric.

**How is privacy handled?**
Allow-listed properties, a PII denylist, scrubbing of free text, no IP or user agent stored; erasure deletes the user
and linked anonymous ids from every layer in one transaction, rebuilds aggregates, and blocks re-ingestion via a
salted hash; retention never deletes untransformed data.

**How did you test it?**
88 backend tests (unit, statistical with fixed seeds, and integration against a real PostgreSQL), 7 SDK tests,
the Monte Carlo suite, and hand-checked funnel/cohort fixtures. The analytics tests assert exact counts on small
constructed datasets rather than snapshotting outputs.

**What would you do next?**
Sequential testing; partitioning and a queue in front of ingestion; Redis for the limiter and cache; access control
on the analytics API; real-user validation of the engagement score and churn model; refunds and multi-touch
attribution.

**What was hardest / what went wrong?**
- The first version of the onboarding experiment's SRM bug was too small to detect at the sample size — which
  became the motivation for measuring SRM power and adding the exposure-integrity check.
- Bulk loading consumed the sequence twice through a staging table created with `LIKE … INCLUDING DEFAULTS`;
  caught because the watermark ran ahead of the row count.
- A volume-anomaly false positive from experiment exposures ending on schedule: the fix was to exclude
  schedule-driven events from that check, not to raise the threshold.
