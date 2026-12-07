# Data model

PostgreSQL 16, five schemas. Every table is created by versioned SQL migrations in `backend/sql/NNN_*.sql`; the runner
(`app/db.py::migrate`) applies them in order under an advisory lock and records each one in `ops.schema_migrations`.

```mermaid
flowchart LR
  subgraph raw["raw — immutable, as received"]
    RB[ingest_batches] --- RE[events]
    RI[invalid_events]
  end
  subgraph core["core — clean, deduplicated, identity-resolved"]
    CE[events] --> CS[sessions]
    CE --> CO[orders]
    CE --> CSub[subscriptions]
    CE --> CU[users]
    IM[identity_map]
    RJ[rejected_events]
  end
  subgraph analytics["analytics — aggregates"]
    UD[user_daily]
    DM[daily_metrics]
  end
  subgraph exp["exp — experimentation"]
    EX[experiments] --> V[variants]
    EX --> A[assignments]
    EX --> X[exposures]
    EX --> H[status_history]
    EX --> AR[analysis_runs]
  end
  subgraph ops["ops — operations, quality, privacy"]
    PS[pipeline_state] --- PR[pipeline_runs]
    DQ[dq_results]
    DU[deleted_users] --- DR[deletion_requests]
    RR[retention_runs]
  end
  RE -- "seq > watermark" --> CE
  CE --> UD --> DM
  CE -- experiment_exposure --> X
```

## Layer contracts

| Layer | Written by | Mutability | Guarantee |
|---|---|---|---|
| `raw` | ingestion API / bulk loader | append-only (deleted only by retention or erasure) | exactly one row per `event_id`; payload stored as validated (PII stripped) |
| `core` | transformation | rebuilt incrementally; fully rebuildable by replay | one row per real-world action, identity-stitched, normalised, USD revenue |
| `analytics` | transformation | recomputed for affected (user, date) pairs | aggregates always consistent with `core` after each run |
| `exp` | experiment service + transformation (exposures) | config append/update with audit trail | assignments are sticky once persisted |
| `ops` | pipeline, DQ, privacy | append-only logs + state | watermark advances only inside the transformation transaction |

## raw

**`raw.events`** — the system of record.

| Column | Type | Notes |
|---|---|---|
| `seq` | bigserial PK | ingestion order; the transformation watermark |
| `event_id` | uuid UNIQUE | client-generated idempotency key |
| `event_name`, `schema_version` | text, int | as validated |
| `event_time` | timestamptz | client timestamp (UTC) |
| `received_at` | timestamptz | server time |
| `user_id`, `anonymous_id`, `session_id` | text | identity as sent |
| `properties`, `context` | jsonb | validated, PII-stripped |
| `batch_id`, `source` | uuid, text | `api`, `sdk`, `bulk_loader` |
| `is_late` | bool | received > 6 h after `event_time` |
| `warnings` | text[] | e.g. `pii_stripped:email` |

Indexes: `received_at`, `user_id` (erasure).
**`raw.invalid_events`** keeps rejected payloads (scrubbed, truncated) with `error_codes` for 30 days.
**`raw.ingest_batches`** records every request: received / accepted / duplicates / invalid / late counts and latency.

## core

**`core.events`** — one row per real action.

| Column | Notes |
|---|---|
| `event_id` PK, `seq` | lineage back to `raw.events` |
| `actor_id` | `user_id` if known (including retroactively stitched), else `anonymous_id` — the unit for funnels and sessions |
| `user_id`, `anonymous_id`, `session_id` | `session_id` is always set (derived with a 30-minute inactivity rule when absent) |
| `event_time`, `event_date`, `received_at`, `ingest_lag_s` | |
| `device_type`, `region`, `app_version` | canonicalised; `unknown` when missing |
| `revenue_usd`, `order_id`, `product_id`, `category`, `feature_name`, `plan` | promoted from `properties` for fast filtering |
| `dedup_key` UNIQUE | content key: `order:<order_id>` for purchases, `sub:<id>:<event>` for subscriptions, otherwise md5(actor, event, second-truncated time, properties) — collapses client double-fires that carry different `event_id`s |

Indexes: `(actor_id, event_time)` (funnels, retention), `(event_name, event_time)` (step lookups), `event_date`,
`session_id`, partial `anonymous_id WHERE user_id IS NULL` (identity stitching).

| Table | Grain | Key facts |
|---|---|---|
| `core.identity_map` | anonymous_id | first link wins; an anonymous id never moves between users |
| `core.users` | user | `signup_source` = `event` or `inferred` (signup event missing; attributes taken from first activity and marked `unknown`); first-touch channel / campaign / segment / region / device; first / last seen |
| `core.sessions` | session | start, end, duration, events, page views, device, `has_purchase` |
| `core.orders` | order_id | USD revenue, items; one row per order even if the purchase event was double-fired |
| `core.subscriptions` | subscription_id | plan, USD price, billing period, start / cancel (either may arrive first) |
| `core.rejected_events` | event_id | business-rule rejections: `unknown_currency`, `non_positive_revenue`, `implausible_revenue` |

## analytics

| Table | Grain | Columns |
|---|---|---|
| `analytics.user_daily` | (user, date) | events, sessions, page / product views, searches, add-to-cart, checkouts, orders, revenue, feature uses — excludes system-emitted `experiment_exposure` |
| `analytics.daily_metrics` | date | active users, new users, sessions, events, orders, buyers, revenue |

Most dashboard metrics read `user_daily` (≈ 1/7 the rows of `core.events`); funnels, cohorts on arbitrary events
and experiment metric windows read `core.events` directly.

## exp

| Table | Notes |
|---|---|
| `exp.experiments` | hypothesis, status (`draft → running → stopped → completed`), primary / secondary / guardrail metrics, α, power, relative MDE, baseline, guardrail margin, traffic fraction, min runtime, metric window, planned and actual dates |
| `exp.variants` | key, weight, `is_control` (exactly one) |
| `exp.assignments` | (experiment, unit) → variant, bucket, timestamp; persisted on first request so later config edits cannot move a unit |
| `exp.exposures` | (experiment, unit) → variant of first exposure, first exposure time, exposure count, `n_variant_conflicts` |
| `exp.status_history` | every status transition with timestamp and note |
| `exp.analysis_runs` | every persisted analysis with the full result JSON — the peeking counter reads this |

## ops

| Table | Notes |
|---|---|
| `ops.schema_migrations` | applied migration files |
| `ops.pipeline_state` | watermark (`seq`) per pipeline |
| `ops.pipeline_runs` | from / to seq, counts (inserted, duplicates, rejected, late, stitched), per-step timings, status |
| `ops.dq_results` | each check run: status, observed value, threshold, details JSON |
| `ops.deleted_users` | salted SHA-256 of erased user ids (blocks re-ingestion) |
| `ops.deletion_requests` | erasure audit: request time, completion, rows deleted per table |
| `ops.retention_runs` | policy applied and rows deleted |

## Late and replayed data

- The watermark is `raw.events.seq` (arrival order), **not** event time, so an event that arrives days late is still
  picked up by the next incremental run.
- The run recomputes only what the new events touch: the `(user, date)` pairs in `user_daily`, the dates in
  `daily_metrics` (plus signup dates of affected users), the sessions of affected actors, and affected orders,
  subscriptions and exposures.
- `POST /v1/pipeline/replay` truncates `core`, `analytics` and `exp.exposures`, drops secondary indexes, re-runs the
  pipeline from watermark 0 and rebuilds the indexes. Because `raw` is immutable, replay is deterministic: the
  integration tests assert that replay reproduces the incremental result exactly.
