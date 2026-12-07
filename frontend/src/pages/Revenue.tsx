import { useState } from "react";
import { fmt, qs, useApi } from "../api";
import { Bars, TimeLines } from "../components/charts";
import { Card, DataTable, ErrorBox, Kpi, Loading, Note, PageHeader } from "../components/ui";
import { FilterBar, useFilters } from "../filters";
import { colorFor } from "../theme";

export default function Revenue() {
  const { filters } = useFilters();
  const [dim, setDim] = useState<"channel" | "segment" | "device" | "region">("channel");
  const r = useApi(filters.start ? `/v1/analytics/revenue${qs(filters)}` : null);
  const c = useApi(filters.start ? `/v1/analytics/campaigns${qs({ ...filters, start: undefined })}` : null);
  const d = r.data;
  const channels: string[] = d?.ltv.by_channel.map((x: any) => x.channel).sort() ?? [];
  const ltvRows = d ? d.ltv.by_channel[0]?.curve.map((_: any, i: number) => ({
    days: d.ltv.by_channel[0].curve[i].days,
    ...Object.fromEntries(d.ltv.by_channel.map((ch: any) => [ch.channel, ch.curve[i]?.cumulative_revenue_per_user])),
  })) : [];

  return (
    <>
      <PageHeader title="Revenue analytics" description="All revenue is in USD at fixed FX rates, deduplicated by order_id. Definitions are in docs/METRIC_DEFINITIONS.md.">
        <FilterBar />
      </PageHeader>
      {r.error && <ErrorBox error={r.error} onRetry={r.reload} />}
      {!d && !r.error && <Loading />}
      {d && (
        <div className={`space-y-4 ${r.loading ? "opacity-60" : ""}`}>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <Kpi label="Revenue" value={fmt.usd(d.totals.revenue)} />
            <Kpi label="Orders" value={fmt.int(d.totals.orders)} />
            <Kpi label="AOV (revenue / orders)" value={fmt.usd(d.totals.aov, 2)} />
            <Kpi label="ARPU (revenue / active users)" value={fmt.usd(d.totals.arpu, 2)} />
            <Kpi label="ARPPU (revenue / buyers)" value={fmt.usd(d.totals.arppu, 2)} />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Monthly revenue" subtitle="The last month may be partial" rows={d.monthly}>
              <Bars data={d.monthly} x="month" series={[{ key: "revenue", label: "Revenue" }]} format={(v) => fmt.usd(v)} xFormat={(v) => String(v).slice(0, 7)} />
            </Card>
            <Card title="ARPU and AOV by month" subtitle="Two measures in USD on one scale" rows={d.monthly}>
              <TimeLines data={d.monthly} x="month" series={[{ key: "aov", label: "AOV" }, { key: "arppu", label: "ARPPU" }, { key: "arpu", label: "ARPU" }]}
                         format={(v) => fmt.usd(v)} />
            </Card>
          </div>
          <Card title="Revenue by dimension" rows={d.by_dimension[dim]}
                actions={<select className="input py-1 text-xs" value={dim} onChange={(e) => setDim(e.target.value as any)} aria-label="Dimension">
                  <option value="channel">Channel</option><option value="segment">Segment</option><option value="device">Device</option><option value="region">Region</option></select>}>
            <div className="grid gap-4 lg:grid-cols-2">
              <Bars data={d.by_dimension[dim]} x="grp" layout="horizontal" series={[{ key: "revenue", label: "Revenue" }]} format={(v) => fmt.usd(v)} />
              <DataTable rows={d.by_dimension[dim].map((x: any) => ({ [dim]: x.grp, revenue: x.revenue, orders: x.orders, buyers: x.buyers, aov: x.aov, share: x.share_of_revenue }))} />
            </div>
          </Card>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title={`Realised value per user, first ${d.ltv.horizon_days} days`} subtitle="Cumulative revenue per acquired user by days since signup; only users observed for the full horizon"
                  rows={ltvRows}>
              <TimeLines data={ltvRows} x="days" series={channels.map((ch) => ({ key: ch, label: ch, color: colorFor(ch, channels) }))} format={(v) => fmt.usd(v)} />
            </Card>
            <Card title="Lifetime value" rows={d.ltv.by_channel.map((x: any) => ({ channel: x.channel, users: x.users, ltv: x.ltv }))}>
              <DataTable rows={d.ltv.by_channel.map((x: any) => ({ channel: x.channel, users: x.users, [`value_${d.ltv.horizon_days}d`]: x.ltv }))} />
              <div className="mt-3">
                <Note>Heuristic LTV cross-check (gross profit): {fmt.usd(d.ltv.heuristic.ltv_gross_profit, 2)} = monthly revenue per buyer {fmt.usd(d.ltv.heuristic.revenue_per_buyer_month, 2)}
                  {" "}× margin {fmt.pct(d.ltv.heuristic.gross_margin, 0)} ÷ monthly buyer churn {fmt.pct(d.ltv.heuristic.monthly_buyer_churn)}. It {d.ltv.heuristic.caveat}; prefer the realised values.</Note>
              </div>
            </Card>
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Membership MRR" subtitle="Monthly-normalised price of active memberships at month end" rows={d.subscriptions.monthly}>
              <Bars data={d.subscriptions.monthly} x="month" series={[{ key: "mrr_end", label: "MRR" }]} format={(v) => fmt.usd(v)} xFormat={(v) => String(v).slice(0, 7)} />
            </Card>
            <Card title="Membership churn rate" subtitle={d.subscriptions.definitions.churn_rate} rows={d.subscriptions.monthly}>
              <TimeLines data={d.subscriptions.monthly} x="month" series={[{ key: "subscription_churn_rate", label: "Monthly churn" }]} format={(v) => fmt.pct(v)} />
            </Card>
          </div>
        </div>
      )}
      {c.data && (
        <div className="mt-4">
          <Card title="Which campaigns bring valuable customers?"
                subtitle={`Users who signed up ${c.data.start} → ${c.data.signup_cutoff}, each measured over their first ${c.data.value_window_days} days`}
                rows={c.data.campaigns}>
            <DataTable rows={c.data.campaigns} />
            <div className="mt-3"><Note>Fixed post-signup windows make campaigns comparable regardless of when they ran. Differences are associations between acquisition source and behaviour, not causal effects of the campaigns.</Note></div>
          </Card>
        </div>
      )}
    </>
  );
}
