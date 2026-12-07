import { useRef, useState, type ReactNode } from "react";
import { api, fmt, post } from "../api";
import { Bars } from "../components/charts";
import { PageHeader } from "../components/ui";

/**
 * Live pipeline: one button sends real traffic through the ingestion API and walks every safeguard in order.
 * Nothing is simulated in the browser: every number shown is the server's response.
 */

type State = "idle" | "running" | "done" | "blocked" | "error";
interface Step { key: string; title: string; what: string; state: State; ms?: number; body?: ReactNode }

const STEPS: Omit<Step, "state">[] = [
  { key: "ingest", title: "New shoppers arrive", what: "Browse, cart, checkout and purchase events for new users, sent in batches to the ingestion API." },
  { key: "retry", title: "The network retries a batch", what: "The same batch is sent again, as a mobile client does after a timeout." },
  { key: "bad", title: "A broken client sends bad data", what: "Unknown event, missing revenue, a future timestamp, no identity, a negative quantity, and an email address." },
  { key: "transform", title: "The pipeline processes what arrived", what: "Incremental run from the watermark: one transaction, so a crash leaves nothing half-written." },
  { key: "erase", title: "A customer asks to be forgotten", what: "Erasure across every layer, then a new event for that user is sent." },
  { key: "peek", title: "Someone wants to check results daily", what: "Thousands of A/A tests (no real effect) analysed every day for 20 days with the production z-test." },
];

const CATS = ["home", "kitchen", "outdoor", "electronics", "beauty"];
const CHANNELS = ["organic_search", "paid_search", "social", "email", "referral"];
const pick = <T,>(a: T[]) => a[Math.floor(Math.random() * a.length)];

function journeys(n: number, tag: string) {
  const now = Date.now();
  const events: any[] = [];
  const users: string[] = [];
  const ev = (name: string, t: number, properties: any, ids: any, v = 1, device = "mobile") => ({
    event_id: crypto.randomUUID(), event_name: name, schema_version: v, timestamp: new Date(t).toISOString(), properties,
    context: { device_type: device, region: pick(["us", "gb", "de", "in"]), app_version: "4.1.0", library: "dashboard-live" }, ...ids,
  });
  for (let i = 0; i < n; i++) {
    const user = `live_${tag}_${i}`, anon = `anon_${tag}_${i}`, session_id = `sess_${tag}_${i}`;
    const device = pick(["mobile", "mobile", "desktop", "tablet"]);
    let t = now - (20 + Math.random() * 90) * 60_000;
    const step = () => (t += (5 + Math.random() * 85) * 1000);
    events.push(ev("page_viewed", t, { page: "/", page_type: "landing" }, { anonymous_id: anon, session_id }, 1, device));
    step();
    events.push(ev("user_signed_up", t, { signup_method: pick(["email", "google", "apple"]), acquisition_channel: pick(CHANNELS),
      customer_segment: "consumer" }, { user_id: user, anonymous_id: anon, session_id }, 1, device));
    users.push(user);
    const cart: number[] = [];
    for (let k = 0; k < 1 + Math.floor(Math.random() * 4); k++) {
      step();
      const product_id = `p${1 + Math.floor(Math.random() * 900)}`, category = pick(CATS), price = Math.round((8 + Math.random() * 130) * 100) / 100;
      events.push(ev("product_viewed", t, { product_id, category, price }, { user_id: user, session_id }, 1, device));
      if (Math.random() < 0.35) {
        step(); cart.push(price);
        events.push(ev("add_to_cart", t, { product_id, quantity: 1, price, category }, { user_id: user, session_id }, 1, device));
      }
    }
    if (cart.length && Math.random() < 0.65) {
      const value = Math.round(cart.reduce((a, b) => a + b, 0) * 100) / 100;
      step();
      events.push(ev("checkout_started", t, { cart_value: value, n_items: cart.length }, { user_id: user, session_id }, 1, device));
      if (Math.random() < 0.6) {
        step();
        events.push(ev("purchase_completed", t, { order_id: `o_${tag}_${i}`, revenue: value, currency: "USD", n_items: cart.length,
          payment_method: "card" }, { user_id: user, session_id }, 2, device));
      }
    }
  }
  return { events, users };
}

