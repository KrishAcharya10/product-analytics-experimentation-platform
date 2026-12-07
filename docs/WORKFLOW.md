# Using Lumen efficiently: one question, start to finish

This guide shows the order of work that gets from a hunch to a decision you can defend. It follows one real
question through the platform: **should Lumen Market ship the new single-page checkout?** All numbers come from the
seeded dataset (seed 42, 20,000 users). The same walkthrough is the dashboard's **Start here** page
(`/guide`), and each step there links to the page that does it.

```mermaid
flowchart LR
  A[1 Trust the data] --> B[2 Find the drop-off] --> C[3 Size the test]
  C --> D[4 Rehearse it] --> E[5 Read validity, then results] --> F[6 Decide]
  F -. next hypothesis .-> C
```

## Before you start (one time)

```bash
# database on :5433 running, then:
cd backend && .venv\Scripts\python -m uvicorn app.main:app --port 8000   # API
cd frontend && npm run dev                                                # dashboard, http://localhost:5173
```

If the database is empty, run `python -m scripts.seed --users 20000` first (about 5 minutes). After new events
arrive (for example from the SDK demo store), click **Run pipeline** on the Data quality page. Results are cached
until the pipeline runs again, so repeat visits are instant.

## 1. Check the data can be trusted

**Pages:** Ingestion health, then Data quality & privacy.

- Look for: the accepted share, duplicate and late-event rates, and any check marked Warning or Fail.
- **In the checkout case:** 11 of the 13 checks pass. One warning is expected: personal data was stripped at
  ingestion, as designed. The other matters: desktop add-to-cart dropped to zero on 20–22 September, a tracking
  outage. Funnel numbers for those days are understated, so keep them out of any baseline.

*Why first:* every later number inherits the data's problems. This takes two minutes, and skipping it is the most
common way to make a confident wrong decision.

## 2. Find where users drop out

**Page:** Conversion funnels. The overview tells you *what* moved; the funnel tells you *where*.

1. Steps: product viewed → add to cart → checkout started → purchase completed. Use a 7-day window.
2. Look at the drop-off rate per step, then break the funnel down by **device** and **channel**.
3. Turn on the previous-period comparison to see whether a step is getting worse.

**In the checkout case (last 60 days):**

| Step | Users | From previous step |
|---|---:|---:|
| Product viewed | 13,618 | — |
| Added to cart | 4,072 | 29.9% |
| Started checkout | 2,542 | 62.4% |
| Purchased | 1,524 | 60.0% |

Two in five people who start checkout do not finish. That is the hypothesis: *a single-page checkout raises the
share of exposed users who complete a purchase.*

## 3. Size the test before you run it

**Page:** Experiments, using the power calculator.

- Inputs: the baseline (the checkout-to-purchase rate from step 2), the smallest lift worth shipping, α = 0.05,
  power = 0.8.
- **In the checkout case:** with a 60.8% baseline, detecting an **8%** relative lift needs about **1,540 users per
  arm**. Detecting **5%** needs about **3,990 per arm**.
- Then create the experiment with the design form: hypothesis, primary metric `purchase_conversion`, guardrails
  `average_order_value` and `subscription_cancellation_rate`, and a planned end date. The planned end date is the
  only time you will make a decision.

## 4. Rehearse the outcome

**Page:** Simulation lab.

- Simulate the planned test with an effect you believe is realistic. This shows how often a test of this size
  would detect it.
- The validation report shows what peeking costs: checking a test **20 times** instead of once raises the
  false-positive rate from **5% to about 25%**. Agree now not to stop early.

## 5. Read the result: validity first, then effects

**Page:** Experiments → Checkout redesign v2. Read it top to bottom; the page is ordered for this.

| Order | What | Checkout case |
|---|---|---|
| 1 | Sample ratio check (alert at p < 0.001) | 1,581 vs 1,576, p = 0.93: split as configured |
| 2 | Exposure integrity (logged variant vs the assignment hash) | 0 mismatches, 0 conflicting variants |
| 3 | Primary metric with its 95% interval | purchase conversion **+4.4%**, interval −1.1% to +10.2%, p = 0.12 |
| 4 | Guardrails (non-inferiority, 2% margin) | AOV and cancellations: inconclusive, no harm shown |
| 5 | Recommendation and reasons | `no_detectable_effect` |

If check 1 or 2 fails, stop reading: the result is biased. The onboarding-tour experiment shows this. It fails
the sample ratio check (p = 5 × 10⁻⁸) because of a logging bug, so the engine withholds its results.

## 6. Decide, and say what the test could not see

"Not significant" does not mean "no effect". The engine reports that, **with this sample, effects smaller than about
7.9% could not reliably be detected**. The interval runs from −1.1% to +10.2%, so the redesign could plausibly be
worth several percent.

**Decision:** rerun the experiment with about 4,000 users per arm, sized to detect a 5% lift. Don't ship it on this
evidence, and don't drop it either. Save the analysis run, so the audit trail records what was known when the
decision was made.

*Ground truth, which the seeded data lets us check:* the redesign really did help. It multiplied purchase
probability per checkout by 1.10. The first test missed it. This is a Type II error, and it is exactly why the
detectable effect is reported.

## Habits that keep it fast

| When | Do this | Time |
|---|---|---|
| Every morning | Ingestion health, then the Executive overview with the default 90-day range | 2 min |
| Every week | Cohort retention (newest complete cohort); Customer segments (lifecycle movement) | 10 min |
| Before any experiment | Power calculator → design form → simulation | 15 min |
| When an experiment ends | Validity checks → results → save analysis run | 10 min |
| On a privacy request | Data quality & privacy → erase user (removes the user from every layer at once) | 1 min |

**Shortcuts:**
- Every chart has **Table** and **CSV** buttons. Export from there instead of re-querying.
- Filters at the top of a page apply to every chart on it.
- Every number on the dashboard is also available from the API (`http://localhost:8000/docs`), so the same analysis
  can be scripted.
