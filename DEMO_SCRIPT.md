# Demo script: Lumen, product analytics & experimentation (2 minutes)

A timestamped narration and shot list for a 2–2½ minute portfolio video. Everything on screen is real: a freshly
seeded PostgreSQL database, the FastAPI service and the React dashboard. The numbers quoted below are what the
seeded dataset (seed 42, 20,000 users) produces. Live-traffic counts vary slightly from run to run; everything else
is deterministic.

## Before recording (10 minutes, once)

| # | Do | Check |
|---|---|---|
| 1 | Start PostgreSQL (local on :5433, or `docker compose up -d db`) | `psql -p 5433 -U analytics -c "select 1" pa` works |
| 2 | `make api` (or `npm run demo` starts a temporary API by itself) | http://localhost:8000/health returns `ok` |
| 3 | `make web` | http://localhost:5173 loads |
| 4 | `make demo`: resets and seeds everything, then runs the scenario (~7 min) | ends with a 12-line summary, all ✓ |
| 5 | Open http://localhost:5173/guide?demo=1 | sidebar shows **Demo tour** with 4 screens |
| 6 | Terminal: dark theme, font 16–18 pt, ~110 columns wide; browser: 1920×1080, zoom 100%, bookmarks bar hidden | |
| 7 | Optional: `make record` produces `demo-output/lumen-demo.webm` with the browser part already paced | |

No `make` on Windows? `npm run demo`, `npm run demo:fast` and `npm run demo:record` run the same commands.

To redo a take, `make demo-fast` reruns the scenario in ~30 s without reseeding. Before the final take, run
`make demo` once more, so the database is exactly the seeded state plus one scenario run.

## Shot list and narration

### 0:00–0:20 · The problem and the use case
**Screen:** Start here (`/guide?demo=1`): the headline and the three orange figures.

> "Product teams ship changes on the strength of dashboards and A/B tests, and both fail quietly: tracking
> breaks, retries double-count revenue, and a test that's checked every day 'wins' by chance. Lumen is an
> analytics and experimentation platform I built end to end to make those failures visible. Here's the question it
> answers: our online store loses two in five shoppers at checkout. We tested a redesign. Should we ship it?"

**Cursor:** rest on "2 in 5", then on "+4.4%".

### 0:20–1:15 · Live walkthrough
**0:20 · Terminal: `make demo-fast`** (or show the tail of a `make demo` run). Let sections 2–3 scroll.

> "One command resets the database, generates 1.3 million events for 20,000 shoppers with real faults injected,
> and runs the scenario against the live API. First, it checks the data: 13 automated checks, and the volume check
> finds the tracking outage I injected, desktop add-to-cart at zero for three days in September. Then 200 new
> shoppers arrive through the ingestion API, and a retried batch is absorbed: zero events counted twice."

**0:40 · Browser: 2. The decision** (Checkout redesign v2).
- Scroll to **Recommendation**:
  > "Validity first: the 50/50 split holds, with 1,581 against 1,576 users and p = 0.93, and every logged variant
  > matches the assignment hash. Purchase conversion went from 60.8% to 63.5%, a 4.4% lift, but the interval runs
  > from −1.1% to +10.2%."
- Scroll to **Variance reduction with CUPED**:
  > "For revenue I use CUPED, which adjusts for what each user spent before the test. Same data, 9% narrower
  > interval, 17% less variance."
- Scroll to **Sample ratio mismatch / Power**:
  > "The verdict is 'no detectable effect', and the engine says what that means: this sample couldn't see a lift
  > smaller than 7.9%. So the answer isn't 'don't ship'. It's 'rerun with about 4,000 users per arm'. And because
  > the data is synthetic, I know the truth: the redesign really did help. This test was under-powered, and the
  > tool says so instead of claiming there was no effect."

### 1:15–1:45 · Edge cases and failure handling
**1:15 · Click "Compare: a broken experiment"** (onboarding tour): the red **Result withheld** panel.

> "Here's a test that should never be read: 1,847 against 1,531 users on a 50/50 split. The odds of that by
> chance are about one in twenty million. It's a logging bug, so the engine refuses to report the lift at all."

**1:25 · 3. Live pipeline → Run live scenario.** Let the six steps run. Pause on step 3 and step 6.

> "Now live traffic. Valid events go in. A retried batch is recognised by event ID. A broken client's events are
> blocked with an error code each, and an email address is stripped before storage. The pipeline processes
> everything in one transaction. In the terminal run you can see a simulated crash roll back with nothing
> half-written, and the re-run catches up exactly once. A user is erased from every table, and their next event is
> refused. Last, peeking: 4,000 A/A tests checked daily declare a false winner 25% of the time instead of 5%, so the
> engine holds its recommendation until the planned end date."

*(Alternative for the terminal: sections 4–5 of `make demo-fast` show the malformed events and the crash-and-recovery run.)*

### 1:45–2:00 · Architecture and benchmarks
**Screen: 4. Architecture.** Hold on the four stages, then scroll to "Measured, not claimed".

> "The architecture is SDK, FastAPI ingestion, an immutable raw layer, a watermark-based incremental transform, and
> analytical APIs, all on PostgreSQL. Every number here is measured by scripts in the repo: around 7,600 events a
> second through the API, 88 backend tests passing, and statistics validated by 20,000-run simulations, with false
> positives at 4.7–5.2% and interval coverage at 95%. Code, docs and the one-command demo are all in the repository."

## Terminal moments worth zooming into

| Section of `make demo` | What to show | Typical numbers |
|---|---|---|
| 1. Reset and seed | load and transform summary lines | 1,324,649 events; 13,139 duplicates; 3,869 invalid; 198 PII fields stripped |
| 2. Trust the data | `WARN event_volume_anomalies` line | add_to_cart on desktop dropped to zero, 2026-09-20 to 2026-09-22 |
| 3. Live traffic | `RETRY` line | accepted 0, duplicates 500 |
| 4. Bad input | five `⛔ rejected` lines with codes | `unknown_event`, `missing_required:revenue`, `future_timestamp`, `missing_identity`, `range_error:quantity` |
| 5. Failure recovery | `CRASH` → `RECOVERY` → `PIPELINE` | core rows +0 after the crash; re-run processes every pending event once |
| 6. The decision | `CUPED` line | revenue CI 9% narrower, variance −17% |
| 7. Guardrails | `SRM` and `PEEKING` lines | p = 5.4e-08; 5% → ~25% false positives |
| 9. Summary | the whole box | 12 ✓ lines, ~385 s end to end |

## Checklist before publishing

- [ ] Every screen in the video is one of the four demo screens or the terminal; no notifications, other tabs or bookmarks.
- [ ] Sidebar shows "API connected" (green dot) in every browser shot.
- [ ] The Live pipeline step tags read "Passed" or "Blocked as designed"; none read "Failed".
- [ ] Captions: "synthetic data with known ground truth" is said or shown once.
- [ ] The final card shows the repository link and "Python · FastAPI · PostgreSQL · React · TypeScript".
