import { useState, type ReactNode } from "react";
import { fmt } from "../api";
import { STATUS } from "../theme";

export type Row = Record<string, unknown>;

export function toCsv(rows: Row[]): string {
  if (!rows.length) return "";
  const cols = Array.from(rows.reduce((s, r) => { Object.keys(r).forEach((k) => s.add(k)); return s; }, new Set<string>()));
  const esc = (v: unknown) => {
    if (v == null) return "";
    const s = typeof v === "object" ? JSON.stringify(v) : String(v);
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [cols.join(","), ...rows.map((r) => cols.map((c) => esc(r[c])).join(","))].join("\n");
}

export function downloadCsv(name: string, rows: Row[]) {
  const blob = new Blob([toCsv(rows)], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${name.replace(/[^a-z0-9]+/gi, "_").toLowerCase()}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

export function DataTable({ rows, max = 200 }: { rows: Row[]; max?: number }) {
  if (!rows.length) return <Empty>No rows</Empty>;
  const cols = Object.keys(rows[0]).filter((c) => typeof rows[0][c] !== "object" || rows[0][c] === null);
  const cell = (v: unknown) => (typeof v === "number" ? (Number.isInteger(v) ? fmt.int(v) : fmt.num(v, Math.abs(v) < 1 ? 4 : 2)) : v == null ? "—" : String(v));
  return (
    <div className="max-h-96 overflow-auto">
      <table className="w-full text-sm tabular">
        <thead className="sticky top-0 bg-surface">
          <tr>{cols.map((c) => <th key={c} className="border-b border-hair px-2 py-1.5 text-left text-xs font-medium text-ink2">{c.replace(/_/g, " ")}</th>)}</tr>
        </thead>
        <tbody>
          {rows.slice(0, max).map((r, i) => (
            <tr key={i} className="hover:bg-raised">
              {cols.map((c) => <td key={c} className={`border-b border-hair/60 px-2 py-1 ${typeof r[c] === "number" ? "text-right" : ""}`}>{cell(r[c])}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > max && <p className="px-2 py-1 text-xs text-ink2">Showing {max} of {rows.length} rows — export CSV for all.</p>}
    </div>
  );
}

/** A chart card. Every card with data offers a table view and CSV export of exactly the rows it plots. */
export function Card({ title, subtitle, rows, children, actions, className = "", loading = false, csvName }:
  { title: string; subtitle?: ReactNode; rows?: Row[]; children: ReactNode; actions?: ReactNode; className?: string;
    loading?: boolean; csvName?: string }) {
  const [table, setTable] = useState(false);
  return (
    <section className={`rounded-panel border border-hair bg-surface p-5 shadow-panel ${className}`}>
      <header className="mb-4 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-base font-semibold leading-snug text-ink">{title}</h2>
          {subtitle && <p className="mt-0.5 text-xs leading-relaxed text-ink2">{subtitle}</p>}
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          {actions}
          {rows && rows.length > 0 && (
            <div className="flex items-center rounded-control border border-hair p-0.5 text-xs">
              <button className={`rounded-[6px] px-2 py-0.5 transition-colors ${table ? "text-ink2 hover:text-ink" : "bg-raised font-medium text-ink"}`}
                      onClick={() => setTable(false)} aria-pressed={!table}>Chart</button>
              <button className={`rounded-[6px] px-2 py-0.5 transition-colors ${table ? "bg-raised font-medium text-ink" : "text-ink2 hover:text-ink"}`}
                      onClick={() => setTable(true)} aria-pressed={table}>Table</button>
              <span className="mx-0.5 h-3.5 w-px bg-hair" aria-hidden />
              <button className="rounded-[6px] px-2 py-0.5 text-ink2 transition-colors hover:text-accent"
                      onClick={() => downloadCsv(csvName ?? title, rows)} title="Download these rows as CSV">CSV</button>
            </div>
          )}
        </div>
      </header>
      <div className={`transition-opacity ${loading ? "opacity-50" : ""}`}>{table && rows ? <DataTable rows={rows} /> : children}</div>
    </section>
  );
}

/** Minimal trend line for a headline number. Shape only, no axes; the chart cards carry the detail. */
function Spark({ values, color = "#ff7a2e" }: { values: number[]; color?: string }) {
  const v = values.filter((x) => x != null && Number.isFinite(x));
  if (v.length < 2) return null;
  const w = 120, h = 32, lo = Math.min(...v), hi = Math.max(...v), span = hi - lo || 1;
  const pts = v.map((y, i) => [(i / (v.length - 1)) * w, h - 3 - ((y - lo) / span) * (h - 6)]);
  const d = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const [ex, ey] = pts[pts.length - 1];
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="h-8 w-full overflow-visible" preserveAspectRatio="none" aria-hidden>
      <path d={`${d} L${w},${h} L0,${h} Z`} fill={color} opacity={0.12} />
      <path d={d} fill="none" stroke={color} strokeWidth={1.75} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
      <circle cx={ex} cy={ey} r={2.5} fill={color} stroke="#1c1c1c" strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

export function Kpi({ label, value, change, invert = false, hint, trend }:
  { label: string; value: string; change?: number | null; invert?: boolean; hint?: string; trend?: number[] }) {
  const good = change == null ? null : invert ? change < 0 : change > 0;
  return (
    <div className="flex flex-col rounded-panel border border-hair bg-surface px-5 py-4" title={hint}>
      <p className="text-[13px] text-ink2">{label}</p>
      <p className="mt-2 text-[30px] font-semibold leading-none tracking-tight text-ink">{value}</p>
      {change != null && (
        <p className="mt-2 flex items-center gap-1.5 text-xs tabular">
          <span className={`inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 font-medium ${good ? "bg-good/10 text-goodText" : "bg-critical/10 text-critical"}`}>
            <span aria-hidden className="text-[9px]">{change > 0 ? "▲" : change < 0 ? "▼" : "•"}</span>{fmt.signedPct(change)}
          </span>
          <span className="text-ink2">vs previous period</span>
        </p>
      )}
      {trend && <div className="mt-3"><Spark values={trend} /></div>}
    </div>
  );
}

const STATUS_STYLE: Record<string, { color: string; icon: string; label: string }> = {
  pass: { color: STATUS.good, icon: "✓", label: "Pass" },
  warn: { color: STATUS.warning, icon: "!", label: "Warning" },
  fail: { color: STATUS.critical, icon: "✕", label: "Fail" },
  critical: { color: STATUS.critical, icon: "✕", label: "Critical" },
  high: { color: STATUS.serious, icon: "!", label: "High" },
  medium: { color: STATUS.warning, icon: "!", label: "Medium" },
  info: { color: "#9c9c9c", icon: "i", label: "Info" },
};

/** Status always ships as icon + label, never colour alone. */
export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const s = STATUS_STYLE[status] ?? STATUS_STYLE.info;
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-hair bg-surface px-2 py-0.5 text-xs font-medium text-ink">
      <span className="flex h-4 w-4 items-center justify-center rounded-full text-[10px] font-bold text-white" style={{ background: s.color }} aria-hidden>{s.icon}</span>
      {label ?? s.label}
    </span>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="flex h-40 items-center justify-center text-sm text-ink2">{children}</div>;
}

export function ErrorBox({ error, onRetry }: { error: string; onRetry?: () => void }) {
  return (
    <div className="rounded-md border border-critical/30 bg-critical/5 p-3 text-sm text-ink">
      <StatusBadge status="fail" label="Error" /> <span className="ml-2">{error}</span>
      {onRetry && <button className="ml-3 text-accent hover:underline" onClick={onRetry}>Retry</button>}
    </div>
  );
}

export function Loading() {
  return <Empty><span className="animate-pulse">Loading…</span></Empty>;
}

export function PageHeader({ title, description, children }: { title: string; description?: ReactNode; children?: ReactNode }) {
  return (
    <div className="mb-8 space-y-5">
      <div>
        <h1 className="text-[34px] font-semibold leading-[1.1] text-ink sm:text-[42px]">{title}</h1>
        {description && <p className="mt-3 max-w-[68ch] text-sm leading-relaxed text-ink2">{description}</p>}
      </div>
      {children}
    </div>
  );
}

export function Note({ children, tone = "info" }: { children: ReactNode; tone?: "info" | "warn" }) {
  return (
    <div className={`rounded-control border-l-[3px] px-3.5 py-2.5 text-xs leading-relaxed ${tone === "warn" ? "border-warning bg-warning/10" : "border-accent bg-accent-wash"} text-ink`}>
      {children}
    </div>
  );
}

export function Legend({ items }: { items: { label: string; color: string; kind?: "line" | "rect" }[] }) {
  return (
    <div className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink2">
      {items.map((i) => (
        <span key={i.label} className="inline-flex items-center gap-1.5">
          {i.kind === "line" ? <span className="h-0.5 w-3.5 rounded" style={{ background: i.color }} /> :
            <span className="h-2.5 w-2.5 rounded-sm" style={{ background: i.color }} />}
          {i.label.replace(/_/g, " ")}
        </span>
      ))}
    </div>
  );
}
