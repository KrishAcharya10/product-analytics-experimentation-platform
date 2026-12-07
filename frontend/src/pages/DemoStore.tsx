import { useEffect, useMemo, useRef, useState } from "react";
import { AnalyticsClient } from "@sdk";
import { API_BASE, fmt } from "../api";
import { Card, Note, PageHeader } from "../components/ui";

const PRODUCTS = [
  { id: "p_lamp_01", name: "Desk lamp", category: "home", price: 39 },
  { id: "p_mug_02", name: "Ceramic mug", category: "kitchen", price: 14 },
  { id: "p_pack_03", name: "Day backpack", category: "outdoor", price: 69 },
  { id: "p_book_04", name: "Field notebook", category: "stationery", price: 9 },
];

/** A tiny shop that emits real events through the TypeScript SDK to the ingestion API. */
export default function DemoStore() {
  const endpoint = API_BASE.startsWith("http") ? API_BASE : `${window.location.origin}${API_BASE}`;
  const client = useMemo(() => new AnalyticsClient({ endpoint, appVersion: "demo-store", flushAt: 10, flushIntervalMs: 3000 }), [endpoint]);
  const [cart, setCart] = useState<{ id: string; price: number }[]>([]);
  const [log, setLog] = useState<string[]>([]);
  const [, tick] = useState(0);
  const [variant, setVariant] = useState<string | null>(null);
  const [userId, setUserId] = useState("");
  const viewed = useRef(false);

  useEffect(() => {
    const t = setInterval(() => tick((x) => x + 1), 1000);
    if (!viewed.current) { viewed.current = true; client.page("/demo", "home"); note("page_viewed /demo"); }
    return () => clearInterval(t);
  }, [client]);
  const note = (s: string) => setLog((l) => [`${new Date().toLocaleTimeString()}  ${s}`, ...l].slice(0, 30));
  const id = client.identity;

  const signUp = () => {
    const u = userId || `demo_${Math.random().toString(36).slice(2, 9)}`;
    client.identify(u, "user_signed_up", { signup_method: "email", acquisition_channel: "direct", customer_segment: "consumer" });
    setUserId(u); note(`user_signed_up as ${u} (anonymous id linked)`);
  };
  const view = (p: typeof PRODUCTS[number]) => { client.track("product_viewed", { product_id: p.id, category: p.category, price: p.price }); note(`product_viewed ${p.id}`); };
  const add = (p: typeof PRODUCTS[number]) => {
    client.track("add_to_cart", { product_id: p.id, quantity: 1, price: p.price, category: p.category });
    setCart([...cart, { id: p.id, price: p.price }]); note(`add_to_cart ${p.id}`);
  };
  const total = cart.reduce((s, c) => s + c.price, 0);
  const checkout = () => {
    client.track("checkout_started", { cart_value: total, n_items: cart.length, checkout_version: variant ?? "control" });
    note(`checkout_started $${total}`);
  };
  const buy = () => {
    const order = `o_demo_${Date.now()}`;
    client.track("purchase_completed", { order_id: order, revenue: total, currency: "USD", n_items: cart.length, payment_method: "card" }, { schemaVersion: 2 });
    setCart([]); note(`purchase_completed ${order} $${total}`);
  };
  const exposure = async () => {
    const v = await client.getVariant("free_shipping_threshold");
    setVariant(v); note(v ? `assigned to '${v}' (exposure logged once per session)` : "not enrolled (experiment not running, or not signed in)");
  };
  const search = () => { client.track("search_performed", { query: "lamp for jane@example.com", results_count: 3 }); note("search_performed (email in query will be scrubbed server-side)"); };

  return (
    <>
      <PageHeader title="SDK demo store" description="Every click below is tracked with @lumen/analytics-sdk: batched, persisted in localStorage, retried with backoff, and sent to POST /v1/events/batch. Run the pipeline (Data quality page) to see the events in the analytics." />
      <div className="grid gap-4 xl:grid-cols-[1fr_380px]">
        <div className="space-y-4">
          <Card title="Lumen Market (demo)">
            <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
              {!id.userId ? <>
                <input className="input" placeholder="user id (optional)" value={userId} onChange={(e) => setUserId(e.target.value)} />
                <button className="btn btn-primary" onClick={signUp}>Sign up</button>
              </> : <span>Signed in as <b>{id.userId}</b></span>}
              {id.userId && <button className="btn" onClick={() => { client.reset(); setUserId(""); setVariant(null); note("reset: new anonymous id"); }}>Sign out</button>}
              <button className="btn" onClick={search}>Search</button>
              <button className="btn" onClick={exposure}>Get experiment variant</button>
              {variant && <span className="rounded bg-raised px-2 py-1 text-xs">free_shipping_threshold: {variant}</span>}
            </div>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {PRODUCTS.map((p) => (
                <div key={p.id} className="rounded-md border border-hair p-3">
                  <button className="text-left font-medium text-accent hover:underline" onClick={() => view(p)}>{p.name}</button>
                  <p className="text-xs text-ink2">{p.category} · {fmt.usd(p.price)}</p>
                  <button className="btn mt-2 w-full" onClick={() => add(p)}>Add to cart</button>
                </div>
              ))}
            </div>
            <div className="mt-4 flex items-center gap-3 border-t border-hair pt-3 text-sm">
              <span>Cart: {cart.length} item(s), {fmt.usd(total)}</span>
              <button className="btn" disabled={!cart.length} onClick={checkout}>Checkout</button>
              <button className="btn btn-primary" disabled={!cart.length || !id.userId} onClick={buy} title={!id.userId ? "purchase_completed requires a user id" : ""}>Pay</button>
            </div>
            {!id.userId && <p className="mt-2 text-xs text-ink2">Purchases require a signed-in user (the schema marks purchase_completed as user_required).</p>}
          </Card>
          <Note>Privacy: the SDK sends no IP, name or email. Free-text search queries are scrubbed of emails and long digit runs at ingestion, and unknown or denylisted properties are stripped.</Note>
        </div>
        <div className="space-y-4">
          <Card title="SDK state">
            <dl className="grid grid-cols-2 gap-1 text-sm tabular">
              <dt className="text-ink2">Anonymous id</dt><dd className="truncate" title={id.anonymousId}>{id.anonymousId}</dd>
              <dt className="text-ink2">Session</dt><dd className="truncate" title={id.sessionId}>{id.sessionId || "—"}</dd>
              <dt className="text-ink2">Queued</dt><dd>{client.pending}</dd>
              <dt className="text-ink2">Tracked</dt><dd>{client.stats.tracked}</dd>
              <dt className="text-ink2">Accepted by API</dt><dd>{client.stats.sent}</dd>
              <dt className="text-ink2">Duplicates</dt><dd>{client.stats.duplicates}</dd>
              <dt className="text-ink2">Invalid</dt><dd>{client.stats.invalid}</dd>
              <dt className="text-ink2">Retries</dt><dd>{client.stats.retries}</dd>
            </dl>
            <button className="btn mt-3" onClick={() => void client.flush()}>Flush now</button>
          </Card>
          <Card title="Event log">
            <pre className="max-h-80 overflow-auto text-[11px] leading-5">{log.join("\n") || "No events yet"}</pre>
          </Card>
        </div>
      </div>
    </>
  );
}
