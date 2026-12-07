# Lumen Analytics — Product Analytics & Experimentation Platform

An end-to-end platform that collects product events, turns them into trustworthy analytical data, answers the
standard product questions (funnels, retention, segments, revenue, feature adoption) and runs A/B tests with the
checks that keep experiment results honest.

Everything runs on **synthetic data with known ground truth** — a fictional online store, "Lumen Market", with
20,000 users, 1.3 million events, injected data faults and experiments whose true effects are known — so every
method can be checked against the truth rather than just demonstrated.

| | |
|---|---|
| **Collect** | TypeScript SDK (batching, retries, offline queue, sessions, experiment exposures) → FastAPI ingestion with a versioned schema registry, idempotency, rate limiting, PII stripping and invalid-event tracking |
| **Model** | PostgreSQL `raw` (immutable) → `core` (deduplicated, identity-stitched, normalised) → `analytics` (aggregates), incremental by watermark, late-data aware, fully replayable |
| **Analyse** | executive KPIs, DAU/WAU/MAU, growth accounting, ordered funnels, cohort retention, RFM / engagement / lifecycle / k-means segments, revenue, LTV, MRR, campaign value, feature adoption (with an explicit association-vs-causation analysis) |
| **Experiment** | deterministic SHA-256 assignment, SRM and exposure-integrity checks, z / Fisher / Welch / CUPED / delta-method tests, Holm correction, non-inferiority guardrails, power & MDE, novelty and peeking warnings, decision recommendations |
| **Validate** | Monte Carlo validation of the production statistics code (error rates, power, coverage, SRM, peeking, multiplicity, CUPED) |
| **Operate** | 13 data-quality checks, user erasure, retention policy, benchmarks, churn-prediction model (ML extension) |
| **Present** | React + TypeScript dashboard with 14 pages (including a guided Start here walkthrough), global filters, comparison periods, table view and CSV export on every chart |

## Architecture

```mermaid
flowchart LR
  SDK[TypeScript SDK] -->|batches| API[FastAPI<br/>ingestion]
  GEN[Synthetic generator] -->|COPY| RAW
  API --> RAW[(raw)]
  RAW -->|incremental transform| CORE[(core)] --> AGG[(analytics)]
  CORE --> EXP[(exp)]
  AGG & CORE & EXP --> SVC[Analytics · Experiments · Quality · Privacy · ML APIs]
  SVC --> UI[React dashboard]
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · schema: [docs/DATA_MODEL.md](docs/DATA_MODEL.md) ·
events: [docs/EVENT_TAXONOMY.md](docs/EVENT_TAXONOMY.md).

## Quick start

### Option A — Docker (recommended)

Requires Docker Desktop / Docker Engine with Compose v2.

```bash
docker compose up -d --build             # PostgreSQL, API on :8000, dashboard on :8080
docker compose run --rm seed             # ~5 min: generate 20k users, load, transform, analyse, DQ, ML, validation
# open http://localhost:8080   (API docs: http://localhost:8000/docs)
docker compose run --rm backend pytest -q   # test suite against the compose database (pa_test)
```

Smaller/faster seed: `SEED_USERS=5000 VALIDATION_SIMS=5000 docker compose run --rm seed`.
The compose database is published on host port 5434 (`PG_HOST_PORT` to change it).

### Option B — local development

Requirements: Python 3.10+, Node 20+, PostgreSQL 14+ (developed on 16).

```bash
# database (any PostgreSQL; example uses a local server on port 5433 with trust auth)
createdb -h localhost -p 5433 -U analytics pa
createdb -h localhost -p 5433 -U analytics pa_test

# backend
cd backend
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
export PA_DATABASE_URL=postgresql+psycopg2://analytics@localhost:5433/pa   # Windows: set PA_DATABASE_URL=...
python -m scripts.seed --users 20000                 # load + transform + analyse + DQ + ML (~3–5 min)
python -m scripts.validate_stats                     # Monte Carlo validation (~40 s) → docs/STATISTICAL_VALIDATION.md
uvicorn app.main:app --port 8000

