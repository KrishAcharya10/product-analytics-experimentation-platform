import { fmt, qs, useApi } from "../api";
import { Bars, TimeLines } from "../components/charts";
import { Card, ErrorBox, Kpi, Loading, Note, PageHeader } from "../components/ui";
import { FilterBar, useFilters } from "../filters";

export default function Activity() {
  const { filters } = useFilters();
  const { data, error, loading, reload } = useApi(filters.start ? `/v1/analytics/activity${qs(filters)}` : null);
  const last = data?.daily?.[data.daily.length - 1];
  return (
    <>
      <PageHeader title="User activity" description="Calendar activity: who is active on each date, regardless of when they joined.">
        <FilterBar />
      </PageHeader>
      <div className="mb-4">
        <Note>DAU / WAU / MAU count everyone active on a date. They are not retention: a rising DAU can hide worsening cohorts if
          acquisition grows. Use <b>Cohort retention</b> to follow fixed groups of users.</Note>
      </div>
      {error && <ErrorBox error={error} onRetry={reload} />}
      {!data && !error && <Loading />}
      {data && (
        <div className={`space-y-4 ${loading ? "opacity-60" : ""}`}>
          <div className="kpi-strip grid grid-cols-2 lg:grid-cols-5">
            <Kpi label="DAU (last day)" value={fmt.int(last?.dau)} />
            <Kpi label="WAU (rolling 7d)" value={fmt.int(last?.wau)} />
            <Kpi label="MAU (rolling 28d)" value={fmt.int(last?.mau)} />
            <Kpi label="Stickiness DAU/MAU" value={fmt.pct(last?.stickiness_dau_mau)} />
            <Kpi label="Sessions per active user" value={fmt.num(data.sessions.sessions_per_active_user)} />
          </div>
          <Card title="Active users" subtitle="Rolling windows end on each date" rows={data.daily}>
            <TimeLines data={data.daily} series={[{ key: "mau", label: "MAU (28d)" }, { key: "wau", label: "WAU (7d)" }, { key: "dau", label: "DAU" }]} />
          </Card>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="New vs returning daily active users" rows={data.daily}>
              <Bars data={data.daily} x="date" stacked series={[{ key: "returning_users_active", label: "Returning" }, { key: "new_users_active", label: "New (signed up that day)" }]} />
            </Card>
            <Card title="Stickiness (DAU / MAU)" rows={data.daily}>
              <TimeLines data={data.daily} series={[{ key: "stickiness_dau_mau", label: "DAU / MAU" }]} format={(v) => fmt.pct(v, 0)} />
            </Card>
          </div>
          <Card title="Weekly growth accounting" subtitle="New + resurrected users replace churned ones; quick ratio = (new + resurrected) / churned" rows={data.growth_accounting}>
            <Bars data={data.growth_accounting} x="week" stacked
                  series={[{ key: "retained", label: "Retained" }, { key: "new", label: "New" }, { key: "resurrected", label: "Resurrected" },
                           { key: "churned", label: "Churned (negative)", color: "#eb6263" }]} />
          </Card>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Sessions" rows={[data.sessions]}>
              <dl className="grid grid-cols-2 gap-3 text-sm">
                <div><dt className="label">Sessions</dt><dd className="tabular">{fmt.int(data.sessions.sessions)}</dd></div>
                <div><dt className="label">Median duration</dt><dd className="tabular">{fmt.dur(data.sessions.median_duration_s)}</dd></div>
                <div><dt className="label">Events per session</dt><dd className="tabular">{fmt.num(data.sessions.avg_events, 1)}</dd></div>
                <div><dt className="label">Sessions with a purchase</dt><dd className="tabular">{fmt.pct(data.sessions.purchase_session_rate)}</dd></div>
              </dl>
            </Card>
            <Card title="Sessions by device" rows={data.sessions_by_device}>
              <Bars data={data.sessions_by_device} x="device_type" layout="horizontal" series={[{ key: "sessions", label: "Sessions" }]} height={160} />
            </Card>
          </div>
        </div>
      )}
    </>
  );
}
