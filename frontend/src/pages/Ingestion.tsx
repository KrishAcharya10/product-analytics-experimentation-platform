import { useState } from "react";
import { fmt, post, useApi } from "../api";
import { Bars, TimeLines } from "../components/charts";
import { Card, DataTable, ErrorBox, Kpi, Loading, PageHeader, StatusBadge } from "../components/ui";

export default function Ingestion() {
  const health = useApi("/v1/quality/ingestion");
  const pipe = useApi("/v1/pipeline/status");
  const [running, setRunning] = useState(false);
  const d = health.data;
  const totals = d?.daily.reduce((a: any, r: any) => ({ received: a.received + r.received, accepted: a.accepted + r.accepted,
    duplicates: a.duplicates + r.duplicates, invalid: a.invalid + r.invalid, late: a.late + r.late }),
    { received: 0, accepted: 0, duplicates: 0, invalid: 0, late: 0 });

  const runPipeline = async () => {
    setRunning(true);
    try { await post("/v1/pipeline/run", {}); pipe.reload(); health.reload(); } finally { setRunning(false); }
  };

  return (
    <>
      <PageHeader title="Event ingestion health"
                  description="Volume, validation outcomes and arrival lag of events entering the raw store (by received date), and the state of the incremental transformation pipeline." />
      {health.error && <ErrorBox error={health.error} onRetry={health.reload} />}
      {!d && !health.error && <Loading />}
      {d && totals && (
        <div className="space-y-4">
          <div className="kpi-strip grid grid-cols-2 lg:grid-cols-5">
            <Kpi label="Events received" value={fmt.int(totals.received)} />
            <Kpi label="Accepted" value={fmt.pct(totals.accepted / totals.received, 2)} />
            <Kpi label="Duplicate event_ids" value={fmt.pct(totals.duplicates / totals.received, 2)} />
            <Kpi label="Invalid (tracked)" value={fmt.pct(totals.invalid / totals.received, 2)} />
            <Kpi label="Late (> 6h)" value={fmt.pct(totals.late / totals.received, 2)} />
          </div>
          <Card title="Daily ingestion outcomes" subtitle="By received date" rows={d.daily}>
            <TimeLines data={d.daily} series={[{ key: "accepted", label: "Accepted" }, { key: "duplicates", label: "Duplicates" },
                                                { key: "invalid", label: "Invalid" }, { key: "late", label: "Late" }]} />
          </Card>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Arrival lag (received − event time)" subtitle="Late mobile uploads form the long tail" rows={d.lag_buckets}>
              <Bars data={d.lag_buckets} x="bucket" series={[{ key: "events", label: "Events" }]} />
            </Card>
            <Card title="Pipeline" subtitle="Incremental raw → core → analytics transformation, driven by the ingestion sequence"
                  actions={<button className="btn" onClick={runPipeline} disabled={running}>{running ? "Running…" : "Run now"}</button>}
                  rows={pipe.data?.recent_runs}>
              {pipe.data ? (
                <div className="space-y-3 text-sm">
                  <div className="flex gap-6">
                    <div><p className="label">Watermark</p><p className="tabular">{fmt.int(pipe.data.watermark_seq)}</p></div>
                    <div><p className="label">Pending events</p><p className="tabular">{fmt.int(pipe.data.pending_events)}</p></div>
                    <div><p className="label">Status</p><StatusBadge status={pipe.data.pending_events > 10000 ? "warn" : "pass"}
                                                                   label={pipe.data.pending_events ? "Backlog" : "Up to date"} /></div>
                  </div>
                  <DataTable rows={(pipe.data.recent_runs ?? []).slice(0, 6).map((r: any) => ({ run: r.id, mode: r.mode, raw: r.n_raw,
                    inserted: r.n_inserted, content_dupes: r.n_content_duplicates, late: r.n_late, stitched: r.n_identity_stitched,
                    ms: Math.round(r.duration_ms ?? 0) }))} />
                </div>
              ) : <Loading />}
            </Card>
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Events by type and schema version" rows={d.by_event}>
              <DataTable rows={d.by_event} />
            </Card>
            <Card title="Most recent invalid events" subtitle="Invalid events are stored with error codes, never silently dropped" rows={d.recent_invalid}>
              <DataTable rows={d.recent_invalid.map((r: any) => ({ ...r, error_codes: (r.error_codes ?? []).join(", ") }))} />
            </Card>
          </div>
        </div>
      )}
    </>
  );
}
