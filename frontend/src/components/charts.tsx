import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, ComposedChart, ErrorBar, Line, LineChart, ReferenceLine,
  ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis,
} from "recharts";
import type { ReactNode } from "react";
import { fmt } from "../api";
import { INK, SERIES, axisProps, seqColor, seqInk } from "../theme";
import { Legend } from "./ui";

export interface SeriesDef { key: string; label: string; color?: string }
type Fmt = (v: number) => string;

/** Tooltip: values lead (strong), series names follow; keyed by a short line in the series colour. */
function Tip({ active, payload, label, format, labelFormat }: any & { format: Fmt; labelFormat?: (l: any) => string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-control border border-hair bg-raised px-3 py-2 text-xs shadow-pop">
      <p className="mb-1 text-ink2">{labelFormat ? labelFormat(label) : label}</p>
      {payload.filter((p: any) => p.value != null).map((p: any) => (
        <p key={p.dataKey} className="flex items-center gap-2">
          <span className="h-0.5 w-3 rounded" style={{ background: p.color ?? p.fill ?? p.stroke }} />
          <span className="font-semibold text-ink tabular">{format(p.value)}</span>
          <span className="text-ink2">{p.name}</span>
        </p>
      ))}
    </div>
  );
}

const grid = <CartesianGrid stroke={INK.grid} vertical={false} />;

export function TimeLines({ data, x = "date", series, format = fmt.compact as Fmt, height = 240, area = false, yDomain }:
  { data: any[]; x?: string; series: SeriesDef[]; format?: Fmt; height?: number; area?: boolean; yDomain?: [number | string, number | string] }) {
  const s = series.map((d, i) => ({ ...d, color: d.color ?? SERIES[i] }));
  const Chart: any = area ? AreaChart : LineChart;
  return (
    <div>
      {s.length > 1 && <Legend items={s.map((d) => ({ label: d.label, color: d.color, kind: area ? "rect" : "line" }))} />}
      <ResponsiveContainer width="100%" height={height}>
        <Chart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          {grid}
          <XAxis dataKey={x} {...axisProps} tickFormatter={(v: string) => (typeof v === "string" && v.length >= 10 ? fmt.date(v) : v)} minTickGap={24} />
          <YAxis {...axisProps} axisLine={false} tickFormatter={format} width={56} domain={yDomain ?? [0, "auto"]} />
          <Tooltip content={<Tip format={format} labelFormat={(l: string) => (typeof l === "string" && l.length >= 10 ? fmt.date(l) : l)} />}
                   cursor={{ stroke: INK.axis, strokeWidth: 1 }} />
          {s.map((d) => area ? (
            <Area key={d.key} type="monotone" dataKey={d.key} name={d.label} stroke={d.color} fill={d.color} fillOpacity={0.1}
                  strokeWidth={2} dot={false} activeDot={{ r: 4, stroke: INK.surface, strokeWidth: 2 }} isAnimationActive={false} />
          ) : (
            <Line key={d.key} type="monotone" dataKey={d.key} name={d.label} stroke={d.color} strokeWidth={2} dot={false}
                  activeDot={{ r: 4, stroke: INK.surface, strokeWidth: 2 }} isAnimationActive={false} connectNulls />
          ))}
        </Chart>
      </ResponsiveContainer>
    </div>
  );
}