# dashboard (second terminal)
cd frontend
npm ci
npm run dev                                          # http://localhost:5173, proxies /api → :8000
```

Configuration is through `PA_*` environment variables (`backend/app/config.py`): database URL, batch and event size
limits, timestamp skew and lateness thresholds, rate limits, optional write key, privacy salt, retention periods,
CORS origins.

## Demo in one command

```bash
make demo          # or: npm run demo. Resets the DB, seeds 20k users, runs the end-to-end scenario against the live API (~7 min)
make demo-fast     # scenario only, on the data already loaded (~30 s)
make record        # Playwright walkthrough of the 4 demo screens → demo-output/lumen-demo.webm (needs `make api` + `make web`)
```

Open the dashboard at `http://localhost:5173/guide?demo=1` for the four-screen demo tour (the question, the
decision, the live pipeline, the architecture). The narration and shot list are in [DEMO_SCRIPT.md](DEMO_SCRIPT.md).

## Using it

New to it? Read [docs/WORKFLOW.md](docs/WORKFLOW.md), or open the dashboard's **Start here** page. Both walk through
one question, "should we ship the new checkout?", from data checks to decision.


- **Dashboard** — executive overview · user activity · funnels (custom steps, property filters, breakdowns,
  previous-period comparison) · cohorts · segments · revenue · feature adoption · experiments (design form, power
  calculator, results with forest plot, guardrails, SRM, cumulative and weekly effects, audit trail) · simulation lab
  · ingestion health · data quality & privacy (run checks, run pipeline, erase a user, apply retention) · churn model
  · SDK demo store (generates real events through the SDK).
- **API** — OpenAPI docs at `/docs`. Main groups: `/v1/events`, `/v1/analytics/*`, `/v1/experiments/*`,
  `/v1/simulation/*`, `/v1/pipeline/*`, `/v1/quality/*`, `/v1/privacy/*`, `/v1/ml/*`.
- **SDK**

```ts
import { AnalyticsClient } from "@lumen/analytics-sdk";
const analytics = new AnalyticsClient({ endpoint: "https://api.example.com", writeKey: "…" });
analytics.page("/pricing", "pricing");
analytics.identify("u_123", "user_signed_up", { signup_method: "email", acquisition_channel: "paid_search" });
const variant = await analytics.getVariant("checkout_redesign_v2");   // logs one exposure per session
analytics.track("purchase_completed", { order_id: "o_1", revenue: 59.9, currency: "EUR", n_items: 2 }, { schemaVersion: 2 });
```

## Verification

| What | Result |
|---|---|
| Backend tests (`pytest`) — unit, statistical (fixed seeds, checked against SciPy/statsmodels), PostgreSQL integration | **88 passed** in 39 s |
| SDK tests (`npm test` in `sdk/`) — identity, sessions, idempotent retries, Retry-After, offline queue, batching, exposures | **7 passed** |
| Dashboard type-check and production build (`npm run build`) | passes (strict TypeScript) |
| Statistical validation, 20,000 simulations per scenario ([report](docs/STATISTICAL_VALIDATION.md)) | false-positive rate 4.7–5.2% at α = 5%; CI coverage 94.8–95.3%; simulated power within 1 pp of analytic; sample-size formula gives 80.0–80.2% simulated power; Holm FWER 5.1% (uncorrected 40%); CUPED variance reduction = ρ² |
| Data-quality reconciliation ([report](docs/DATA_QUALITY.md)) | injected duplicates, invalid events, late events, missing signups and PII all accounted for; volume check flags exactly the 3 injected outage days |
| Benchmarks ([report](docs/BENCHMARKS.md)) | generated by `python -m benchmarks.run_benchmarks` |

### Experiments vs ground truth (seed 42)

