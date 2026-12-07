-- =====================================================================
-- 001_init.sql — base schema for the Product Analytics & Experimentation
-- platform. Five schemas keep the layers physically separate:
--   raw        immutable(ish) landing zone for ingested events
--   core       cleaned, deduplicated, identity-resolved entities
--   analytics  reusable aggregates derived from core
--   exp        experiment configuration, assignments and exposures
--   ops        pipeline state, data-quality results, privacy workflow
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS analytics;
CREATE SCHEMA IF NOT EXISTS exp;
CREATE SCHEMA IF NOT EXISTS ops;

-- ---------------------------------------------------------------- RAW
CREATE TABLE raw.ingest_batches (
    batch_id        UUID PRIMARY KEY,
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    source          TEXT NOT NULL,              -- api | sdk | bulk_loader
    client_id       TEXT,
    n_received      INT NOT NULL,
    n_accepted      INT NOT NULL,
    n_duplicate     INT NOT NULL,
    n_invalid       INT NOT NULL,
    n_late          INT NOT NULL,
    n_pii_stripped  INT NOT NULL DEFAULT 0,
    latency_ms      DOUBLE PRECISION
);
CREATE INDEX ix_ingest_batches_received ON raw.ingest_batches (received_at);

-- seq gives a total ingestion order that the transformation layer uses as
-- its watermark; event_id is the client-supplied idempotency key.
CREATE TABLE raw.events (
    seq                 BIGSERIAL PRIMARY KEY,
    event_id            UUID NOT NULL UNIQUE,
    event_name          TEXT NOT NULL,
    schema_version      INT  NOT NULL,
    event_time          TIMESTAMPTZ NOT NULL,   -- when it happened (client clock)
    received_at         TIMESTAMPTZ NOT NULL,   -- when the platform received it
    user_id             TEXT,
    anonymous_id        TEXT,
    session_id          TEXT,
    properties          JSONB NOT NULL DEFAULT '{}'::jsonb,
    context             JSONB NOT NULL DEFAULT '{}'::jsonb,
    batch_id            UUID,
    source              TEXT NOT NULL,
    is_late             BOOLEAN NOT NULL DEFAULT FALSE,
    warnings            TEXT[]
);
CREATE INDEX ix_raw_events_received ON raw.events (received_at);
CREATE INDEX ix_raw_events_user ON raw.events (user_id);

CREATE TABLE raw.invalid_events (
    id              BIGSERIAL PRIMARY KEY,
    received_at     TIMESTAMPTZ NOT NULL,
    batch_id        UUID,
    source          TEXT NOT NULL,
    event_id        TEXT,
    event_name      TEXT,
    error_codes     TEXT[] NOT NULL,
    errors          JSONB NOT NULL,
    payload         JSONB                        -- PII-scrubbed copy for debugging
);
CREATE INDEX ix_invalid_events_received ON raw.invalid_events (received_at);

-- ---------------------------------------------------------------- CORE
CREATE TABLE core.identity_map (
    anonymous_id    TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    linked_at       TIMESTAMPTZ NOT NULL
);
CREATE INDEX ix_identity_user ON core.identity_map (user_id);

CREATE TABLE core.events (
    event_id        UUID PRIMARY KEY,
    seq             BIGINT NOT NULL,
    actor_id        TEXT NOT NULL,              -- user_id, or 'anon:'||anonymous_id before identification
    user_id         TEXT,
    anonymous_id    TEXT,
    session_id      TEXT NOT NULL,
    event_name      TEXT NOT NULL,
    event_time      TIMESTAMPTZ NOT NULL,
    event_date      DATE NOT NULL,              -- UTC date
    received_at     TIMESTAMPTZ NOT NULL,
    ingest_lag_s    INT NOT NULL,
    schema_version  INT NOT NULL,
    device_type     TEXT NOT NULL,
    region          TEXT NOT NULL,
    app_version     TEXT,
    revenue_usd     NUMERIC(12,2),
    order_id        TEXT,
    product_id      TEXT,
    category        TEXT,
    feature_name    TEXT,
    plan            TEXT,
    properties      JSONB NOT NULL,
    dedup_key       TEXT NOT NULL UNIQUE
);
CREATE INDEX ix_core_events_actor_time ON core.events (actor_id, event_time);
CREATE INDEX ix_core_events_name_time ON core.events (event_name, event_time);
CREATE INDEX ix_core_events_date ON core.events (event_date);
CREATE INDEX ix_core_events_session ON core.events (session_id);
CREATE INDEX ix_core_events_anon ON core.events (anonymous_id) WHERE user_id IS NULL;

