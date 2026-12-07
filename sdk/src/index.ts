/**
 * Lumen analytics SDK — a small browser client for the ingestion API.
 *
 * Guarantees
 *  - Every event gets a client-generated UUID (event_id) at track() time. Retries resend the
 *    same id, so the server's idempotent insert turns network retries into acknowledged duplicates.
 *  - Events are queued and sent in batches (POST /v1/events/batch) every `flushIntervalMs` or
 *    when `flushAt` events are queued; the queue is persisted to localStorage so a page reload
 *    does not lose events.
 *  - 429 / 5xx / network errors back off exponentially (respecting Retry-After); 4xx other than
 *    429 are not retried (the server has already recorded invalid events).
 *  - Sessions follow the 30-minute inactivity rule; `session_started` is emitted automatically.
 *  - identify() links the anonymous id to the user id through a user_signed_up / login event.
 *  - The SDK never collects PII on its own; context is limited to device type, OS, locale, app version.
 */

export type Properties = Record<string, string | number | boolean | null>;

export interface AnalyticsOptions {
  endpoint: string;              // e.g. http://localhost:8000
  writeKey?: string;
  appVersion?: string;
  flushAt?: number;              // batch size trigger (default 20, max 1000)
  flushIntervalMs?: number;      // time trigger (default 5000)
  maxQueue?: number;             // oldest events are dropped beyond this (default 5000)
  maxRetries?: number;           // per batch (default 6)
  sessionTimeoutMs?: number;     // default 30 minutes
  storage?: Storage | null;      // default window.localStorage when available
  fetchImpl?: typeof fetch;
  onError?: (err: unknown) => void;
}

export interface TrackedEvent {
  event_id: string;
  event_name: string;
  schema_version: number;
  timestamp: string;
  user_id?: string;
  anonymous_id?: string;
  session_id: string;
  properties: Properties;
  context: Record<string, string>;
}

export interface BatchResponse {
  batch_id: string; received: number; accepted: number; duplicates: number; invalid: number; late: number;
  errors: { event_id: string | null; event_name: string | null; errors: string[] }[];
}

const KEY = "lumen_sdk_v1";