export function Bars({ data, x, series, format = fmt.compact as Fmt, height = 240, layout = "vertical-bars", stacked = false,
                       colors, xFormat }:
  { data: any[]; x: string; series: SeriesDef[]; format?: Fmt; height?: number; layout?: "vertical-bars" | "horizontal";
    stacked?: boolean; colors?: (row: any, i: number) => string; xFormat?: (v: any) => string }) {
  const s = series.map((d, i) => ({ ...d, color: d.color ?? SERIES[i] }));
  const horizontal = layout === "horizontal";
  // A surface-coloured gap between stacked segments helps only when bars are wide; on dense daily series
  // (1–2 px bars) the outline would cover the fill entirely.
  const gap = stacked && data.length <= 60;
  return (
    <div>
      {s.length > 1 && <Legend items={s.map((d) => ({ label: d.label, color: d.color }))} />}
      <ResponsiveContainer width="100%" height={height}>
        <BarChart data={data} layout={horizontal ? "vertical" : "horizontal"} margin={{ top: 8, right: 24, bottom: 0, left: 0 }}
                  barCategoryGap={data.length > 60 ? "10%" : "25%"} barGap={2}>
          <CartesianGrid stroke={INK.grid} vertical={horizontal} horizontal={!horizontal} />
          {horizontal ? (
            <>
              <XAxis type="number" {...axisProps} tickFormatter={format} />
              <YAxis type="category" dataKey={x} {...axisProps} width={130} tickFormatter={xFormat ?? ((v: string) => String(v).replace(/_/g, " "))} />
            </>
          ) : (
            <>
              <XAxis dataKey={x} {...axisProps} tickFormatter={xFormat ?? ((v: any) => (typeof v === "string" && v.length >= 10 ? fmt.date(v) : String(v).replace(/_/g, " ")))} minTickGap={8} />
              <YAxis {...axisProps} axisLine={false} tickFormatter={format} width={56} />
            </>
          )}
          <Tooltip content={<Tip format={format} labelFormat={xFormat} />} cursor={{ fill: "rgba(0,0,0,0.04)" }} />
          {s.map((d, si) => (
            <Bar key={d.key} dataKey={d.key} name={d.label} fill={d.color} stackId={stacked ? "a" : undefined} maxBarSize={24}
                 stroke={gap ? INK.surface : undefined} strokeWidth={gap ? 1 : 0}
                 radius={stacked && si < s.length - 1 ? 0 : horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]} isAnimationActive={false}>
              {colors && data.map((row, i) => <Cell key={i} fill={colors(row, i)} />)}
            </Bar>
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

/** Point estimates with confidence intervals around a zero reference line (forest plot). */
export function Forest({ data, format = fmt.signedPct as Fmt, height }:
  { data: { label: string; value: number; lo: number; hi: number; significant?: boolean }[]; format?: Fmt; height?: number }) {
  const rows = data.map((d) => ({ ...d, err: [d.value - d.lo, d.hi - d.value] }));
  return (
    <ResponsiveContainer width="100%" height={height ?? Math.max(120, 44 * rows.length + 40)}>
      <ComposedChart data={rows} layout="vertical" margin={{ top: 8, right: 32, bottom: 0, left: 8 }}>
        <CartesianGrid stroke={INK.grid} horizontal={false} />
        <XAxis type="number" {...axisProps} tickFormatter={format} domain={["auto", "auto"]} />
        <YAxis type="category" dataKey="label" {...axisProps} width={220} interval={0} />
        <ReferenceLine x={0} stroke={INK.secondary} />
        <Tooltip content={({ active, payload }: any) => active && payload?.length ? (
          <div className="rounded-control border border-hair bg-raised px-3 py-2 text-xs shadow-pop">
            <p className="font-semibold text-ink">{format(payload[0].payload.value)}</p>
            <p className="text-ink2">95% CI {format(payload[0].payload.lo)} to {format(payload[0].payload.hi)}</p>
            <p className="text-ink2">{payload[0].payload.label}</p>
          </div>) : null} />
        <Scatter dataKey="value" fill={SERIES[0]} isAnimationActive={false}
                 shape={(p: any) => <circle cx={p.cx} cy={p.cy} r={5} fill={p.payload.significant ? SERIES[0] : INK.surface} stroke={SERIES[0]} strokeWidth={2} />}>
          <ErrorBar dataKey="err" direction="x" width={6} stroke={SERIES[0]} strokeWidth={2} />
        </Scatter>
      </ComposedChart>
    </ResponsiveContainer>
  );
}

export function CiLine({ data, height = 220, format = fmt.signedPct as Fmt }: { data: any[]; height?: number; format?: Fmt }) {
  // Estimate with a shaded 95% band: band is drawn as a range area [ci_low, ci_high].
  const rows = data.map((d) => ({ ...d, band: [d.ci_low, d.ci_high] }));
  return (
    <ResponsiveContainer width="100%" height={height}>
      <ComposedChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
        {grid}
        <XAxis dataKey="date" {...axisProps} tickFormatter={(v) => fmt.date(v)} minTickGap={24} />
        <YAxis {...axisProps} axisLine={false} tickFormatter={format} width={60} />
        <ReferenceLine y={0} stroke={INK.secondary} />
        <Tooltip content={({ active, payload, label }: any) => active && payload?.length ? (
          <div className="rounded-control border border-hair bg-raised px-3 py-2 text-xs shadow-pop">
            <p className="text-ink2">{fmt.date(label)} · n = {fmt.int(payload[0].payload.n)}</p>
            <p className="font-semibold text-ink">{format(payload[0].payload.difference)}</p>
            <p className="text-ink2">95% CI {format(payload[0].payload.ci_low)} to {format(payload[0].payload.ci_high)}</p>
          </div>) : null} />
        <Area dataKey="band" stroke="none" fill={SERIES[0]} fillOpacity={0.1} isAnimationActive={false} />
        <Line dataKey="difference" stroke={SERIES[0]} strokeWidth={2} dot={false} isAnimationActive={false} />
      </ComposedChart>
    </ResponsiveContainer>
  );
}

export function Heat({ rows, cols, cell, rowLabel, colLabel }:
  { rows: any[]; cols: number[]; cell: (row: any, c: number) => { v: number | null; text: string; title: string };
    rowLabel: (r: any) => ReactNode; colLabel: (c: number) => string }) {
  return (
    <div className="overflow-auto">
      <table className="text-xs tabular" role="grid">
        <thead>
          <tr>
            <th className="sticky left-0 bg-surface px-2 py-1 text-left font-medium text-ink2">Cohort</th>
            {cols.map((c) => <th key={c} className="px-1 py-1 font-medium text-ink2">{colLabel(c)}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              <td className="sticky left-0 whitespace-nowrap bg-surface px-2 py-0.5 text-ink">{rowLabel(r)}</td>
              {cols.map((c) => {
                const { v, text, title } = cell(r, c);
                const t = v == null ? 0 : Math.sqrt(v);
                return (
                  <td key={c} title={title} className="p-[1px]">
                    <div className="flex h-7 min-w-[46px] items-center justify-center rounded-[3px]"
                         style={{ background: v == null ? "transparent" : seqColor(t), color: seqInk(t),
                                  border: v == null ? `1px dashed ${INK.grid}` : "none" }}>
                      {text}
                    </div>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
