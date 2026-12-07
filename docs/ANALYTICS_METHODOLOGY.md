# Analytics methodology

How each analysis is computed, which choices were made, and what each one can and cannot tell you. Exact formulas are
in [METRIC_DEFINITIONS.md](METRIC_DEFINITIONS.md); this document explains the *why*.

## Where the numbers come from

```mermaid
flowchart LR
  E[core.events<br/>clean, deduplicated] --> UD[analytics.user_daily<br/>user × day counters]
  E --> F[Funnels<br/>ordered step search]
  E --> C[Cohorts on arbitrary events]
  E --> X[Experiment metric windows]
  UD --> A[Activity, overview, revenue KPIs,<br/>segmentation, feature adoption]
  O[core.orders] --> R[Revenue, LTV, RFM]
  S[core.subscriptions] --> M[MRR, membership churn]
```

- **Pre-aggregation**: `analytics.user_daily` holds one row per active user-day (≈ 1/7 of the event rows). Activity,
  overview, segmentation and most revenue queries read it, which keeps 90-day dashboards under a second or two
  on a laptop (see [BENCHMARKS.md](BENCHMARKS.md)).
- **Event-level queries** are used where order or timing matters: funnels, cohorts anchored on arbitrary events,
  experiment metric windows.
- **Caching**: API results are cached keyed on the pipeline watermark, so they are invalidated exactly when new data is
  transformed, never served stale and never recomputed needlessly.

## Funnels

*Question:* of the actors who started a journey, how many completed each subsequent step, in order, within a window?

- Implemented as a chain of SQL CTEs: step 1 = each actor's first qualifying event in the range; step k = the
  earliest qualifying event after step k−1 and within `window_days` of entry. This is a *strict-order,
  first-entry* funnel; it does not let a later step-1 event "restart" the funnel, which would inflate conversion for
  actors with many attempts.
- Actors, not users, so pre-signup steps (landing page → signup) are measured; once a visitor signs up, earlier
  anonymous events are stitched to the user and the funnel follows them across the boundary.
- Breakdowns use first-touch user attributes (channel, campaign, segment, region, device), or the device of the entry
  event (`entry_device`) for questions about the session itself.
- Comparison with the previous period re-runs the same definition on the preceding equal-length range.
- **Caveat**: entrants near the end of the data have less than the full window to convert; the API flags this
  (`window_truncated`).

## Cohort retention

*Question:* of a fixed group of users who started at the same time, how many come back k periods later?

- Period k is relative to each user's own anchor date, not calendar periods: a user who signed up on a Sunday and one
  who signed up on a Monday both get exactly seven days for "week 0".
- Classic retention (active *in* period k) and unbounded retention (active in k *or later*) answer different
  questions — habit vs. eventual return — and both are offered.
- **Incomplete periods are masked**, not shown as zero. A cohort that signed up 10 days ago has no week-2 value;
  showing 0% would fabricate a drop-off at the right edge of every cohort table.
- The summary curve is a cohort-size-weighted average over cohorts that completed the period, so small cohorts do
  not dominate. Its long-horizon points necessarily come from fewer, older cohorts; the heatmap shows which.
- Cohort retention is not "returning users": it follows a fixed group; DAU/MAU counts whoever shows up.

## Activity

- WAU/MAU are **rolling** distinct counts, computed in O(n log n) by merging each user's active days into
  [day, day + window) segments and summing a difference array — not by a 28-day self-join per date.
- MAU uses a 28-day window so each window contains every weekday exactly four times; a 30-day window makes
  stickiness oscillate with the weekday mix.
- Growth accounting (new / retained / resurrected / churned per ISO week) decomposes the change in weekly actives,
  which a single WAU line hides.

## Revenue and LTV

- Revenue is computed from `core.orders`, one row per `order_id`, so client double-fires and retries cannot inflate
  it; refunds are not modelled (see limitations).
- **Realised LTV** is the mean cumulative revenue in the first N days after signup *for users observed for all N
  days*. It is a measurement, not a forecast. Including recent signups would bias it down (they have not had time to
  spend); extrapolating would require assumptions this project does not validate.
- The **heuristic LTV** (revenue per buyer-month × margin ÷ monthly buyer churn) is shown only as a cross-check with
  its assumptions spelled out. It assumes constant spend and churn and treats one month without an order as churn,
  so it is sensitive to purchase frequency.
- **Campaign value** compares campaigns over a fixed 90-day post-signup window and only for users with a full window,
  so old campaigns are not favoured by longer exposure. Differences are associations: campaigns attract different
  people.