| Experiment | True effect | Engine | Verdict |
|---|---|---|---|
| Onboarding tour | +8% activity, but 30% of mobile treatment exposures not logged | SRM p = 5·10⁻⁸ → **invalid** | logging bug caught, biased result withheld |
| Pricing page A/A | none | +1.0%, p = 0.84 → no detectable effect | correct |
| Checkout redesign | ×1.10 on P(purchase \| checkout) | +4.4% (CI −1.2% to +10.2%), p = 0.12 → no detectable effect | **missed** (Type II); reported with the detectable effect size, not as "no effect" |
| Recommendations carousel (3 arms) | arm B +12% add-to-cart | B +5.8% (Holm p = 0.17), under-powered warning | correctly flagged as under-powered |

The seed was not tuned to make results look good; see
[EXPERIMENTATION_METHODOLOGY.md](docs/EXPERIMENTATION_METHODOLOGY.md#results-on-the-seeded-dataset-seed-42-20000-users).

## Repository layout

```
backend/   FastAPI app (app/), SQL migrations (sql/), synthetic data (datagen/), scripts/, benchmarks/, tests/
sdk/       TypeScript tracking SDK + tests
frontend/  React dashboard
docs/      architecture, data model, taxonomy, metrics, methodology, validation, quality, benchmarks, decisions
docker/    database init script
```

## Documentation

| Document | Contents |
|---|---|
| [WORKFLOW](docs/WORKFLOW.md) | **start here**: how to use the platform, with one use case end to end |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | components, request paths, code map, deployment, scaling |
| [DATA_MODEL](docs/DATA_MODEL.md) | schemas, tables, keys, indexes, late data and replay |
| [EVENT_TAXONOMY](docs/EVENT_TAXONOMY.md) | every event, version and property; error codes (generated) |
| [METRIC_DEFINITIONS](docs/METRIC_DEFINITIONS.md) | one definition per metric |
| [ANALYTICS_METHODOLOGY](docs/ANALYTICS_METHODOLOGY.md) | funnels, cohorts, segmentation, LTV, feature causality, churn model |
| [EXPERIMENTATION_METHODOLOGY](docs/EXPERIMENTATION_METHODOLOGY.md) | assignment, checks, tests, power, decisions, results |
| [STATISTICAL_VALIDATION](docs/STATISTICAL_VALIDATION.md) | Monte Carlo results (generated) |
| [DATA_QUALITY](docs/DATA_QUALITY.md) | faults, checks, thresholds, privacy, erasure, retention |
| [BENCHMARKS](docs/BENCHMARKS.md) | measured performance (generated) |
| [ENGINEERING_DECISIONS](docs/ENGINEERING_DECISIONS.md) | design decisions and their costs |
| [INTERVIEW_WALKTHROUGH](docs/INTERVIEW_WALKTHROUGH.md) | presentation narrative and Q&A |

## Known limitations

- **Synthetic data.** Methods are exercised on realistic shapes (heavy tails, seasonality, confounding, faults), not
  real users; the behaviour model is parametric.
- **Experimentation.** Fixed-horizon only (no sequential testing); single-covariate CUPED; no cluster randomisation
  or interference handling; no heterogeneous-effect analysis; user is the only randomisation unit.
- **Analytics.** First-touch attribution only; no refunds or returns; UTC dates for all users; no bot filtering;
  heuristic LTV is a rough cross-check only.
- **Scale.** Single PostgreSQL, no partitioning; the rate limiter and result cache are per process (with several
  workers the effective limit multiplies); no queue between ingestion and storage.
- **Security & privacy.** The write key protects ingestion only — the analytics API has no authentication or
  authorisation; no encryption at rest beyond the database's; no consent management or data export endpoint.
- **Dashboard.** Light theme only; tested in current Chromium-based browsers; no end-to-end browser tests.
- **Docker.** The compose stack is defined and its images build from pinned bases, but the full project was
  developed and verified against a local PostgreSQL 16; see the verification table for what was run.
