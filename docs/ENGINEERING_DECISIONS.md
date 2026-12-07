# Engineering decisions

Short records of the decisions that shape the system: the context, the choice, and what it costs.

### 1. PostgreSQL for both the event store and the analytical layer
**Context.** Millions of events, a single team, a laptop-scale demo that must also be credible as a design.
**Decision.** One PostgreSQL 16 database with `raw` / `core` / `analytics` / `exp` / `ops` schemas.
**Why.** Transactions across ingestion, transformation and erasure; `ON CONFLICT` for idempotency; `COPY` for bulk
load; window functions and JSONB cover the analytical needs at this volume.
**Cost.** A row store scans more than a columnar warehouse would; long-range ad-hoc queries are seconds, not
milliseconds. The layer boundaries are kept clean so `core`/`analytics` could move to a columnar store.

### 2. Immutable raw layer + replayable transformation
**Decision.** Ingestion writes validated events to `raw.events` and nothing else. Everything downstream is derived and
can be rebuilt by `replay`.
**Why.** Bugs in transformation logic are inevitable; with an immutable source they are fixed by redeploying and
replaying, not by patching data. The tests assert that replay equals the incremental result.
**Cost.** Raw storage (JSONB payloads) is the largest table; retention must respect the watermark.

### 3. Watermark on arrival order (`seq`), not event time
**Decision.** The incremental transform processes `seq > watermark`.
**Why.** An event-time watermark silently drops late events (2% of the data arrives hours to days late). Arrival
order guarantees every event is processed exactly once; the affected historical aggregates are recomputed.
**Cost.** Historical numbers change when late data arrives; the DQ report exposes the lag distribution so users know
how much.

### 4. Two levels of deduplication
**Decision.** `event_id` uniqueness at ingestion (retries) **and** a content `dedup_key` in the transformation
(double-fires that carry new ids); purchases deduplicated by `order_id`.
**Why.** They are different faults: retries resend the same event, double-fires create two events for one action.
Revenue must never double count.
**Cost.** Content dedup can merge two genuinely identical actions in the same second; for purchases `order_id` is the
business key so this cannot affect revenue.

### 5. Schema registry as JSON data, validated in code
**Decision.** Event schemas, versions, identity rules and the PII denylist live in `event_schemas.json`; the validator
interprets them; the taxonomy document is generated from the same file.
**Why.** Adding an event or version is a data change reviewed in one place; documentation cannot drift.
**Cost.** Less expressive than JSON Schema (no nested objects, no cross-field rules); sufficient for flat analytics
events.

### 6. Strip unknown properties instead of rejecting the event
**Why.** Rejecting a whole purchase because a client added a debug field loses revenue data; storing unknown fields
risks PII. Stripping + a warning keeps the event and the privacy guarantee, and the warning reaches the client.

### 7. Deterministic hash assignment with persisted stickiness
**Decision.** SHA-256 of `experiment:salt:unit`, separate salts for traffic and variant, first assignment persisted.
**Why.** Stateless and reproducible (the analysis can recompute every unit's expected variant to audit exposure
logging); persisted rows protect units when weights change mid-test.
**Cost.** Changing weights affects only new units, so allocation drifts from the configured weights. The SRM check
compares against configured weights; changing weights mid-test is therefore flagged — intentionally.

### 8. Exposure-based analysis with per-user metric windows
**Why.** Assignment-based analysis dilutes effects with users who never saw the change; calendar windows give early
enrollees more time to convert. Per-user windows after first exposure make units comparable.
**Cost.** Requires correct exposure logging, which is exactly what the SRM and exposure-integrity checks verify.

### 9. Fixed-horizon frequentist tests, with warnings rather than corrections for peeking
**Why.** Fixed-horizon tests are the most widely understood and the easiest to validate by simulation; the tool
enforces the discipline (recommendation stays `keep_running` until the end) and quantifies the cost of peeking.
**Cost.** No early stopping for large effects; sequential testing (mSPRT / alpha spending) is a listed extension.

### 10. Validate the statistics by simulating the production code
**Decision.** The Monte Carlo suite imports the same functions the API uses and runs them on data with known truth;
summary numbers are generated into `STATISTICAL_VALIDATION.md`, and fast versions of the key checks run in pytest.
**Why.** Formulas can be right in a notebook and wrong in code (a pooled vs unpooled SE, ddof, a one-sided p-value).
Only the implementation's error rates matter.

### 11. SQL for set operations, pandas for statistics
**Why.** Pushing joins, filters and distinct counts into PostgreSQL keeps data movement small; pandas/NumPy/SciPy
are better at rolling windows, reshaping and tests. Each analytics function is "one or two SQL queries, then
Python".
**Cost.** Some logic (e.g. funnels) lives in dynamically composed SQL, which is harder to read than Python; it is
covered by integration tests with hand-checked expected counts.

### 12. Pre-aggregated `user_daily` rather than materialised views
**Why.** Incremental maintenance of only the affected (user, date) pairs is straightforward in the pipeline;
`REFRESH MATERIALIZED VIEW` would recompute everything on every run.
**Cost.** The aggregation logic is duplicated knowledge (events → counters) that must stay in sync with event
semantics; integration tests check its values after late events and that a replay reproduces it exactly.

### 13. Defer secondary indexes during replay
**Why.** Bulk-inserting 1.3M rows into a table with five secondary indexes is dominated by index maintenance;
dropping them and rebuilding afterwards avoids that per-row cost. Measured gain on a 340k-event replay: 8% (BENCHMARKS.md) — modest at this size, because the dedup unique index on `dedup_key` must stay in place.
**Cost.** Replay holds exclusive locks; acceptable because replay is an operator action, not a routine one.

### 14. In-process token bucket and result cache
**Why.** Simple, testable and sufficient for one API process.
**Cost.** Not shared across processes or replicas: with N workers the effective limit is N× and caches are
duplicated. Redis is the production answer (documented, not implemented).

### 15. Synthetic data with ground truth
**Why.** Real product data with known causal effects does not exist. A generator with configurable true effects,
confounding (engagement drives both feature use and retention) and injected faults lets every method be checked
against the truth, including the uncomfortable cases (a missed effect, a confounded association).
**Cost.** Results describe the generator's world; the parametric behaviour model is simpler than real users.

### 16. The dashboard renders, it does not compute
**Why.** Every number has one implementation (the API), so the dashboard, the tests and the docs agree.
CSV export exports exactly what the API returned.

### 17. Pinned dependencies
`requirements.txt` pins direct dependencies; `requirements.lock` freezes the full resolved set; `package.json` uses
exact versions with a committed `package-lock.json`; Docker images are pinned to minor versions.
