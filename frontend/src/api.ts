import { useEffect, useRef, useState } from "react";

export const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? "/api";

export interface FilterState {
  start?: string;
  end?: string;
  channel: string[];
  segment: string[];
  device: string[];
  region: string[];
}

export function qs(f: Partial<FilterState>, extra: Record<string, string | number | boolean | undefined> = {}): string {
  const p = new URLSearchParams();
  if (f.start) p.set("start", f.start);
  if (f.end) p.set("end", f.end);
  for (const k of ["channel", "segment", "device", "region"] as const) {
    const v = f[k];
    if (v && v.length) p.set(k, v.join(","));
  }
  for (const [k, v] of Object.entries(extra)) if (v !== undefined) p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function api<T = any>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(API_BASE + path, { headers: { "Content-Type": "application/json" }, ...init });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const body = await res.json();
      msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch { /* not JSON */ }
    throw new ApiError(res.status, msg);
  }
  return res.json();
}

export const post = <T = any>(path: string, body: unknown) => api<T>(path, { method: "POST", body: JSON.stringify(body) });

/** Fetch on dependency change. Keeps the previous data while reloading (charts dim instead of flashing). */
export function useApi<T = any>(path: string | null, body?: unknown, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);
  const key = JSON.stringify([path, body]);
  const reload = () => {
    if (!path) return;
    const id = ++seq.current;
    setLoading(true);
    setError(null);
    (body === undefined ? api<T>(path) : post<T>(path, body))
      .then((d) => { if (id === seq.current) setData(d); })
      .catch((e) => { if (id === seq.current) setError(e.message ?? String(e)); })
      .finally(() => { if (id === seq.current) setLoading(false); });
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(reload, [key, ...deps]);
  return { data, error, loading, reload };
}

// ------------------------------------------------------------------ formatting
export const fmt = {
  int: (v: number | null | undefined) => (v == null ? "—" : Math.round(v).toLocaleString("en-US")),
  num: (v: number | null | undefined, d = 2) => (v == null ? "—" : v.toLocaleString("en-US", { maximumFractionDigits: d, minimumFractionDigits: d })),
  usd: (v: number | null | undefined, d = 0) => (v == null ? "—" : "$" + v.toLocaleString("en-US", { maximumFractionDigits: d, minimumFractionDigits: d })),
  pct: (v: number | null | undefined, d = 1) => (v == null ? "—" : (v * 100).toFixed(d) + "%"),
  signedPct: (v: number | null | undefined, d = 1) => (v == null ? "—" : (v > 0 ? "+" : "") + (v * 100).toFixed(d) + "%"),
  p: (v: number | null | undefined) => (v == null ? "—" : v < 0.0001 ? v.toExponential(1) : v.toFixed(4)),
  compact: (v: number) => (Math.abs(v) >= 1_000_000 ? (v / 1e6).toFixed(1) + "M" : Math.abs(v) >= 10_000 ? Math.round(v / 1000) + "K" : v.toLocaleString("en-US")),
  dur: (s: number | null | undefined) => {
    if (s == null) return "—";
    if (s < 60) return `${Math.round(s)}s`;
    if (s < 3600) return `${(s / 60).toFixed(1)}m`;
    if (s < 86400) return `${(s / 3600).toFixed(1)}h`;
    return `${(s / 86400).toFixed(1)}d`;
  },
  date: (d: string) => new Date(d + (d.length === 10 ? "T00:00:00Z" : "")).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" }),
};
