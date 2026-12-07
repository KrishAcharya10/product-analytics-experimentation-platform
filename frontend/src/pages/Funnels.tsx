import { useMemo, useState } from "react";
import { fmt, useApi } from "../api";
import { Card, DataTable, ErrorBox, Legend, Loading, Note, PageHeader } from "../components/ui";
import { FilterBar, useFilters } from "../filters";
import { MUTED, SERIES, colorFor } from "../theme";

interface Step { event_name: string; label: string; property_filter?: Record<string, string> | null }

const PRESETS: Record<string, Step[]> = {
  "Purchase (signup → purchase)": [
    { event_name: "user_signed_up", label: "Sign up" }, { event_name: "product_viewed", label: "Product view" },
    { event_name: "add_to_cart", label: "Add to cart" }, { event_name: "checkout_started", label: "Checkout" },
    { event_name: "purchase_completed", label: "Purchase" }],
  "Registration (landing → signup)": [
    { event_name: "page_viewed", label: "Landing page", property_filter: { page_type: "landing" } },
    { event_name: "user_signed_up", label: "Sign up" }, { event_name: "product_viewed", label: "First product view" }],
  "Search to purchase": [
    { event_name: "search_performed", label: "Search" }, { event_name: "product_viewed", label: "Product view" },
    { event_name: "add_to_cart", label: "Add to cart" }, { event_name: "purchase_completed", label: "Purchase" }],
  "Membership": [
    { event_name: "user_signed_up", label: "Sign up" }, { event_name: "page_viewed", label: "Pricing page", property_filter: { page_type: "pricing" } },
    { event_name: "subscription_started", label: "Subscribe" }],
};

function FunnelBars({ steps, compare }: { steps: any[]; compare?: any[] }) {
  const max = steps[0]?.users || 1;
  return (
    <div className="space-y-2">
      {compare && <Legend items={[{ label: "Selected period", color: SERIES[0] }, { label: "Previous period", color: MUTED }]} />}
      {steps.map((s, i) => (
        <div key={i} className="grid grid-cols-[140px_1fr_170px] items-center gap-3 text-sm">
          <div className="truncate text-ink" title={s.event_name}>{i + 1}. {s.label}</div>
          <div className="space-y-0.5">
            <div className="h-5 rounded-r-[4px]" style={{ width: `${(s.users / max) * 100}%`, background: SERIES[0], minWidth: 2 }}
                 title={`${fmt.int(s.users)} users`} />
            {compare && <div className="h-2 rounded-r-[3px]" style={{ width: `${(compare[i].users / (compare[0].users || 1)) * 100}%`, background: MUTED, minWidth: 2 }}
                             title={`Previous: ${fmt.int(compare[i].users)} (${fmt.pct(compare[i].conversion_from_start)})`} />}
          </div>
          <div className="tabular text-xs">
            <span className="font-semibold text-ink">{fmt.int(s.users)}</span>
            <span className="text-ink2"> · {fmt.pct(s.conversion_from_start)} of start</span>
            {i > 0 && <div className="text-ink2">{fmt.pct(s.conversion_from_previous)} step · median {fmt.dur(s.median_time_from_previous_s)}</div>}
          </div>
        </div>
      ))}
    </div>
  );
}

