# Metric definitions

One definition per metric, used identically by the API, the dashboard and the tests. Where a metric can reasonably be
defined several ways, the choice and the reason are stated. Code references point at the single implementation.

## Common conventions

| Term | Definition |
|---|---|
| **Active user** | an *identified* user (`user_id`) with ≥ 1 user event on the day. The system-emitted `experiment_exposure` does not count. Anonymous visitors are excluded from user metrics (they appear in funnels as anonymous actors until stitched). |
| **Actor** | `user_id` when known (including retroactively, once the visitor signs up), otherwise `anonymous_id`. Funnels and sessions use actors so pre-signup steps are visible. |
| **Revenue** | sum of `core.orders.revenue_usd`: one row per `order_id` (double-fired purchases collapse), converted to USD with fixed FX rates (EUR 1.08, GBP 1.27, INR 0.012). Legacy v1 events (`amount`, implicitly USD) are upcast. |
| **Dates** | UTC calendar dates of the event timestamp (not arrival time). Ranges are inclusive. |
| **User filters** | channel, campaign, segment, region and device are **first-touch** attributes stored on `core.users` (from the signup event, or inferred from first activity when it is missing). Filtering never mixes users into a group they joined later. |
| **Comparison period** | the immediately preceding range of equal length. |

## Activity (`app/analytics/activity.py`)

| Metric | Definition |
|---|---|
| DAU | distinct active users on the date |
| WAU / MAU | distinct active users in the rolling 7 / 28 days ending on the date (28 rather than 30 so every window contains each weekday equally often) |
| Stickiness | DAU / MAU |
| New users | users whose `signup_date` is in the period |
| Returning users (daily) | active users on the date whose signup date is earlier |
| Growth accounting (ISO weeks) | **new** = signed up that week; **retained** = active this and the previous week; **resurrected** = active this week, not the previous week, signed up earlier; **churned** = active the previous week, not this week |
| Session | events of one actor without a gap > 30 min (client `session_id` when present, otherwise derived); duration = last − first event |

## Conversion funnels (`app/analytics/funnels.py`)

- **Entry**: an actor's *first* step-1 event inside the date range (one entry per actor).
- **Step k reached**: the earliest step-k event strictly after the step-(k−1) event used, and within `window_days` of entry.
  Steps can carry a property filter (e.g. `page_viewed` with `page_type = pricing`).
- Conversion from start = reached(k) / entered; step conversion = reached(k) / reached(k−1); drop-off = reached(k−1) − reached(k).
- Time to convert: median and p90 of (time of step k − time of step k−1) for actors who reached step k.
- If the conversion window of late entrants extends past the end of the data, the response sets `window_truncated` and the UI warns that recent conversion is understated.

## Cohort retention (`app/analytics/cohorts.py`)

- **Cohort**: users grouped by signup date (acquisition) or by the date of their first occurrence of an anchor event; bucketed by day, week (7 days) or month (30 days).
- **Period k** is measured from *each user's own* anchor date: days [k·L, (k+1)·L) where L is 1, 7 or 30.
- **Classic retention(k)**: share of the cohort with a return event in period k. **Unbounded retention(k)**: share with a return event in period k *or later*.
- **Return event**: any user activity by default, or a chosen event (e.g. `purchase_completed`).
- A period is reported only when it has fully elapsed for *every* member of the cohort; otherwise it is `null` (not 0).
- The retention curve is the cohort-size-weighted mean over cohorts that completed each period.

## Revenue (`app/analytics/revenue.py`)

| Metric | Definition |
|---|---|
| Orders | count of distinct `order_id` |
| AOV | revenue / orders |
| ARPU | revenue / active users in the period |
| ARPPU | revenue / buyers (users with ≥ 1 order) in the period |
| Buyer conversion | buyers / active users |
| Revenue by channel / segment / device / region | revenue of orders grouped by the buyer's first-touch attribute |
| **Realised LTV(N)** | mean cumulative revenue per user in their first N days after signup (default 90), **only for users observed for the full N days**; no extrapolation |
| Heuristic LTV (cross-check only) | monthly revenue per buyer × gross margin (30%) ÷ monthly buyer churn. Assumes constant spend and churn; shown beside the realised value, never instead of it |
| MRR | sum of monthly-normalised prices (annual ÷ 12) of memberships active at month end |
| Membership churn rate | memberships cancelled during the month that were active at its start ÷ memberships active at its start |
| Campaign value | for users who signed up between start and (data end − 90 days): revenue, orders, conversion and active days in their **first 90 days**. A fixed window makes old and new campaigns comparable |

