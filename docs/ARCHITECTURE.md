# Architecture

## System overview

```mermaid
flowchart LR
  subgraph clients["Clients"]
    SDK["TypeScript SDK<br/>batching · retry · sessions · exposures"]
    GEN["Synthetic generator<br/>+ bulk loader"]
  end
  subgraph api["FastAPI service (backend/app)"]
    ING["Ingestion<br/>/v1/events, /v1/events/batch"]
    VAL["Schema registry + validation<br/>PII stripping"]
    RL["Token-bucket rate limiter"]
    AN["Analytics API<br/>/v1/analytics/*"]
    EXP["Experiment service + analysis<br/>/v1/experiments/*"]
    SIM["Simulation<br/>/v1/simulation/*"]
    OPS["Pipeline · quality · privacy · ML<br/>/v1/pipeline, /v1/quality, /v1/privacy, /v1/ml"]
    CACHE[("Result cache<br/>keyed on watermark")]
  end
  subgraph pg["PostgreSQL 16"]
    RAW[("raw")]
    CORE[("core")]
    AGG[("analytics")]
    EXPS[("exp")]
    OPSDB[("ops")]
  end
  DASH["React dashboard<br/>(Vite, Recharts)"]

  SDK -- HTTPS JSON --> RL --> ING --> VAL --> RAW
  GEN -- COPY --> RAW
  RAW -- "transform (incremental, watermark)" --> CORE --> AGG
  CORE -- exposures --> EXPS
  AN --> AGG & CORE
  AN <--> CACHE
  EXP --> EXPS & CORE
  OPS --> RAW & CORE & OPSDB
  DASH -- "/api proxy" --> AN & EXP & SIM & OPS
  SDK -- "GET assignment" --> EXP
```

One deployable API service, one database. Components are Python modules with narrow interfaces, not separate
services: the data volume (millions of events) fits one PostgreSQL instance comfortably, and a single process keeps
transactions simple (ingest, transform and erase are each one transaction).

## Request paths

**Event ingestion** (`POST /v1/events/batch`)

```mermaid
sequenceDiagram
  participant C as SDK / client
  participant A as API
  participant DB as PostgreSQL
  C->>A: {"events": [...]} (≤ 1000, ≤ 32 KB each), X-Write-Key
  A->>A: write key → rate limit (token bucket, cost = #events) → 429 + Retry-After
  A->>A: per event: envelope (Pydantic) → registry schema → timestamp rules → PII strip
  A->>DB: deleted-user hash lookup
  A->>DB: INSERT raw.events … ON CONFLICT (event_id) DO NOTHING RETURNING
  A->>DB: INSERT raw.invalid_events (scrubbed); INSERT raw.ingest_batches (counts, latency)
  A-->>C: 202 {accepted, duplicates, invalid, late, errors[]}
```

Each event is validated independently: one bad event never fails the batch. Retries are safe because the
client-generated `event_id` is the idempotency key. The bulk loader uses the same validation but writes with `COPY`
into a staging table and one conflict-ignoring `INSERT … SELECT` (throughput compared in BENCHMARKS.md).

**Transformation** (`POST /v1/pipeline/run`, also run by the seed script)

One transaction under an advisory lock:

1. Take raw events with `seq > watermark` (arrival order, so late events are never skipped).
2. Link `anonymous_id → user_id` from `user_signed_up`; retroactively stitch anonymous events already in `core`.
3. Normalise (device / region canonicalisation, v1 → v2 purchase upcast, USD conversion) and apply business rules →
   `core.rejected_events`.
4. Insert into `core.events` with content deduplication (`dedup_key`).
5. Upsert users (signup facts override inferred rows), sessions, orders, subscriptions and experiment exposures for
   the affected keys only.
6. Recompute `analytics.user_daily` for affected (user, date) pairs and `daily_metrics` for affected dates.
7. Advance the watermark and log the run with per-step timings in `ops.pipeline_runs`.