export default function Funnels() {
  const { filters, meta } = useFilters();
  const [preset, setPreset] = useState(Object.keys(PRESETS)[0]);
  const [steps, setSteps] = useState<Step[]>(PRESETS[preset]);
  const [windowDays, setWindowDays] = useState(7);
  const [breakdown, setBreakdown] = useState<string>("");
  const [compare, setCompare] = useState(true);
  const body = useMemo(() => filters.start ? {
    steps: steps.map((s) => ({ event_name: s.event_name, label: s.label, property_filter: s.property_filter ?? null })),
    window_days: windowDays, breakdown: breakdown || null, compare_previous: compare,
    filters: { ...filters },
  } : undefined, [steps, windowDays, breakdown, compare, filters]);
  const { data, error, loading, reload } = useApi(body ? "/v1/analytics/funnel" : null, body);
  const cur = data?.current;
  const groups: string[] = cur?.breakdown?.map((b: any) => b.group) ?? [];

  return (
    <>
      <PageHeader title="Conversion funnels"
                  description="Ordered funnels: an actor enters at their first step-1 event in the date range; each later step must happen after the previous one and within the conversion window of entry.">
        <FilterBar />
      </PageHeader>
      <div className="grid gap-4 xl:grid-cols-[340px_1fr]">
        <Card title="Funnel definition">
          <div className="space-y-3 text-sm">
            <label className="block"><span className="label">Template</span>
              <select className="input mt-1 w-full" value={preset} onChange={(e) => { setPreset(e.target.value); setSteps(PRESETS[e.target.value]); }}>
                {Object.keys(PRESETS).map((p) => <option key={p}>{p}</option>)}
              </select>
            </label>
            <div className="space-y-1.5">
              <span className="label">Steps</span>
              {steps.map((s, i) => (
                <div key={i} className="flex items-center gap-1.5">
                  <span className="w-4 text-xs text-ink2">{i + 1}</span>
                  <select className="input flex-1" value={s.event_name} aria-label={`Step ${i + 1} event`}
                          onChange={(e) => setSteps(steps.map((x, j) => j === i ? { event_name: e.target.value, label: e.target.value.replace(/_/g, " ") } : x))}>
                    {(meta?.event_names ?? [s.event_name]).filter((n) => n !== "experiment_exposure").map((n) => <option key={n}>{n}</option>)}
                  </select>
                  {s.property_filter && <span className="text-[10px] text-ink2" title={JSON.stringify(s.property_filter)}>filtered</span>}
                  <button className="text-ink2 hover:text-critical disabled:opacity-30" disabled={steps.length <= 2} aria-label="Remove step"
                          onClick={() => setSteps(steps.filter((_, j) => j !== i))}>✕</button>
                </div>
              ))}
              {steps.length < 10 && <button className="text-xs text-accent hover:underline"
                onClick={() => setSteps([...steps, { event_name: "purchase_completed", label: "purchase completed" }])}>+ Add step</button>}
            </div>
            <label className="block"><span className="label">Conversion window (days from entry)</span>
              <input type="number" min={1} max={90} className="input mt-1 w-full" value={windowDays} onChange={(e) => setWindowDays(Number(e.target.value) || 1)} />
            </label>
            <label className="block"><span className="label">Breakdown</span>
              <select className="input mt-1 w-full" value={breakdown} onChange={(e) => setBreakdown(e.target.value)}>
                <option value="">None</option>
                <option value="channel">Acquisition channel (first touch)</option>
                <option value="campaign">Campaign (first touch)</option>
                <option value="segment">Customer segment</option>
                <option value="device">Signup device</option>
                <option value="entry_device">Device of entry event</option>
                <option value="region">Region</option>
              </select>
            </label>
            <label className="flex items-center gap-2"><input type="checkbox" checked={compare} onChange={(e) => setCompare(e.target.checked)} /> Compare with previous period</label>
          </div>
        </Card>
        <div className="space-y-4">
          {error && <ErrorBox error={error} onRetry={reload} />}
          {!data && !error && <Loading />}
          {cur && (
            <>
              <Card title={`Funnel · ${fmt.pct(cur.overall_conversion)} overall conversion`} loading={loading}
                    subtitle={`${cur.start} → ${cur.end} · ${fmt.int(cur.entered)} entered · window ${windowDays} days`}
                    rows={cur.steps}>
                <FunnelBars steps={cur.steps} compare={data.previous?.steps} />
                {data.window_truncated && <div className="mt-3"><Note tone="warn">The conversion window of late entrants extends past the end of the data, so recent conversion is understated.</Note></div>}
                {data.previous && <p className="mt-3 text-xs text-ink2">Previous period ({data.previous.start} → {data.previous.end}): {fmt.pct(data.previous.overall_conversion)} overall conversion from {fmt.int(data.previous.entered)} entrants.</p>}
              </Card>
              <Card title="Drop-off by step" rows={cur.steps.slice(1).map((s: any) => ({ step: s.label, dropped: s.drop_off, drop_off_rate: s.drop_off_rate,
                     median_time_s: s.median_time_from_previous_s, p90_time_s: s.p90_time_from_previous_s }))}>
                <DataTable rows={cur.steps.slice(1).map((s: any) => ({ step: s.label, users_dropped: s.drop_off, drop_off_rate: s.drop_off_rate,
                                                                       median_time: fmt.dur(s.median_time_from_previous_s), p90_time: fmt.dur(s.p90_time_from_previous_s) }))} />
              </Card>
              {cur.breakdown && (
                <Card title={`Conversion by ${breakdown.replace("_", " ")}`} subtitle="Share of entrants reaching each step"
                      rows={cur.breakdown.map((b: any) => ({ group: b.group, entered: b.entered, converted: b.converted, overall_conversion: b.overall_conversion }))}>
                  <Legend items={groups.slice(0, 8).map((g) => ({ label: g, color: colorFor(g, groups) }))} />
                  <table className="w-full text-sm tabular">
                    <thead><tr><th className="py-1 text-left text-xs font-medium text-ink2">Group</th><th className="text-right text-xs font-medium text-ink2">Entered</th>
                      {steps.slice(1).map((s, i) => <th key={i} className="text-right text-xs font-medium text-ink2">{s.label}</th>)}</tr></thead>
                    <tbody>
                      {cur.breakdown.map((b: any) => (
                        <tr key={b.group} className="border-t border-hair">
                          <td className="py-1"><span className="mr-1.5 inline-block h-2.5 w-2.5 rounded-sm" style={{ background: colorFor(b.group, groups) }} />{b.group.replace(/_/g, " ")}</td>
                          <td className="text-right">{fmt.int(b.entered)}</td>
                          {b.steps.slice(1).map((s: any, i: number) => <td key={i} className="text-right">{fmt.pct(s.conversion_from_start)}</td>)}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </Card>
              )}
            </>
          )}
        </div>
      </div>
    </>
  );
}
