import { useState } from "react";
import { fmt, qs, useApi } from "../api";
import { Bars } from "../components/charts";
import { Card, DataTable, ErrorBox, Loading, Note, PageHeader } from "../components/ui";
import { FilterBar, useFilters } from "../filters";
import { SEQ, seqColor, seqInk } from "../theme";

export default function Segments() {
  const { filters } = useFilters();
  const q = filters.start ? qs({ ...filters, start: undefined }) : null;   // segmentation uses a reference date (end)
  const rfm = useApi(q !== null ? `/v1/analytics/segments/rfm${q}` : null);
  const eng = useApi(q !== null ? `/v1/analytics/segments/engagement${q}` : null);
  const [showKm, setShowKm] = useState(false);
  const km = useApi(showKm && q !== null ? `/v1/analytics/segments/kmeans${q}` : null);

  return (
    <>
      <PageHeader title="Customer segmentation" description="Segments are computed as of the end of the selected range (the reference date).">
        <FilterBar />
      </PageHeader>
      <div className="space-y-4">
        {rfm.error && <ErrorBox error={rfm.error} onRetry={rfm.reload} />}
        {rfm.data && (
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="RFM segments" subtitle={`${fmt.int(rfm.data.customers)} purchasers in the 365 days to ${rfm.data.reference_date}`} rows={rfm.data.segments} loading={rfm.loading}>
              <Bars data={rfm.data.segments} x="segment" layout="horizontal" height={280}
                    series={[{ key: "customers", label: "Customers" }]} />
            </Card>
            <Card title="Share of revenue by RFM segment" rows={rfm.data.segments}>
              <Bars data={rfm.data.segments} x="segment" layout="horizontal" height={280}
                    series={[{ key: "share_of_revenue", label: "Share of revenue", color: "#00a888" }]} format={(v) => fmt.pct(v, 0)} />
            </Card>
            <Card title="Recency × frequency grid" subtitle="Customers per (R, F) score; scores from the empirical CDF so ties share a score" rows={rfm.data.rf_grid}>
              <RfGrid grid={rfm.data.rf_grid} />
            </Card>
            <Card title="Score thresholds" subtitle="Value range covered by each score" rows={[...rfm.data.score_thresholds.recency_days.map((r: any) => ({ metric: "recency_days", ...r })),
              ...rfm.data.score_thresholds.frequency.map((r: any) => ({ metric: "frequency", ...r })), ...rfm.data.score_thresholds.monetary.map((r: any) => ({ metric: "monetary", ...r }))]}>
              <DataTable rows={[...rfm.data.score_thresholds.recency_days.map((r: any) => ({ metric: "Recency (days)", ...r })),
                ...rfm.data.score_thresholds.frequency.map((r: any) => ({ metric: "Frequency (orders)", ...r })),
                ...rfm.data.score_thresholds.monetary.map((r: any) => ({ metric: "Monetary (USD)", ...r }))]} />
            </Card>
          </div>
        )}
        {!rfm.data && !rfm.error && <Loading />}
        {eng.data && (
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Engagement score distribution" subtitle={`0–100 composite of trailing-28-day active days (40%), sessions, features, orders (20% each) · ${fmt.int(eng.data.engagement.users_scored)} users active in 90 days`}
                  rows={eng.data.engagement.histogram}>
              <Bars data={eng.data.engagement.histogram} x="bin_start" series={[{ key: "users", label: "Users" }]} xFormat={(v) => String(v)} />
            </Card>
            <Card title="Lifecycle stage" subtitle="new ≤14d since signup · active ≤14d since last activity · at risk 15–30 · dormant 31–90 · churned >90"
                  rows={eng.data.lifecycle.stages}>
              <Bars data={eng.data.lifecycle.stages} x="stage" series={[{ key: "users", label: "Users" }]}
                    colors={(_, i) => SEQ[3 + i * 2]} />
            </Card>
            <Card title="Lifecycle mix by acquisition channel" rows={eng.data.lifecycle.by_channel}>
              <Bars data={eng.data.lifecycle.by_channel} x="channel" layout="horizontal" stacked height={280} format={(v) => fmt.pct(v, 0)}
                    series={["new", "active", "at_risk", "dormant", "churned"].map((k) => ({ key: k, label: k }))} />
            </Card>
            <Card title="Behavioural segments (trailing 90 days)" subtitle="Priority rules: repeat buyer → one-time buyer → engaged browser → feature explorer → casual → one visit"
                  rows={eng.data.behavioural.segments}>
              <DataTable rows={eng.data.behavioural.segments} />
            </Card>
          </div>
        )}
        <Card title="K-means clustering (optional extension)"
              subtitle="log1p + standardised behavioural features; k chosen by silhouette on a sample; stability by adjusted Rand index across seeds"
              actions={!showKm ? <button className="btn" onClick={() => setShowKm(true)}>Run clustering</button> : undefined}
              rows={km.data?.clusters?.map((c: any) => ({ cluster: c.cluster, users: c.users, share: c.share, label: c.label, ...c.means }))}>
          {!showKm && <p className="text-sm text-ink2">Clustering takes a few seconds on the full dataset.</p>}
          {showKm && !km.data && !km.error && <Loading />}
          {km.error && <ErrorBox error={km.error} />}
          {km.data?.clusters && (
            <div className="space-y-3">
              <div className="flex flex-wrap gap-6 text-sm">
                <div><p className="label">Chosen k</p><p>{km.data.chosen_k}</p></div>
                <div><p className="label">Silhouette</p><p className="tabular">{fmt.num(km.data.selection.find((s: any) => s.k === km.data.chosen_k)?.silhouette, 3)}</p></div>
                <div><p className="label">Stability (mean ARI)</p><p className="tabular">{fmt.num(km.data.stability_ari_mean, 3)}</p></div>
                <div><p className="label">Users clustered</p><p className="tabular">{fmt.int(km.data.users)}</p></div>
              </div>
              <div className="grid gap-4 lg:grid-cols-2">
                <Bars data={km.data.selection} x="k" series={[{ key: "silhouette", label: "Silhouette" }]} format={(v) => v.toFixed(2)} height={180} xFormat={(v) => `k=${v}`} />
                <DataTable rows={km.data.clusters.map((c: any) => ({ cluster: c.cluster, users: c.users, share: c.share, profile: c.label,
                  active_days: c.means.active_days, orders: c.means.orders, revenue: c.means.revenue, recency_days: c.means.recency_days }))} />
              </div>
              <Note>Clusters are descriptive groupings of correlated behaviour; labels list the three features furthest from the average (in standard deviations).</Note>
            </div>
          )}
        </Card>
      </div>
    </>
  );
}

function RfGrid({ grid }: { grid: { R: number; F: number; customers: number }[] }) {
  const max = Math.max(...grid.map((g) => g.customers), 1);
  const get = (r: number, f: number) => grid.find((g) => g.R === r && g.F === f)?.customers ?? 0;
  return (
    <table className="text-xs tabular">
      <thead><tr><th className="pr-2 text-ink2">R \ F</th>{[1, 2, 3, 4, 5].map((f) => <th key={f} className="w-14 text-ink2">F{f}</th>)}</tr></thead>
      <tbody>
        {[5, 4, 3, 2, 1].map((r) => (
          <tr key={r}>
            <td className="pr-2 text-ink2">R{r}</td>
            {[1, 2, 3, 4, 5].map((f) => {
              const v = get(r, f);
              const t = v / max;
              return <td key={f} className="p-[1px]"><div className="flex h-9 items-center justify-center rounded-[3px]"
                style={{ background: v ? seqColor(t) : "#262626", color: seqInk(t) }}
                title={`R${r} F${f}: ${v} customers`}>{v || ""}</div></td>;
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