## Segmentation

- **RFM scores** use the empirical CDF (ceil(5 · cume_dist)) rather than NTILE. With integer frequencies most users
  have F = 1; NTILE would split identical customers across scores 1–3 arbitrarily, the CDF gives them the same score.
- **Engagement score** combines percentile ranks, so it is scale-free and robust to outliers, but it is *relative*: a
  user's score changes when others change. Weights (0.4 active days, 0.2 each sessions / features / orders) are a
  documented product judgement, not a fitted model.
- **Lifecycle stages** are rule-based thresholds on recency; they are operational labels for targeting, not estimates.
- **K-means** (optional): log1p then standardisation (behavioural counts are heavy-tailed; without the transform the
  clusters just separate the top 1% of users). k is chosen by silhouette on a sample; the stability of the chosen
  solution is reported as the mean adjusted Rand index across random seeds. Clusters are descriptive; they are not
  validated as predictive or actionable.

## Feature adoption: association is not causation

The dashboard reports adoption, repeat usage and week-over-week feature retention, and one comparison that invites
causal misreading: retention of early adopters vs non-adopters. On the seeded data:

| Feature | Naive retention gap | Gap within early-engagement strata | Share explained by engagement | Causal effect in the generator |
|---|---:|---:|---:|---|
| price_alerts | +25.0 pp | +9.8 pp | 61% | none |
| wishlist | +24.9 pp | +10.5 pp | 58% | **yes** (churn hazard × 0.9) |
| saved_search | +24.1 pp | +8.5 pp | 65% | none |
| recommendations | +23.4 pp | +9.8 pp | 58% | none |
| product_compare | +22.2 pp | +7.2 pp | 67% | none |

Population: users who signed up ≥ 56 days before the data end with ≥ 2 active days in their first 14 days. Outcome:
active on any of days 28–55 after signup.

Stratifying by early engagement removes ~60% of the naive gap, yet **every** feature still shows a ~7–10 pp gap, and
the one feature with a real causal effect is indistinguishable from the four without. Engagement is measured
imperfectly, so residual confounding remains. This is the reason the dashboard labels the chart "association, not
causation" and the product implication is: to know whether a feature *causes* retention, run an experiment (e.g.
promote the feature to a random half of new users).

## Churn prediction (ML extension)

*Question:* which currently active users will be inactive for the next 28 days?

- **Temporal design.** Snapshots every 28 days. Features use only data up to the cutoff; labels use the 28 days after
  it. Train on the 2026-06-16, 07-14 and 08-11 snapshots, tune the decision threshold on 09-08, test once on 10-06.
  Label windows never overlap the test features, so there is no leakage from the future.
- **Population**: users active in the 28 days before the cutoff with tenure ≥ 14 days (17,167 training rows, 6,202
  test rows; churn base rate 31.0% / 27.3%).
- **Features**: recency, active days in 7/28/90 days, sessions, product views, add-to-cart, orders and revenue,
  distinct features used, tenure, subscriber flag, 7-vs-28-day activity trend, channel, segment, device.

| Model | ROC-AUC | PR-AUC | Brier | ECE |
|---|---:|---:|---:|---:|
| Heuristic: rank by days since last activity (no training) | 0.813 | 0.605 | — | — |
| Logistic regression, recency only | 0.813 | 0.605 | 0.146 | 0.032 |
| Logistic regression, all features | 0.855 | 0.703 | 0.130 | 0.021 |
| Histogram gradient boosting | **0.863** | **0.734** | **0.125** | **0.007** |

- The recency heuristic is the bar to clear: it already reaches 0.81 ROC-AUC. Gradient boosting adds +0.13 PR-AUC,
  which is the more relevant metric at a 27% base rate.
- Calibration (Brier, expected calibration error, reliability curve) is reported because predicted probabilities are
  used for prioritisation, not just ranking.
- **Permutation importance** on the test set: days since last activity (0.17 PR-AUC drop), active days in 90 days
  (0.12), distinct features (0.02). This is *predictive reliance*, not causal: the model using
  `distinct_features_28` does not imply that pushing features prevents churn (see the previous section).

## Limitations

- Synthetic data: behaviour is generated from a parametric model, so methods are exercised on realistic *shapes*
  (heavy tails, seasonality, confounding, data faults), not on real users.
- No refunds, returns or partial cancellations; revenue is gross.
- Attribution is first-touch only; no multi-touch or incrementality modelling of campaigns.
- Time zones: all dates are UTC; "day" for a user in UTC−8 is shifted.
- Bot filtering is not implemented.
