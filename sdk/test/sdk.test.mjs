// SDK behaviour tests (node:test, no browser): run with `npm test` (compiles to dist/ first).
import assert from "node:assert/strict";
import { test } from "node:test";
import { AnalyticsClient } from "../dist/index.js";

class MemoryStorage {
  constructor() { this.m = new Map(); }
  getItem(k) { return this.m.has(k) ? this.m.get(k) : null; }
  setItem(k, v) { this.m.set(k, String(v)); }
  removeItem(k) { this.m.delete(k); }
}

/** fetch stub: `script` is a list of responses ({status, body, headers}) consumed in order; the last one repeats. */
function stubFetch(script) {
  const calls = [];
  const f = async (url, init) => {
    calls.push({ url, init, body: init.body ? JSON.parse(init.body) : undefined });
    const r = script[Math.min(calls.length - 1, script.length - 1)];
    const status = r.status ?? 202;
    return {
      ok: status >= 200 && status < 300, status,
      headers: { get: (h) => (r.headers ?? {})[h] ?? null },
      json: async () => (typeof r.body === "function" ? r.body(calls[calls.length - 1].body) : r.body),
    };
  };
  return { f, calls };
}

const accepted = (b) => ({ batch_id: "b", received: b.events.length, accepted: b.events.length, duplicates: 0, invalid: 0, late: 0, errors: [] });

function client(fetchImpl, extra = {}) {
  return new AnalyticsClient({ endpoint: "http://api.test/", fetchImpl, storage: new MemoryStorage(), flushAt: 1000, ...extra });
}

test("events carry identity, a session and a session_started event", async () => {
  const { f, calls } = stubFetch([{ body: accepted }]);
  const c = client(f);
  c.track("page_viewed", { page: "/" });
  c.identify("u_1", "user_signed_up", { signup_method: "email", acquisition_channel: "direct" });
  c.track("product_viewed", { product_id: "p1", category: "home" });
  await c.flush();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "http://api.test/v1/events/batch");
  assert.equal(calls[0].init.headers["X-SDK"], "lumen-sdk-ts/1.0");
  const evs = calls[0].body.events;
  assert.deepEqual(evs.map((e) => e.event_name), ["session_started", "page_viewed", "user_signed_up", "product_viewed"]);
  const anon = evs[0].anonymous_id;
  assert.ok(anon && !evs[0].user_id, "before identify: anonymous only");
  assert.equal(evs[2].user_id, "u_1");
  assert.equal(evs[2].anonymous_id, anon, "the signup event links the anonymous id to the user");
  assert.ok(!evs[3].anonymous_id, "after identify: user id only");
  assert.equal(new Set(evs.map((e) => e.session_id)).size, 1);
  assert.equal(new Set(evs.map((e) => e.event_id)).size, 4);
  assert.equal(c.stats.sent, 4);
  assert.equal(c.pending, 0);
});

test("server errors are retried with the same event ids (idempotent)", async () => {
  const { f, calls } = stubFetch([{ status: 503, body: {} }, { body: accepted }]);
  const c = client(f);
  c.track("page_viewed", { page: "/a" });
  await c.flush();
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[0].body.events.map((e) => e.event_id), calls[1].body.events.map((e) => e.event_id));
  assert.equal(c.stats.retries, 1);
  assert.equal(c.pending, 0);
});

test("429 honours Retry-After and keeps the batch", async () => {
  const { f, calls } = stubFetch([{ status: 429, headers: { "Retry-After": "0" }, body: {} }, { body: accepted }]);
  const c = client(f);
  c.track("page_viewed", { page: "/b" });
  await c.flush();
  assert.equal(calls.length, 2);
  assert.equal(c.pending, 0);
});

test("a 4xx rejection is not retried forever; events are dropped and reported", async () => {
  const errors = [];
  const { f, calls } = stubFetch([{ status: 413, body: {} }]);
  const c = client(f, { onError: (e) => errors.push(e) });
  c.track("page_viewed", { page: "/c" });
  await c.flush();
  assert.equal(calls.length, 1);
  assert.equal(c.pending, 0);
  assert.equal(errors.length, 1);
});

test("network failures keep events queued and persisted for the next flush", async () => {
  const storage = new MemoryStorage();
  const failing = async () => { throw new Error("offline"); };
  const c1 = new AnalyticsClient({ endpoint: "http://api.test", fetchImpl: failing, storage, maxRetries: 0, flushAt: 1000 });
  c1.track("page_viewed", { page: "/d" });
  await c1.flush();
  assert.equal(c1.pending, 2);
  // A new client (e.g. after a page reload) restores the queue from storage and delivers it.
  const { f, calls } = stubFetch([{ body: accepted }]);
  const c2 = new AnalyticsClient({ endpoint: "http://api.test", fetchImpl: f, storage, flushAt: 1000 });
  assert.equal(c2.pending, 2);
  await c2.flush();
  assert.equal(calls[0].body.events.length, 2);
  assert.equal(c2.identity.anonymousId, c1.identity.anonymousId);
});

test("batches are split at flushAt", async () => {
  const { f, calls } = stubFetch([{ body: accepted }]);
  const c = client(f, { flushAt: 3 });
  for (let i = 0; i < 7; i++) c.track("page_viewed", { page: `/${i}` });
  await c.flush();
  assert.deepEqual(calls.map((x) => x.body.events.length), [3, 3, 2]);  // 7 page views + session_started
  assert.equal(c.pending, 0);
});

test("getVariant logs one exposure per session and needs a user id", async () => {
  const { f, calls } = stubFetch([{ body: { enrolled: true, variant: "treatment" } }]);
  const c = client(f);
  assert.equal(await c.getVariant("exp_1"), null, "anonymous visitors are not randomised");
  c.identify("u_2");
  assert.equal(await c.getVariant("exp_1"), "treatment");
  assert.equal(await c.getVariant("exp_1"), "treatment");
  assert.match(calls[0].url, /\/v1\/experiments\/exp_1\/assignment\?unit_id=u_2$/);
  // queue: session_started, login, one experiment_exposure
  const { f: f2, calls: sent } = stubFetch([{ body: accepted }]);
  c.opts.fetchImpl = f2;
  await c.flush();
  const exposures = sent[0].body.events.filter((e) => e.event_name === "experiment_exposure");
  assert.equal(exposures.length, 1);
  assert.deepEqual(exposures[0].properties, { experiment_id: "exp_1", variant: "treatment" });
});
