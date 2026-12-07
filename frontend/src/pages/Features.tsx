import { useState } from "react";
import { fmt, qs, useApi } from "../api";
import { Bars } from "../components/charts";
import { Card, DataTable, ErrorBox, Loading, Note, PageHeader } from "../components/ui";
import { FilterBar, useFilters } from "../filters";
import { colorFor } from "../theme";

export default function Features() {
  const { filters } = useFilters();
  const [breakdown, setBreakdown] = useState("segment");
  const a = useApi(filters.start ? `/v1/analytics/features${qs(filters, { breakdown })}` : null);
  const r = useApi(filters.start ? `/v1/analytics/features/retention${qs({ ...filters, start: undefined, end: undefined })}` : null);
  const feats: string[] = a.data?.features.map((f: any) => f.feature).sort() ?? [];

  return (
    <>
      <PageHeader title="Feature adoption" description="How many active users use each feature, how often they come back to it, and how adoption relates to retention.">
        <FilterBar />
      </PageHeader>
      {a.error && <ErrorBox error={a.error} onRetry={a.reload} />}
      {!a.data && !a.error && <Loading />}
      {a.data && (
        <div className={`space-y-4 ${a.loading ? "opacity-60" : ""}`}>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Adoption rate" subtitle={`Users of the feature in the period / ${fmt.int(a.data.active_users)} active users`} rows={a.data.features}>
              <Bars data={a.data.features} x="feature" layout="horizontal" series={[{ key: "adoption_rate", label: "Adoption rate" }]} format={(v) => fmt.pct(v, 0)} />
            </Card>
            <Card title="Repeat usage and feature retention" rows={a.data.features}>
              <DataTable rows={a.data.features.map((f: any) => ({ feature: f.feature, users: f.users_in_period, new_adopters: f.new_adopters_in_period,
                repeat_usage_rate: f.repeat_usage_rate, uses_per_user: f.uses_per_user, week_over_week_retention: f.week_over_week_feature_retention }))} />
            </Card>
          </div>
          <Card title="First-time adopters per week" subtitle="Users using a feature for the first time ever" rows={a.data.weekly_new_adopters}>
            <Bars data={a.data.weekly_new_adopters} x="week" stacked series={feats.map((f) => ({ key: f, label: f, color: colorFor(f, feats) }))} />
          </Card>
          <Card title="Adoption by group" rows={a.data.by_group}
                actions={<select className="input py-1 text-xs" value={breakdown} onChange={(e) => setBreakdown(e.target.value)} aria-label="Breakdown">
                  <option value="segment">Segment</option><option value="channel">Channel</option><option value="device">Device</option><option value="region">Region</option></select>}>
            <Bars data={a.data.by_group} x="group" series={feats.map((f) => ({ key: f, label: f, color: colorFor(f, feats) }))} format={(v) => fmt.pct(v, 0)} height={260} />
          </Card>
        </div>
      )}
      {r.data && (
        <div className="mt-4">
          <Card title="Adoption and retention: association, not causation"
                subtitle={`${r.data.population}. Outcome: ${r.data.outcome}.`}
                rows={r.data.features}>
            <Bars data={r.data.features.map((f: any) => ({ feature: f.feature, naive: f.naive_difference, stratified: f.engagement_stratified_difference }))}
                  x="feature" layout="horizontal" format={(v) => `${(v * 100).toFixed(0)} pp`}
                  series={[{ key: "naive", label: "Naive retention gap (adopters − non-adopters)" }, { key: "stratified", label: "Gap within early-engagement strata" }]} />
            <div className="mt-3"><Note tone="warn">{r.data.caveat} Engaged users adopt more features <i>and</i> retain better, so most of the naive gap is selection.
              In this simulated dataset only <b>wishlist</b> has a true causal effect on churn, yet every feature still shows a positive stratified gap — residual confounding
              that observational data cannot remove.</Note></div>
          </Card>
        </div>
      )}
    </>
  );
}
