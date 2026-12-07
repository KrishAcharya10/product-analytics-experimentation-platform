import { fmt, qs, useApi } from "../api";
import { Bars, TimeLines } from "../components/charts";
import { Card, ErrorBox, Kpi, Loading, PageHeader } from "../components/ui";
import { FilterBar, useFilters } from "../filters";

const KPI_DEF: Record<string, { label: string; f: (v: number) => string; invert?: boolean; hint: string }> = {
  active_users: { label: "Active users", f: fmt.int, hint: "Distinct identified users with ≥1 user event in the period" },
  new_users: { label: "New signups", f: fmt.int, hint: "Users whose signup date falls in the period" },
  revenue: { label: "Revenue", f: (v) => fmt.usd(v), hint: "Sum of order revenue (USD), deduplicated by order_id" },
  orders: { label: "Orders", f: fmt.int, hint: "Distinct orders" },
  buyer_conversion: { label: "Buyer conversion", f: (v) => fmt.pct(v), hint: "Buyers / active users" },
  arpu: { label: "ARPU", f: (v) => fmt.usd(v, 2), hint: "Revenue / active users" },
  aov: { label: "Average order value", f: (v) => fmt.usd(v, 2), hint: "Revenue / orders" },
  mrr: { label: "MRR (period end)", f: (v) => fmt.usd(v), hint: "Monthly-normalised price of memberships active at period end" },
};

// Daily series available for an inline trend under the headline number.
const TREND = ["active_users", "new_users", "revenue", "orders"];

export default function Overview() {
  const { filters } = useFilters();
  const { data, error, loading, reload } = useApi(filters.start ? `/v1/analytics/overview${qs(filters)}` : null);
  return (
    <>
      <PageHeader title="Executive overview"
                  description="Headline KPIs for the selected period compared with the preceding period of equal length. Every number is computed from the analytical tables built by the pipeline.">
        <FilterBar />
      </PageHeader>
      {error && <ErrorBox error={error} onRetry={reload} />}
      {!data && !error && <Loading />}
      {data && (
        <div className={`space-y-4 ${loading ? "opacity-60" : ""}`}>
          <p className="text-xs text-ink2">
            Showing {data.start} to {data.end}, compared with {data.previous_start} to {data.previous_end}
          </p>
          <div className="kpi-strip grid grid-cols-2 lg:grid-cols-4">
            {Object.entries(KPI_DEF).map(([k, d]) => {
              const kpi = data.kpis.find((x: any) => x.key === k);
              const trend = TREND.includes(k) ? data.daily.map((r: any) => r[k]) : undefined;
              return <Kpi key={k} label={d.label} value={kpi ? d.f(kpi.current) : "—"} change={kpi?.change} hint={d.hint} trend={trend} />;
            })}
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Daily active users" subtitle="Identified users with any activity that day" rows={data.daily}>
              <TimeLines data={data.daily} series={[{ key: "active_users", label: "Active users" }]} />
            </Card>
            <Card title="Daily revenue (USD)" rows={data.daily}>
              <TimeLines data={data.daily} series={[{ key: "revenue", label: "Revenue", color: "#00a888" }]} format={(v) => fmt.usd(v)} area />
            </Card>
            <Card title="New signups per day" rows={data.daily}>
              <Bars data={data.daily} x="date" series={[{ key: "new_users", label: "New signups", color: "#338ced" }]} />
            </Card>
            <Card title="Revenue by acquisition channel" subtitle="First-touch attribution; revenue in the period" rows={data.channels}>
              <Bars data={data.channels} x="channel" layout="horizontal" series={[{ key: "revenue", label: "Revenue" }]} format={(v) => fmt.usd(v)} />
            </Card>
          </div>
        </div>
      )}
    </>
  );
}