CREATE TABLE core.rejected_events (
    event_id        UUID PRIMARY KEY,
    seq             BIGINT NOT NULL,
    event_name      TEXT,
    reason          TEXT NOT NULL,
    rejected_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE core.users (
    user_id                 TEXT PRIMARY KEY,
    signup_at               TIMESTAMPTZ NOT NULL,
    signup_date             DATE NOT NULL,
    signup_source           TEXT NOT NULL,      -- 'event' (user_signed_up seen) | 'inferred' (first activity)
    acquisition_channel     TEXT NOT NULL,
    campaign                TEXT NOT NULL,
    customer_segment        TEXT NOT NULL,
    region                  TEXT NOT NULL,
    device_type             TEXT NOT NULL,
    first_seen_at           TIMESTAMPTZ NOT NULL,
    last_seen_at            TIMESTAMPTZ NOT NULL
);
CREATE INDEX ix_users_signup_date ON core.users (signup_date);

CREATE TABLE core.sessions (
    session_id      TEXT PRIMARY KEY,
    actor_id        TEXT NOT NULL,
    user_id         TEXT,
    started_at      TIMESTAMPTZ NOT NULL,
    ended_at        TIMESTAMPTZ NOT NULL,
    duration_s      INT NOT NULL,
    n_events        INT NOT NULL,
    n_page_views    INT NOT NULL,
    device_type     TEXT NOT NULL,
    has_purchase    BOOLEAN NOT NULL
);
CREATE INDEX ix_sessions_user_start ON core.sessions (user_id, started_at);

CREATE TABLE core.orders (
    order_id        TEXT PRIMARY KEY,
    event_id        UUID NOT NULL,
    user_id         TEXT NOT NULL,
    ordered_at      TIMESTAMPTZ NOT NULL,
    order_date      DATE NOT NULL,
    revenue_usd     NUMERIC(12,2) NOT NULL,
    n_items         INT
);
CREATE INDEX ix_orders_user ON core.orders (user_id, ordered_at);
CREATE INDEX ix_orders_date ON core.orders (order_date);

CREATE TABLE core.subscriptions (
    subscription_id TEXT PRIMARY KEY,
    user_id         TEXT NOT NULL,
    plan            TEXT,
    price_usd       NUMERIC(10,2),
    billing_period  TEXT,
    started_at      TIMESTAMPTZ,
    cancelled_at    TIMESTAMPTZ
);
CREATE INDEX ix_subscriptions_user ON core.subscriptions (user_id);

-- ---------------------------------------------------------------- ANALYTICS
CREATE TABLE analytics.user_daily (
    user_id             TEXT NOT NULL,
    activity_date       DATE NOT NULL,
    n_events            INT NOT NULL,
    n_sessions          INT NOT NULL,
    n_page_views        INT NOT NULL,
    n_product_views     INT NOT NULL,
    n_searches          INT NOT NULL,
    n_add_to_cart       INT NOT NULL,
    n_checkouts         INT NOT NULL,
    n_orders            INT NOT NULL,
    revenue_usd         NUMERIC(12,2) NOT NULL,
    n_feature_uses      INT NOT NULL,
    PRIMARY KEY (user_id, activity_date)
);
CREATE INDEX ix_user_daily_date ON analytics.user_daily (activity_date);

CREATE TABLE analytics.daily_metrics (
    metric_date     DATE PRIMARY KEY,
    active_users    INT NOT NULL,
    new_users       INT NOT NULL,
    sessions        INT NOT NULL,
    events          INT NOT NULL,
    orders          INT NOT NULL,
    buyers          INT NOT NULL,
    revenue_usd     NUMERIC(14,2) NOT NULL
);

-- ---------------------------------------------------------------- EXPERIMENTS
CREATE TABLE exp.experiments (
    experiment_id           TEXT PRIMARY KEY,
    name                    TEXT NOT NULL,
    hypothesis              TEXT NOT NULL,
    description             TEXT,
    owner                   TEXT,
    status                  TEXT NOT NULL DEFAULT 'draft',  -- draft|running|stopped|completed
    randomization_unit      TEXT NOT NULL DEFAULT 'user_id',
    traffic_fraction        DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    primary_metric          TEXT NOT NULL,
    secondary_metrics       TEXT[] NOT NULL DEFAULT '{}',
    guardrail_metrics       TEXT[] NOT NULL DEFAULT '{}',
    alpha                   DOUBLE PRECISION NOT NULL DEFAULT 0.05,
    power                   DOUBLE PRECISION NOT NULL DEFAULT 0.8,
    mde_relative            DOUBLE PRECISION NOT NULL DEFAULT 0.05,
    baseline_rate           DOUBLE PRECISION,
    guardrail_margin        DOUBLE PRECISION NOT NULL DEFAULT 0.02,
    planned_start           TIMESTAMPTZ,
    planned_end             TIMESTAMPTZ,
    started_at              TIMESTAMPTZ,
    ended_at                TIMESTAMPTZ,
    min_runtime_days        INT NOT NULL DEFAULT 7,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE exp.variants (
    experiment_id   TEXT NOT NULL REFERENCES exp.experiments ON DELETE CASCADE,
    variant_key     TEXT NOT NULL,
    weight          DOUBLE PRECISION NOT NULL CHECK (weight > 0),
    is_control      BOOLEAN NOT NULL DEFAULT FALSE,
    description     TEXT,
    PRIMARY KEY (experiment_id, variant_key)
);

CREATE TABLE exp.assignments (
    experiment_id   TEXT NOT NULL REFERENCES exp.experiments ON DELETE CASCADE,
    unit_id         TEXT NOT NULL,
    variant_key     TEXT NOT NULL,
    bucket          DOUBLE PRECISION NOT NULL,
    assigned_at     TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (experiment_id, unit_id)
);

CREATE TABLE exp.exposures (
    experiment_id       TEXT NOT NULL,
    unit_id             TEXT NOT NULL,
    variant_key         TEXT NOT NULL,          -- variant reported by the exposure event
    first_exposure_at   TIMESTAMPTZ NOT NULL,
    n_exposures         INT NOT NULL,
    n_variant_conflicts INT NOT NULL DEFAULT 0, -- exposures that reported a different variant
    PRIMARY KEY (experiment_id, unit_id)
);

CREATE TABLE exp.status_history (
    id              BIGSERIAL PRIMARY KEY,
    experiment_id   TEXT NOT NULL REFERENCES exp.experiments ON DELETE CASCADE,
    from_status     TEXT,
    to_status       TEXT NOT NULL,
    changed_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    note            TEXT
);

CREATE TABLE exp.analysis_runs (
    id              BIGSERIAL PRIMARY KEY,
    experiment_id   TEXT NOT NULL REFERENCES exp.experiments ON DELETE CASCADE,
    run_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    experiment_status TEXT NOT NULL,
    recommendation  TEXT NOT NULL,
    results         JSONB NOT NULL
);

-- ---------------------------------------------------------------- OPS
CREATE TABLE ops.pipeline_state (
    name            TEXT PRIMARY KEY,
    watermark_seq   BIGINT NOT NULL DEFAULT 0,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO ops.pipeline_state (name, watermark_seq) VALUES ('core_transform', 0);

CREATE TABLE ops.pipeline_runs (
    id                  BIGSERIAL PRIMARY KEY,
    started_at          TIMESTAMPTZ NOT NULL,
    finished_at         TIMESTAMPTZ,
    mode                TEXT NOT NULL,           -- incremental | replay
    from_seq            BIGINT NOT NULL,
    to_seq              BIGINT NOT NULL,
    n_raw               INT NOT NULL DEFAULT 0,
    n_inserted          INT NOT NULL DEFAULT 0,
    n_content_duplicates INT NOT NULL DEFAULT 0,
    n_rejected          INT NOT NULL DEFAULT 0,
    n_late              INT NOT NULL DEFAULT 0,
    n_identity_stitched INT NOT NULL DEFAULT 0,
    n_affected_users    INT NOT NULL DEFAULT 0,
    n_affected_dates    INT NOT NULL DEFAULT 0,
    duration_ms         DOUBLE PRECISION,
    status              TEXT NOT NULL,
    error               TEXT
);

CREATE TABLE ops.dq_results (
    id              BIGSERIAL PRIMARY KEY,
    run_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    check_name      TEXT NOT NULL,
    status          TEXT NOT NULL,               -- pass | warn | fail
    observed        DOUBLE PRECISION,
    threshold       DOUBLE PRECISION,
    details         JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX ix_dq_results_run ON ops.dq_results (run_at);

-- Deleted users are recorded only as a salted hash, so late-arriving events
-- for a deleted user can be refused without retaining the identifier.
CREATE TABLE ops.deleted_users (
    user_hash       TEXT PRIMARY KEY,
    deleted_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE ops.deletion_requests (
    id              BIGSERIAL PRIMARY KEY,
    user_hash       TEXT NOT NULL,
    requested_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at    TIMESTAMPTZ,
    status          TEXT NOT NULL,
    rows_deleted    JSONB
);

CREATE TABLE ops.retention_runs (
    id              BIGSERIAL PRIMARY KEY,
    run_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    policy          JSONB NOT NULL,
    rows_deleted    JSONB NOT NULL
);
