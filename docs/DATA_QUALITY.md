# Data quality, privacy and retention

Quality is enforced at three points: **at ingestion** (schema validation: bad events never reach analytics), **in the
transformation** (deduplication, normalisation, business rules) and **after the fact** (monitoring checks with
thresholds). Implementation: `app/ingestion/validation.py`, `app/pipeline/transform.py`, `app/quality/checks.py`,
`app/privacy/service.py`.

## Faults injected by the generator and how each is handled

The synthetic generator deliberately produces the problems real event pipelines see
(`datagen/generator.py`, rates in `reports/generator_truth.json`):

| Injected fault | Rate | Handling | Where it is visible |
|---|---:|---|---|
| Client retries (same `event_id` resent) | 1% | `ON CONFLICT (event_id) DO NOTHING`; counted as duplicates | ingestion response, `duplicate_event_rate` |
| Double-fired events (new `event_id`, same content) | 0.4% | content `dedup_key` in the transform; purchases deduplicated by `order_id` | `content_duplicates_removed_in_transform` |
| Late arrivals (hours to days) | 2% | flagged `is_late`; processed in arrival order; affected user-days and sessions rebuilt | `late_arriving_events` (lag percentiles) |
| Missing `device_type` / `region` | 3% / 2% | `unknown` at event level; the user's value is imputed from their most common value | `missing_context_fields` |
| Naive timestamps (no time zone) | 1% | assumed UTC, warning attached | event `warnings` |
| Invalid events (bad id, unknown event, wrong type, future time…) | 0.3% | rejected, stored with error codes in `raw.invalid_events` | `invalid_event_rate`, ingestion page |
| PII sent by a client (email, phone, name…) | 1% | field stripped before storage, counted | `pii_fields_stripped` |
| Missing signup event | 0.5% | user created from first activity, `signup_source = inferred`, channel `unknown`; upgraded if the signup arrives later | `users_missing_signup_event` |
| Legacy `purchase_completed` v1 | 15% of purchases | upcast to v2 (`amount` → `revenue`, USD) | — |
| Tracking outage: desktop `add_to_cart` lost for 3 days from 2026-09-20 | — | detected, not repaired (the events never existed) | `event_volume_anomalies` |

On the seeded dataset (seed 42) the reconciliation holds: 1,324,649 events received → 13,139 `event_id` duplicates and
3,869 invalid rejected at ingestion → 1,307,641 raw → 5,332 content duplicates removed → 1,302,309 clean events; 141
users (0.7%) inferred without a signup event, 198 PII fields stripped, and the volume check flags exactly the three
outage days (robust z = −8.4, −8.4, −7.7).

## Monitoring checks

Run with `POST /v1/quality/checks/run` (and by the seed script); each result is stored in `ops.dq_results` with its
observed value, threshold and details, so trends can be charted.

| Check | Observed value | Warn | Fail | Rationale |
|---|---|---:|---:|---|
| `invalid_event_rate` | invalid / received at ingestion | 0.5% | 2% | a spike usually means a client release broke instrumentation; details list top error codes |
| `duplicate_event_rate` | `event_id` duplicates / received | 2% | 5% | retries are normal; a jump signals client retry storms |
| `late_arriving_events` | share received > 6 h after the event | 5% | 15% | late data silently changes historical numbers; p50/p95/p99 lag reported |
| `missing_context_fields` | worst missing rate among device, region, app version | 5% | 20% | breakdowns by device/region become unreliable |
| `optional_property_coverage` | missing rate of each optional property | report only | — | optional fields may be absent; coverage tells analysts what they can segment by |
| `event_volume_anomalies` | days with an anomalous *drop* per (event, device) | any | — | robust z = (count − rolling 28-day median) / (1.4826 · rolling MAD); \|z\| > 4; the last two days are skipped (still filling with late data); `experiment_exposure` excluded because its volume follows experiment schedules. Spikes are reported but do not warn |
| `purchase_without_checkout` | purchases with no `checkout_started` in the session | 1% | 5% | funnel integrity: instrumentation gaps make conversion look better than it is |
| `users_missing_signup_event` | inferred users / users | 1% | 5% | acquisition attribution is lost for these users |
| `anonymous_event_share` | events never linked to a user | report only | — | identity-resolution coverage |
| `pipeline_backlog` | raw events above the watermark | 10,000 | 100,000 | freshness of the analytical layer |
| `business_rule_rejections` | rejected / clean events | 0.1% | 1% | unknown currency, non-positive or implausible (> 100,000 USD) revenue |
| `pii_fields_stripped` | PII fields removed at ingestion (cumulative) | > 0 | — | never stored, but a client is sending data it should not |
| `experiment_exposure_conflicts` | worst share of units exposed to > 1 variant | 0.1% | 1% | assignment or caching bug in a client |

## Privacy

**Data minimisation by design**

- The schema registry allow-lists properties per event; unknown properties are stripped, not stored.
- A denylist (email, phone, name, address, IP, card number, SSN, date of birth, …) is stripped from `properties` and
  `context` even where a schema would otherwise allow the key.
- Free-text fields (search queries) are scrubbed of email addresses and long digit sequences.
- No IP address, user agent or precise location is collected; region is coarse; device is a three-value category.
- Invalid payloads are stored scrubbed and truncated, and expire after 30 days.
- User ids are opaque identifiers; nothing in the platform needs a name or email.

**Right to erasure** — `DELETE /v1/privacy/users/{user_id}`

1. Collect the user's linked anonymous ids from `core.identity_map` and the dates they were active.
2. Delete every row about the user or those anonymous ids from `raw.events`, `raw.invalid_events`, `core.*`,
   `analytics.user_daily`, `exp.assignments` and `exp.exposures`, in one transaction.
3. Rebuild `analytics.daily_metrics` for the affected dates so aggregates no longer include the user.
4. Store only a salted SHA-256 of the user id in `ops.deleted_users`; ingestion refuses future events whose user id
   hashes to it (`deleted_user`), so a stale client cannot resurrect the data.
5. Record the request, completion time and per-table row counts in `ops.deletion_requests` (audit without PII).

Experiment analyses already persisted in `exp.analysis_runs` contain only aggregates. Erasure does change future
analyses of completed experiments slightly; this is accepted and documented.

**Retention** — `POST /v1/privacy/retention/run`

- `raw.events` older than `PA_RAW_RETENTION_DAYS` (default 400) are deleted, **but only rows at or below the
  transformation watermark**, so retention can never delete data that has not been transformed.
- `raw.invalid_events` older than `PA_INVALID_RETENTION_DAYS` (default 30) are deleted.
- `core` and `analytics` are kept (they contain no free text and no PII); a production deployment would set a
  separate policy for them. After raw retention, a full replay can only rebuild the retained window; this
  trade-off is the reason the default retention is longer than a year.
- Each run is logged in `ops.retention_runs` with the policy and row counts.

**Not implemented** (see the README's limitations): encryption at rest and per-field encryption, access control on
the analytics API (the write key protects ingestion only), consent management, data export (right of access),
and audit logging of analytical reads.