function malformed() {
  const now = Date.now();
  const base = (label: string, name: string, properties: any, extra: any = {}, t = now, v = 1) => ({
    label, event: { event_id: crypto.randomUUID(), event_name: name, schema_version: v, timestamp: new Date(t).toISOString(), properties,
      context: { device_type: "desktop" }, ...extra },
  });
  return [
    base("Unknown event name", "checkout_exploded", {}, { user_id: "live_bad_1" }),
    base("Purchase without revenue", "purchase_completed", { order_id: "o_bad", currency: "USD", n_items: 1 }, { user_id: "live_bad_2" }, now, 2),
    base("Timestamp 3 days ahead", "page_viewed", { page: "/" }, { anonymous_id: "anon_bad_3" }, now + 3 * 86_400_000),
    base("No user or anonymous id", "product_viewed", { product_id: "p1", category: "home" }),
    base("Negative quantity", "add_to_cart", { product_id: "p1", quantity: -2, price: 9.5 }, { user_id: "live_bad_5" }),
    base("Email in properties", "page_viewed", { page: "/account", email: "jane@example.com" }, { anonymous_id: "anon_pii_6" }),
  ];
}

const timed = async <T,>(f: () => Promise<T>): Promise<[T, number]> => {
  const t0 = performance.now();
  const r = await f();
  return [r, performance.now() - t0];
};
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

