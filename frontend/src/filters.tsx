import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api, type FilterState } from "./api";

export interface Meta {
  data_start: string;
  data_end: string;
  dimensions: Record<string, string[]>;
  event_names: string[];
  features: string[];
}

type Preset = "7" | "30" | "90" | "180" | "all" | "custom";

interface Ctx {
  meta: Meta | null;
  filters: FilterState;
  preset: Preset;
  setPreset: (p: Preset) => void;
  setRange: (start: string, end: string) => void;
  setDim: (dim: "channel" | "segment" | "device" | "region", values: string[]) => void;
  clear: () => void;
}

const FilterCtx = createContext<Ctx | null>(null);

function shift(d: string, days: number): string {
  const t = new Date(d + "T00:00:00Z");
  t.setUTCDate(t.getUTCDate() + days);
  return t.toISOString().slice(0, 10);
}

export function FilterProvider({ children }: { children: ReactNode }) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [preset, setPresetState] = useState<Preset>("90");
  const [filters, setFilters] = useState<FilterState>({ channel: [], segment: [], device: [], region: [] });

  useEffect(() => { api<Meta>("/v1/analytics/meta").then(setMeta).catch(() => setMeta(null)); }, []);

  const rangeFor = (p: Preset, m: Meta | null) => {
    if (!m || p === "custom") return {};
    if (p === "all") return { start: m.data_start, end: m.data_end };
    const s = shift(m.data_end, -(Number(p) - 1));
    return { start: s < m.data_start ? m.data_start : s, end: m.data_end };
  };

  useEffect(() => { if (meta) setFilters((f) => ({ ...f, ...rangeFor(preset, meta) })); /* eslint-disable-next-line */ }, [meta]);

  const value = useMemo<Ctx>(() => ({
    meta, filters, preset,
    setPreset: (p) => { setPresetState(p); if (p !== "custom") setFilters((f) => ({ ...f, ...rangeFor(p, meta) })); },
    setRange: (start, end) => { setPresetState("custom"); setFilters((f) => ({ ...f, start, end })); },
    setDim: (dim, values) => setFilters((f) => ({ ...f, [dim]: values })),
    clear: () => setFilters((f) => ({ ...f, channel: [], segment: [], device: [], region: [] })),
  }), [meta, filters, preset]);

  return <FilterCtx.Provider value={value}>{children}</FilterCtx.Provider>;
}

export function useFilters(): Ctx {
  const c = useContext(FilterCtx);
  if (!c) throw new Error("FilterProvider missing");
  return c;
}

const PRESETS: { key: Preset; label: string }[] = [
  { key: "7", label: "Last 7 days" }, { key: "30", label: "Last 30 days" }, { key: "90", label: "Last 90 days" },
  { key: "180", label: "Last 180 days" }, { key: "all", label: "All data" },
];

function MultiSelect({ label, options, value, onChange }: { label: string; options: string[]; value: string[]; onChange: (v: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const h = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, []);
  const summary = value.length === 0 ? "All" : value.length === 1 ? value[0].replace(/_/g, " ") : `${value.length} selected`;
  return (
    <div className="relative" ref={ref}>
      <button className="btn" onClick={() => setOpen((o) => !o)} aria-haspopup="listbox" aria-expanded={open}>
        <span className="text-ink2">{label}:</span> <span className={value.length ? "font-medium" : ""}>{summary}</span>
        <span aria-hidden className="text-ink2">▾</span>
      </button>
      {open && (
        <div className="absolute z-30 mt-1 max-h-72 w-56 overflow-auto rounded-md border border-hair bg-surface py-1 shadow-lg" role="listbox">
          {options.map((o) => {
            const on = value.includes(o);
            return (
              <label key={o} className="flex cursor-pointer items-center gap-2 px-3 py-1.5 text-sm hover:bg-raised">
                <input type="checkbox" checked={on} onChange={() => onChange(on ? value.filter((x) => x !== o) : [...value, o])} />
                <span>{o.replace(/_/g, " ")}</span>
              </label>
            );
          })}
          {value.length > 0 && (
            <button className="mt-1 w-full border-t border-hair px-3 py-1.5 text-left text-xs text-accent" onClick={() => onChange([])}>
              Clear
            </button>
          )}
        </div>
      )}
    </div>
  );
}

/** One row of filters above the content they scope: date range first, then dimensions. */
export function FilterBar({ dims = ["channel", "segment", "device", "region"] as const, showDates = true }:
  { dims?: readonly ("channel" | "segment" | "device" | "region")[]; showDates?: boolean }) {
  const { meta, filters, preset, setPreset, setRange, setDim, clear } = useFilters();
  const anyDim = dims.some((d) => filters[d].length);
  return (
    <div className="flex flex-wrap items-center gap-2">
      {showDates && (
        <>
          <select className="input" value={preset} onChange={(e) => setPreset(e.target.value as Preset)} aria-label="Date range">
            {PRESETS.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}
            <option value="custom">Custom range</option>
          </select>
          <input type="date" className="input" aria-label="Start date" value={filters.start ?? ""} min={meta?.data_start} max={meta?.data_end}
                 onChange={(e) => setRange(e.target.value, filters.end ?? meta?.data_end ?? "")} />
          <span className="text-ink2">→</span>
          <input type="date" className="input" aria-label="End date" value={filters.end ?? ""} min={meta?.data_start} max={meta?.data_end}
                 onChange={(e) => setRange(filters.start ?? meta?.data_start ?? "", e.target.value)} />
        </>
      )}
      {dims.map((d) => (
        <MultiSelect key={d} label={d[0].toUpperCase() + d.slice(1)} options={meta?.dimensions[d] ?? []} value={filters[d]}
                     onChange={(v) => setDim(d, v)} />
      ))}
      {anyDim && <button className="text-sm text-accent hover:underline" onClick={clear}>Reset filters</button>}
    </div>
  );
}
