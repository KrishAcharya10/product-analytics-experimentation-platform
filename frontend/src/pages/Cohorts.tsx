import { useMemo, useState } from "react";
import { fmt, useApi } from "../api";
import { Heat, TimeLines } from "../components/charts";
import { Card, ErrorBox, Loading, Note, PageHeader } from "../components/ui";
import { FilterBar, useFilters } from "../filters";

export default function Cohorts() {
  const { filters, meta } = useFilters();
  const [granularity, setGranularity] = useState<"day" | "week" | "month">("week");
  const [periods, setPeriods] = useState(12);
  const [mode, setMode] = useState<"classic" | "unbounded">("classic");
  const [cohortType, setCohortType] = useState<"acquisition" | "first_event">("acquisition");
  const [anchor, setAnchor] = useState("purchase_completed");
  const [ret, setRet] = useState("");
  const body = useMemo(() => filters.start ? {
    cohort_type: cohortType, anchor_event: cohortType === "first_event" ? anchor : null, return_event: ret || null,
    granularity, periods, mode, filters: { ...filters },
  } : undefined, [filters, granularity, periods, mode, cohortType, anchor, ret]);
  const { data, error, loading, reload } = useApi(body ? "/v1/analytics/cohorts" : null, body);
  const unit = granularity === "day" ? "D" : granularity === "week" ? "W" : "M";
  const cols = Array.from({ length: periods + 1 }, (_, i) => i);
  const flat = data?.cohorts.flatMap((c: any) => c.periods.map((p: any) => ({ cohort: c.cohort, size: c.size, period: p.period, retained: p.retained, rate: p.rate })));
  const events = (meta?.event_names ?? []).filter((e) => e !== "experiment_exposure");

  return (
    <>
      <PageHeader title="Cohort retention" description="Follow fixed groups of users over their own lifetime. Period k is measured from each user's own anchor date.">
        <FilterBar />
      </PageHeader>
      <div className="mb-4 flex flex-wrap items-end gap-3 text-sm">
        <label><span className="label block">Cohort by</span>
          <select className="input" value={cohortType} onChange={(e) => setCohortType(e.target.value as any)}>
            <option value="acquisition">Signup (acquisition)</option><option value="first_event">First occurrence of event</option>
          </select></label>
        {cohortType === "first_event" && <label><span className="label block">Anchor event</span>
          <select className="input" value={anchor} onChange={(e) => setAnchor(e.target.value)}>{events.map((e) => <option key={e}>{e}</option>)}</select></label>}
        <label><span className="label block">Returning means</span>
          <select className="input" value={ret} onChange={(e) => setRet(e.target.value)}>
            <option value="">Any activity</option>{events.map((e) => <option key={e} value={e}>{e}</option>)}
          </select></label>
        <label><span className="label block">Granularity</span>
          <select className="input" value={granularity} onChange={(e) => setGranularity(e.target.value as any)}>
            <option value="day">Day</option><option value="week">Week (7 days)</option><option value="month">Month (30 days)</option>
          </select></label>
        <label><span className="label block">Periods</span>
          <input type="number" className="input w-20" min={1} max={60} value={periods} onChange={(e) => setPeriods(Math.max(1, Math.min(60, Number(e.target.value) || 1)))} /></label>
        <label><span className="label block">Retention type</span>
          <select className="input" value={mode} onChange={(e) => setMode(e.target.value as any)}>
            <option value="classic">Classic (active in period k)</option><option value="unbounded">Unbounded (active in k or later)</option>
          </select></label>
      </div>
      <div className="mb-4"><Note>Cohort retention ≠ active users. Empty dashed cells are periods that have not fully elapsed for every member of the cohort; they are excluded rather than shown as low retention.</Note></div>
      {error && <ErrorBox error={error} onRetry={reload} />}
      {!data && !error && <Loading />}
      {data && (
        <div className={`space-y-4 ${loading ? "opacity-60" : ""}`}>
          <Card title="Retention curve" subtitle="Cohort-size-weighted average over cohorts that completed each period" rows={data.curve}>
            <TimeLines data={data.curve.map((c: any) => ({ ...c, period: `${unit}${c.period}` }))} x="period"
                       series={[{ key: "rate", label: "Retention" }]} format={(v) => fmt.pct(v, 0)} yDomain={[0, 1]} />
          </Card>
          <Card title="Cohort table" subtitle={`${data.cohorts.length} cohorts · ${data.definition.return_event}`} rows={flat} csvName="cohort_retention">
            <Heat rows={data.cohorts} cols={cols} colLabel={(c) => `${unit}${c}`}
                  rowLabel={(r) => <span>{r.cohort} <span className="text-ink2">({fmt.int(r.size)})</span></span>}
                  cell={(r, c) => {
                    const p = r.periods[c];
                    return { v: p?.rate ?? null, text: p?.rate == null ? "" : fmt.pct(p.rate, 0),
                             title: p?.rate == null ? "Incomplete period" : `${fmt.int(p.retained)} of ${fmt.int(r.size)} users (${fmt.pct(p.rate)})` };
                  }} />
          </Card>
        </div>
      )}
    </>
  );
}