export default function Live() {
  const [steps, setSteps] = useState<Step[]>(STEPS.map((s) => ({ ...s, state: "idle" })));
  const [score, setScore] = useState({ accepted: 0, duplicates: 0, blocked: 0, erased: 0 });
  const [running, setRunning] = useState(false);
  const [done, setDone] = useState(false);
  const stepRefs = useRef<Record<string, HTMLLIElement | null>>({});

  const set = (key: string, patch: Partial<Step>) => setSteps((all) => all.map((s) => (s.key === key ? { ...s, ...patch } : s)));
  const begin = (key: string) => {
    set(key, { state: "running", body: undefined, ms: undefined });
    stepRefs.current[key]?.scrollIntoView({ behavior: "smooth", block: "center" });
  };

  const run = async () => {
    setRunning(true); setDone(false);
    setSteps(STEPS.map((s) => ({ ...s, state: "idle" })));
    setScore({ accepted: 0, duplicates: 0, blocked: 0, erased: 0 });
    const tag = Date.now().toString(36);
    let current = "ingest";
    try {
      // 1 ingest
      begin(current);
      const { events, users } = journeys(50, tag);
      const batches: any[][] = [];
      for (let i = 0; i < events.length; i += 500) batches.push(events.slice(i, i + 500));
      let accepted = 0, server = 0, total = 0;
      for (const b of batches) {
        const [r, ms] = await timed(() => post<any>("/v1/events/batch", { events: b }));
        accepted += r.accepted; server += r.latency_ms; total += ms;
      }
      const purchases = events.filter((e) => e.event_name === "purchase_completed").length;
      setScore((s) => ({ ...s, accepted }));
      set(current, { state: "done", ms: total, body: <Metrics items={[
        ["Events accepted", fmt.int(accepted)], ["Shoppers", "50"], ["Purchases", fmt.int(purchases)], ["Server time", `${server.toFixed(0)} ms`]]} /> });
      await wait(700);

      // 2 retry
      current = "retry"; begin(current);
      const [rr, rms] = await timed(() => post<any>("/v1/events/batch", { events: batches[0] }));
      setScore((s) => ({ ...s, duplicates: rr.duplicates }));
      set(current, { state: rr.accepted === 0 ? "done" : "error", ms: rms, body: <Metrics items={[
        ["Sent again", fmt.int(batches[0].length)], ["Stored twice", fmt.int(rr.accepted)], ["Recognised as duplicates", fmt.int(rr.duplicates)]]}
        note="Idempotent by event_id: retries can never double-count revenue." /> });
      await wait(700);

      // 3 bad input
      current = "bad"; begin(current);
      const bad = malformed();
      const [br, bms] = await timed(() => post<any>("/v1/events/batch", { events: bad.map((b) => b.event) }));
      const errs: Record<string, string[]> = Object.fromEntries(br.errors.map((e: any) => [e.event_id, e.errors]));
      setScore((s) => ({ ...s, blocked: br.invalid }));
      set(current, { state: "blocked", ms: bms, body: (
        <ul className="grid gap-2 sm:grid-cols-2">
          {bad.map((b) => {
            const codes = errs[b.event.event_id];
            return (
              <li key={b.label} className="flex items-center justify-between gap-3 rounded-control bg-raised px-3 py-2 text-sm">
                <span className="text-ink">{b.label}</span>
                {codes ? <span className="shrink-0 rounded-full bg-critical/15 px-2.5 py-0.5 font-data text-xs text-[#ff8a80]">{codes.join(", ")}</span>
                  : <span className="shrink-0 rounded-full bg-good/15 px-2.5 py-0.5 text-xs text-goodText">accepted, {br.pii_fields_stripped} PII field removed</span>}
              </li>
            );
          })}
        </ul>) });
      await wait(900);

      // 4 transform
      current = "transform"; begin(current);
      const before = await api<any>("/v1/pipeline/status");
      const [run, tms] = await timed(() => post<any>("/v1/pipeline/run", {}));
      const after = await api<any>("/v1/pipeline/status");
      set(current, { state: "done", ms: tms, body: <Metrics items={[
        ["Events waiting", fmt.int(before.pending_events)], ["Transformed", fmt.int(run.n_inserted)],
        ["Users recomputed", fmt.int(run.n_affected_users)], ["Watermark", `${fmt.int(before.watermark_seq)} → ${fmt.int(after.watermark_seq)}`]]}
        note={`Run took ${run.duration_ms.toFixed(0)} ms on the server; dashboards refresh because the watermark moved.`} /> });
      await wait(700);

      // 5 erase
      current = "erase"; begin(current);
      const victim = users[0];
      const [er, ems] = await timed(() => api<any>(`/v1/privacy/users/${encodeURIComponent(victim)}`, { method: "DELETE" }));
      const removed = Object.values(er.rows_deleted as Record<string, number>).reduce((a, b) => a + b, 0);
      const again = journeys(1, tag + "x").events[1];
      again.user_id = victim;
      const ag = await post<any>("/v1/events/batch", { events: [again] });
      const refused = ag.invalid === 1;
      setScore((s) => ({ ...s, erased: removed }));
      set(current, { state: refused ? "done" : "error", ms: ems, body: <Metrics items={[
        ["Rows removed", fmt.int(removed)], ["Layers", `${Object.keys(er.rows_deleted).length} tables`], ["New event for that user", refused ? "Refused" : "Accepted"]]}
        note="Matched by a salted hash, so the platform can refuse the user without keeping their id." /> });
      await wait(700);

      // 6 peeking
      current = "peek"; begin(current);
      const [pk, pms] = await timed(() => post<any>("/v1/simulation/peeking", { n_sims: 4000, days: 20 }));
      const looks = pk.stop_at_first_significant_by_number_of_looks;
      const rows = Object.entries(looks).map(([k, v]: any) => ({ looks: k === "1" ? "Once, at the end" : `${k} looks`, rate: v.rate }));
      set(current, { state: "blocked", ms: pms, body: (
        <div className="grid gap-4 lg:grid-cols-[1fr_260px]">
          <Bars data={rows} x="looks" series={[{ key: "rate", label: "False-positive rate" }]} format={(v) => fmt.pct(v, 0)} height={200}
                colors={(_, i) => (i === 0 ? "#00a888" : "#e76624")} xFormat={(v) => String(v)} />
          <div className="self-center">
            <p className="text-sm text-ink2">With no real effect, stopping at the first p &lt; 0.05 declares a winner</p>
            <p className="mt-1 text-[44px] font-semibold leading-none text-accent">{fmt.pct(looks["20"].rate, 0)}</p>
            <p className="mt-1 text-sm text-ink2">of the time, against {fmt.pct(pk.fixed_horizon.rate, 0)} when analysed once. The engine
              keeps recommending <b className="text-ink">keep running</b> until the planned end date.</p>
          </div>
        </div>) });
      setDone(true);
    } catch (e: any) {
      set(current, { state: "error", body: <p className="text-sm text-[#ff8a80]">{e.message ?? String(e)}</p> });
    } finally {
      setRunning(false);
    }
  };

  return (
    <>
      <PageHeader title="Live pipeline"
                  description="Send real traffic through the ingestion API and watch each safeguard respond. Every number below is the server's answer, read back after the call.">
        <div className="flex flex-wrap items-center gap-3">
          <button className="btn-primary" onClick={run} disabled={running} data-demo="run-live">
            {running ? "Running…" : done ? "Run again" : "Run live scenario"}
          </button>
          <span className="text-sm text-ink2">Six steps, about 15 seconds. Safe to run repeatedly.</span>
        </div>
      </PageHeader>

      <div className="kpi-strip mb-6 grid grid-cols-2 lg:grid-cols-4">
        <Score label="Events accepted" value={score.accepted} tone="good" />
        <Score label="Duplicates absorbed" value={score.duplicates} tone="neutral" />
        <Score label="Bad events blocked" value={score.blocked} tone="block" />
        <Score label="Rows erased on request" value={score.erased} tone="neutral" />
      </div>

      <ol className="space-y-3">
        {steps.map((s, i) => (
          <li key={s.key} ref={(el) => { stepRefs.current[s.key] = el; }} data-step={s.key} data-state={s.state}
              className={`rounded-panel border p-5 transition-colors duration-300 ${
                s.state === "running" ? "border-accent bg-surface shadow-glow" : s.state === "idle" ? "border-hair bg-surface/60" : "border-hair bg-surface"}`}>
            <div className="flex items-start gap-4">
              <span className={`text-[26px] font-semibold leading-none tabular ${s.state === "idle" ? "text-ink2/50" : "text-accent"}`}>
                {String(i + 1).padStart(2, "0")}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className={`text-lg font-semibold ${s.state === "idle" ? "text-ink2" : "text-ink"}`}>{s.title}</h2>
                  <StateTag state={s.state} ms={s.ms} />
                </div>
                <p className="mt-1 text-sm text-ink2">{s.what}</p>
                {s.body && <div className="mt-4">{s.body}</div>}
              </div>
            </div>
          </li>
        ))}
      </ol>
    </>
  );
}