`replay` rebuilds everything from `raw` (truncate, drop secondary indexes, run from watermark 0, rebuild indexes).

**Analytics queries** — SQL does the set-based work (joins, filters, distinct counts) and returns compact frames;
pandas/NumPy handle reshaping, rolling windows and statistics. Results are cached per (endpoint, parameters,
watermark), so the cache is invalidated exactly when new data lands.

**Experiment analysis** (`GET /v1/experiments/{id}/results`) — one SQL query builds a per-user frame (variant, metric
values in the window, pre-period covariates); validity checks, tests, Holm adjustment, power, novelty trend and the
recommendation are computed in Python; the full result is optionally stored in `exp.analysis_runs`.

## Code map

| Path | Responsibility |
|---|---|
| `backend/app/main.py` | app factory: migrations on start-up, CORS, `Server-Timing` header, routers, `/health` |
| `backend/app/config.py` | all settings, `PA_*` environment variables |
| `backend/app/db.py` | engine, transactional `connect()`, migration runner |
| `backend/sql/` | versioned schema migrations |
| `backend/app/ingestion/` | schema registry (JSON), validation, ingestion service, rate limiter |
| `backend/app/pipeline/` | transformation, replay, reference data (FX, canonical values) |
| `backend/app/analytics/` | overview, activity, funnels, cohorts, revenue, features, segmentation |
| `backend/app/experiments/` | assignment, statistics, power, metric registry, service, analysis |
| `backend/app/simulation/` | Monte Carlo validation and the interactive simulator |
| `backend/app/quality/`, `backend/app/privacy/` | monitoring checks; erasure and retention |
| `backend/app/ml/` | churn model training, evaluation and report |
| `backend/app/api/` | HTTP routers, dependencies, result cache |
| `backend/datagen/` | synthetic business generator and bulk loader |
| `backend/scripts/` | seed, statistical validation, event taxonomy generator |
| `backend/benchmarks/` | benchmark harness |
| `backend/tests/` | unit, statistical and PostgreSQL integration tests |
| `sdk/` | TypeScript tracking SDK |
| `frontend/` | React dashboard |

## Dashboard

React 18 + TypeScript + Vite + Tailwind + Recharts. Thirteen pages: executive overview, user activity, funnels,
cohorts, segments, revenue, feature adoption, experiments (list, design form, power calculator), experiment detail,
simulation lab, ingestion health, data quality & privacy, churn model, and a demo store driven by the real SDK.

- Global filters (date range presets, channel, segment, device, region) live in one context and are encoded in every
  request; every chart card offers a table view and CSV export of exactly the plotted rows.
- Charts follow one visual system: a fixed categorical palette assigned by entity (a filter never repaints the
  survivors), one y-axis per chart, status shown as icon + label, hover tooltips on every mark.
- The dashboard only renders server results; no metric is computed in the browser.

## Deployment

`docker-compose.yml` runs PostgreSQL 16 (tuned memory settings), the API (uvicorn, 2 workers), a one-off `seed` job
(generate → load → transform → analyse → DQ → ML → statistical validation) and the dashboard (nginx serving the
static build and proxying `/api` to the backend, so the browser needs no CORS).

## Scaling considerations (not implemented)

| Pressure | Next step |
|---|---|
| Ingestion > ~10k events/s | put a queue (Kafka / Kinesis) between the API and the raw store; API only validates and enqueues |
| `raw.events` / `core.events` in the hundreds of millions | monthly range partitioning; retention becomes `DROP PARTITION` |
| Dashboard latency on long ranges | materialised daily rollups per dimension; or a columnar store (ClickHouse, BigQuery) for the analytics layer |
| Many concurrent experiments | precomputed per-user metric tables updated by the pipeline rather than per-request queries |
| Multiple API replicas | move the rate limiter and result cache to Redis (they are per-process today) |