## Feature adoption (`app/analytics/features.py`)

| Metric | Definition |
|---|---|
| Adoption rate | users of the feature in the period ÷ active users in the period |
| New adopters | users whose first-ever use of the feature falls in the period |
| Repeat usage rate | share of the period's feature users who used it on ≥ 2 distinct days |
| Uses per user | `feature_used` events ÷ feature users |
| Week-over-week feature retention | of users using the feature in ISO week w, share using it again in week w+1 (complete weeks only) |
| Adoption vs retention | population: users who signed up ≥ 56 days before the data end. Adopter = used the feature in days 0–13 after signup. Outcome = active on any of days 28–55. Reported as the naive gap and the gap within strata of early engagement (active days in days 0–13). **Neither is causal.** |

## Segmentation (`app/analytics/segmentation.py`), as of a reference date

| Segment | Definition |
|---|---|
| RFM | purchasers in the 365 days to the reference date. R = days since last order, F = orders, M = revenue. Score 1–5 = ⌈5 · empirical CDF⌉, so ties share a score (unlike NTILE); recency scored in reverse. Named segments from R and FM = round((F + M)/2): Champions (R ≥ 4, FM ≥ 4), Loyal (R ≥ 3, FM ≥ 4), Potential loyalists (R ≥ 4, FM ≥ 2), New customers (R ≥ 4), Promising / Needs attention (R = 3), At risk, Cannot lose them (R = 1, FM ≥ 4), Hibernating (R = 2), Lost |
| Engagement score | users active in the trailing 90 days; 100 × (0.4·pct(active days) + 0.2·pct(sessions) + 0.2·pct(distinct features) + 0.2·pct(orders)) over the trailing 28 days, pct = percentile rank; 0 if inactive for 28 days |
| Lifecycle stage | new: ≤ 14 days since signup; active: last activity ≤ 14 days ago; at risk: 15–30; dormant: 31–90; churned: > 90 |
| Behavioural segment | trailing 90 days, first matching rule: repeat buyer (≥ 2 orders), one-time buyer, engaged browser (≥ 10 product views), feature explorer (≥ 3 distinct features), casual (≥ 2 active days), one visit |
| K-means cluster | log1p + standardised behavioural features; k ∈ [2, 8] chosen by silhouette on a sample; stability = mean adjusted Rand index across seeds; labelled by the three features furthest from the mean |

## Experiment metrics (`app/experiments/metrics.py`)

Unit = user. Window = `metric_window_days` (default 14) after the user's **first exposure**, capped at the analysis
date. Pre-period for CUPED = the 28 days before first exposure.

| Key | Type | Definition | Desired direction | CUPED covariate |
|---|---|---|---|---|
| `purchase_conversion` | binary | ≥ 1 `purchase_completed` in window | increase | — |
| `add_to_cart_conversion` | binary | ≥ 1 `add_to_cart` in window | increase | — |
| `subscription_conversion` | binary | ≥ 1 `subscription_started` in window | increase | — |
| `subscription_cancellation_rate` | binary | ≥ 1 `subscription_cancelled` in window | **decrease** | — |
| `revenue_per_user` | continuous | USD revenue in window (zeros included) | increase | pre-period revenue |
| `orders_per_user` | continuous | orders in window | increase | pre-period orders |
| `sessions_per_user` | continuous | distinct sessions in window | increase | pre-period sessions |
| `active_days_per_user` | continuous | distinct active days in window | increase | pre-period active days |
| `average_order_value` | ratio | Σ revenue ÷ Σ orders over exposed users (delta-method variance, user is the unit) | increase | — |

## Data-quality metrics

Defined with their thresholds in [DATA_QUALITY.md](DATA_QUALITY.md).