function StateTag({ state, ms }: { state: State; ms?: number }) {
  const map: Record<State, { label: string; cls: string; icon: string }> = {
    idle: { label: "Waiting", cls: "bg-raised text-ink2", icon: "○" },
    running: { label: "Running", cls: "bg-accent/15 text-accent", icon: "◐" },
    done: { label: "Passed", cls: "bg-good/15 text-goodText", icon: "✓" },
    blocked: { label: "Blocked as designed", cls: "bg-accent/15 text-accent", icon: "⛔" },
    error: { label: "Failed", cls: "bg-critical/15 text-[#ff8a80]", icon: "✕" },
  };
  const m = map[state];
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-semibold ${m.cls}`}>
      <span aria-hidden className={state === "running" ? "animate-spin" : ""}>{m.icon}</span>{m.label}
      {ms != null && <span className="font-data font-normal opacity-80">· {ms.toFixed(0)} ms</span>}
    </span>
  );
}

function Metrics({ items, note }: { items: [string, string][]; note?: string }) {
  return (
    <div>
      <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {items.map(([k, v]) => (
          <div key={k} className="rounded-control bg-raised px-4 py-3">
            <dt className="text-xs text-ink2">{k}</dt>
            <dd className="mt-1 text-xl font-semibold text-ink">{v}</dd>
          </div>
        ))}
      </dl>
      {note && <p className="mt-2 text-xs text-ink2">{note}</p>}
    </div>
  );
}

function Score({ label, value, tone }: { label: string; value: number; tone: "good" | "block" | "neutral" }) {
  return (
    <div className="bg-surface px-5 py-4">
      <p className="text-[13px] text-ink2">{label}</p>
      <p className={`mt-1 text-[30px] font-semibold leading-none tabular ${tone === "block" && value ? "text-accent" : "text-ink"}`}>{fmt.int(value)}</p>
    </div>
  );
}
