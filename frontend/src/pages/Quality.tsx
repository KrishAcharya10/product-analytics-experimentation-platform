import { useState } from "react";
import { api, fmt, post, useApi } from "../api";
import { Card, DataTable, ErrorBox, Loading, Note, PageHeader, StatusBadge } from "../components/ui";

const fmtObserved = (v: any) =>
  v == null ? "—" : typeof v === "number" && v < 1 && !Number.isInteger(v) ? fmt.pct(v, 2) : fmt.int(v);

export default function Quality() {
  const checks = useApi<any[]>("/v1/quality/checks");
  const status = useApi("/v1/pipeline/status");
  const dels = useApi<any[]>("/v1/privacy/deletion-requests");
  const [busy, setBusy] = useState<string | null>(null);
  const [out, setOut] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [userId, setUserId] = useState("");

  const act = async (label: string, fn: () => Promise<any>, after?: () => void) => {
    setBusy(label); setErr(null);
    try { setOut({ action: label, result: await fn() }); after?.(); } catch (e: any) { setErr(e.message); } finally { setBusy(null); }
  };

  return (
    <>
      <PageHeader title="Data quality & privacy" description="Automated checks on every layer, pipeline state, user deletion and retention. Thresholds and rationale are in docs/DATA_QUALITY.md." />
      <div className="space-y-4">
        <div className="flex flex-wrap gap-2">
          <button className="btn btn-primary" disabled={!!busy} onClick={() => act("Run quality checks", () => post("/v1/quality/checks/run", {}), checks.reload)}>Run quality checks</button>
          <button className="btn" disabled={!!busy} onClick={() => act("Run incremental pipeline", () => post("/v1/pipeline/run", {}), status.reload)}>Run incremental pipeline</button>
          <button className="btn" disabled={!!busy} onClick={() => confirm("Apply the retention policy? Raw rows older than the policy are permanently deleted.") &&
            act("Apply retention", () => post("/v1/privacy/retention/run", {}))}>Apply retention policy</button>
          {busy && <span className="self-center text-sm text-ink2 animate-pulse">{busy}…</span>}
        </div>
        {err && <ErrorBox error={err} />}
        {out && <Card title={`Result: ${out.action}`}><pre className="max-h-64 overflow-auto rounded bg-raised p-2 text-xs">{JSON.stringify(out.result, null, 2)}</pre></Card>}

        <Card title="Data-quality checks" subtitle="Latest result per check" rows={checks.data ?? undefined}>
          {checks.error && <ErrorBox error={checks.error} />}
          {!checks.data && !checks.error && <Loading />}
          {checks.data && checks.data.length === 0 && <p className="text-sm text-ink2">No results yet — run the checks.</p>}
          {checks.data && checks.data.length > 0 && (
            <table className="w-full text-sm">
              <thead><tr className="text-left text-xs text-ink2"><th className="py-1 font-medium">Status</th><th className="font-medium">Check</th>
                <th className="text-right font-medium">Observed</th><th className="text-right font-medium">Warn threshold</th><th className="pl-4 font-medium">Details</th></tr></thead>
              <tbody>
                {[...checks.data].sort((a, b) => ["fail", "warn", "pass"].indexOf(a.status) - ["fail", "warn", "pass"].indexOf(b.status)).map((c) => (
                  <tr key={c.check_name} className="border-t border-hair align-top">
                    <td className="py-1.5"><StatusBadge status={c.status} /></td>
                    <td>{c.check_name.replace(/_/g, " ")}<div className="text-[11px] text-ink2">{String(c.run_at).slice(0, 16).replace("T", " ")}</div></td>
                    <td className="text-right tabular">{fmtObserved(c.observed)}</td>
                    <td className="text-right tabular">{fmtObserved(c.threshold)}</td>
                    <td className="pl-4"><details><summary className="cursor-pointer text-xs text-accent">show</summary>
                      <pre className="max-w-xl overflow-auto text-[11px]">{JSON.stringify(c.details, null, 1)}</pre></details></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>

        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Pipeline state">
            {status.data ? <pre className="max-h-72 overflow-auto rounded bg-raised p-2 text-xs">{JSON.stringify(status.data, null, 2)}</pre> : <Loading />}
          </Card>
          <Card title="Delete a user (right to erasure)"
                subtitle="Removes the user and linked anonymous ids from raw, core, analytics and experiment tables, rebuilds affected aggregates, and blocks future events by salted hash.">
            <div className="flex gap-2">
              <input className="input flex-1" placeholder="user id, e.g. u_000123" value={userId} onChange={(e) => setUserId(e.target.value)} />
              <button className="btn" disabled={!userId || !!busy}
                      onClick={() => confirm(`Permanently delete all data for ${userId}? This cannot be undone.`) &&
                        act(`Delete ${userId}`, () => api(`/v1/privacy/users/${encodeURIComponent(userId)}`, { method: "DELETE" }), dels.reload)}>Delete</button>
            </div>
            <div className="mt-3"><Note>Only a salted hash of the id is kept (in the deletion log) so the user's events can be refused if they arrive later.</Note></div>
            {dels.data && dels.data.length > 0 && <div className="mt-3"><DataTable rows={dels.data.map((d: any) => ({ id: d.id, requested: String(d.requested_at).slice(0, 16), status: d.status,
              user_hash: String(d.user_hash).slice(0, 12) + "…", completed: d.completed_at ? String(d.completed_at).slice(0, 16) : "" }))} /></div>}
          </Card>
        </div>
      </div>
    </>
  );
}