function uuid(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  const b = new Uint8Array(16);
  (typeof crypto !== "undefined" ? crypto : { getRandomValues: (a: Uint8Array) => a.map(() => Math.floor(Math.random() * 256)) })
    .getRandomValues(b);
  b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
  const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

function deviceType(): string {
  if (typeof navigator === "undefined") return "unknown";
  const ua = navigator.userAgent.toLowerCase();
  if (/ipad|tablet/.test(ua)) return "tablet";
  if (/mobi|iphone|android/.test(ua)) return "mobile";
  return "desktop";
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export class AnalyticsClient {
  private opts: Required<Omit<AnalyticsOptions, "writeKey" | "storage" | "onError" | "fetchImpl">> & AnalyticsOptions;
  private queue: TrackedEvent[] = [];
  private userId?: string;
  private anonymousId: string;
  private sessionId = "";
  private lastActivity = 0;
  private timer?: ReturnType<typeof setInterval>;
  private flushing: Promise<void> | null = null;
  private exposed = new Set<string>();
  readonly stats = { tracked: 0, sent: 0, duplicates: 0, invalid: 0, retries: 0, dropped: 0 };

  constructor(options: AnalyticsOptions) {
    this.opts = { flushAt: 20, flushIntervalMs: 5000, maxQueue: 5000, maxRetries: 6, sessionTimeoutMs: 30 * 60_000,
                  appVersion: "web", ...options };
    if (this.opts.flushAt > 1000) this.opts.flushAt = 1000;
    const saved = this.load();
    this.anonymousId = saved.anonymousId ?? `a_${uuid()}`;
    this.userId = saved.userId;
    this.queue = saved.queue ?? [];
    this.sessionId = saved.sessionId ?? "";
    this.lastActivity = saved.lastActivity ?? 0;
    this.persist();
    if (typeof window !== "undefined") {
      this.timer = setInterval(() => void this.flush(), this.opts.flushIntervalMs);
      window.addEventListener("pagehide", () => void this.flush());
    }
  }

  get identity() { return { userId: this.userId, anonymousId: this.anonymousId, sessionId: this.sessionId }; }
  get pending() { return this.queue.length; }

  /** Link the current anonymous visitor to a user id. `event` is user_signed_up for new users, login otherwise. */
  identify(userId: string, event: "user_signed_up" | "login" = "login", properties: Properties = {}): void {
    this.userId = userId;
    this.track(event, properties, { includeAnonymous: true });
  }

  reset(): void {
    this.userId = undefined;
    this.anonymousId = `a_${uuid()}`;
    this.sessionId = "";
    this.exposed.clear();
    this.persist();
  }

  page(path: string, pageType?: string): void {
    this.track("page_viewed", pageType ? { page: path, page_type: pageType } : { page: path });
  }

  track(eventName: string, properties: Properties = {}, o: { schemaVersion?: number; includeAnonymous?: boolean } = {}): TrackedEvent {
    const now = Date.now();
    if (!this.sessionId || now - this.lastActivity > this.opts.sessionTimeoutMs) {
      this.sessionId = `s_${uuid()}`;
      this.lastActivity = now;
      this.enqueue(this.build("session_started", { entry_page: typeof location !== "undefined" ? location.pathname : "/" }, 1, now, false));
    }
    this.lastActivity = now;
    const ev = this.build(eventName, properties, o.schemaVersion ?? 1, now, o.includeAnonymous ?? false);
    this.enqueue(ev);
    if (this.queue.length >= this.opts.flushAt) void this.flush();
    return ev;
  }

  /** Fetch (or reuse) the deterministic assignment and log one exposure per session. */
  async getVariant(experimentId: string): Promise<string | null> {
    if (!this.userId) return null;
    const res = await this.request(`/v1/experiments/${encodeURIComponent(experimentId)}/assignment?unit_id=${encodeURIComponent(this.userId)}`, "GET");
    if (!res.ok) return null;
    const a = await res.json();
    if (!a.enrolled) return null;
    const key = `${experimentId}:${this.sessionId}`;
    if (!this.exposed.has(key)) {
      this.exposed.add(key);
      this.track("experiment_exposure", { experiment_id: experimentId, variant: a.variant });
    }
    return a.variant as string;
  }

  /** Send everything queued. Concurrent calls share one in-flight flush. */
  flush(): Promise<void> {
    if (this.flushing) return this.flushing;
    this.flushing = this.doFlush().finally(() => { this.flushing = null; });
    return this.flushing;
  }

  shutdown(): Promise<void> {
    if (this.timer) clearInterval(this.timer);
    return this.flush();
  }

  // ------------------------------------------------------------------ internals
  private build(name: string, properties: Properties, version: number, now: number, includeAnonymous: boolean): TrackedEvent {
    const ev: TrackedEvent = {
      event_id: uuid(), event_name: name, schema_version: version, timestamp: new Date(now).toISOString(),
      session_id: this.sessionId, properties,
      context: { device_type: deviceType(), app_version: this.opts.appVersion, library: "lumen-sdk-ts/1.0",
                 ...(typeof navigator !== "undefined" ? { locale: navigator.language } : {}) },
    };
    if (this.userId) ev.user_id = this.userId;
    if (!this.userId || includeAnonymous) ev.anonymous_id = this.anonymousId;
    this.stats.tracked++;
    return ev;
  }

  private enqueue(ev: TrackedEvent): void {
    this.queue.push(ev);
    if (this.queue.length > this.opts.maxQueue) {
      this.stats.dropped += this.queue.length - this.opts.maxQueue;
      this.queue = this.queue.slice(-this.opts.maxQueue);
    }
    this.persist();
  }

  private async doFlush(): Promise<void> {
    while (this.queue.length) {
      const batch = this.queue.slice(0, Math.min(this.opts.flushAt, 1000));
      let attempt = 0;
      for (;;) {
        let res: Response | null = null;
        try {
          res = await this.request("/v1/events/batch", "POST", { events: batch });
        } catch (err) {
          this.opts.onError?.(err);
        }
        if (res && (res.ok || (res.status >= 400 && res.status < 500 && res.status !== 429))) {
          if (res.ok) {
            const body = (await res.json()) as BatchResponse;
            this.stats.sent += body.accepted;
            this.stats.duplicates += body.duplicates;
            this.stats.invalid += body.invalid;
            if (body.invalid) this.opts.onError?.(body.errors);
          } else {
            this.opts.onError?.(new Error(`batch rejected with ${res.status}`));
          }
          this.queue = this.queue.slice(batch.length);
          this.persist();
          break;
        }
        if (++attempt > this.opts.maxRetries) return;     // keep events queued for the next flush
        this.stats.retries++;
        const retryAfter = res?.headers.get("Retry-After");
        await sleep(retryAfter ? Number(retryAfter) * 1000 : Math.min(30_000, 250 * 2 ** attempt + Math.random() * 250));
      }
    }
  }

  private request(path: string, method: "GET" | "POST", body?: unknown): Promise<Response> {
    const f = this.opts.fetchImpl ?? fetch;
    const headers: Record<string, string> = { "Content-Type": "application/json", "X-SDK": "lumen-sdk-ts/1.0" };
    if (this.opts.writeKey) headers["X-Write-Key"] = this.opts.writeKey;
    return f(this.opts.endpoint.replace(/\/$/, "") + path, { method, headers, body: body ? JSON.stringify(body) : undefined, keepalive: true });
  }

  private storage(): Storage | null {
    if (this.opts.storage !== undefined) return this.opts.storage;
    try { return typeof localStorage !== "undefined" ? localStorage : null; } catch { return null; }
  }

  private load(): Partial<{ anonymousId: string; userId: string; queue: TrackedEvent[]; sessionId: string; lastActivity: number }> {
    try { return JSON.parse(this.storage()?.getItem(KEY) ?? "{}"); } catch { return {}; }
  }

  private persist(): void {
    try {
      this.storage()?.setItem(KEY, JSON.stringify({ anonymousId: this.anonymousId, userId: this.userId, queue: this.queue,
                                                    sessionId: this.sessionId, lastActivity: this.lastActivity }));
    } catch { /* storage full or unavailable: queue stays in memory */ }
  }
}
