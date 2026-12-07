import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, fmt, post, useApi } from "../api";
import { CiLine, Forest } from "../components/charts";
import { Card, DataTable, ErrorBox, Loading, Note, PageHeader, StatusBadge } from "../components/ui";
import { RecBadge } from "./Experiments";

const SEV_ORDER = ["critical", "high", "medium", "info"];
const NEXT: Record<string, string[]> = { draft: ["running"], running: ["stopped", "completed"], stopped: ["completed"], completed: [] };

function fmtMetric(kind: string, v: number | null | undefined) {
  if (v == null) return "—";
  return kind === "binary" ? fmt.pct(v, 2) : fmt.num(v, 3);
}

function ResultTable({ rows, role }: { rows: any[]; role: string }) {
  if (!rows.length) return <p className="text-sm text-ink2">None configured.</p>;
  return (
    <div className="overflow-auto">
      <table className="w-full text-sm tabular">
        <thead><tr className="text-left text-xs text-ink2">
          <th className="py-1 font-medium">Metric</th><th className="font-medium">Variant</th>
          <th className="text-right font-medium">Control</th><th className="text-right font-medium">Treatment</th>
          <th className="text-right font-medium">Relative lift (95% CI)</th>
          <th className="text-right font-medium">{role === "guardrails" ? "p" : "p (Holm)"}</th><th className="pl-3 font-medium">{role === "guardrails" ? "Guardrail" : "Result"}</th>
        </tr></thead>
        <tbody>
          {rows.map((r, i) => r.error ? (
            <tr key={i} className="border-t border-hair"><td className="py-1.5">{r.metric}</td><td colSpan={6} className="text-ink2">{r.error}</td></tr>
          ) : (
            <tr key={i} className="border-t border-hair align-top">
              <td className="py-1.5"><div>{r.label}</div><div className="text-[11px] text-ink2" title={r.notes?.join("; ")}>{r.method}{r.cuped ? " · CUPED" : ""}</div></td>
              <td className="text-xs">{r.treatment_variant}</td>
              <td className="text-right">{fmtMetric(r.kind, r.control_value)}<div className="text-[11px] text-ink2">n={fmt.int(r.n_control)}</div></td>
              <td className="text-right">{fmtMetric(r.kind, r.treatment_value)}<div className="text-[11px] text-ink2">n={fmt.int(r.n_treatment)}</div></td>
              <td className="text-right">{fmt.signedPct(r.relative_lift, 2)}<div className="text-[11px] text-ink2">{fmt.signedPct(r.rel_ci_low, 2)} to {fmt.signedPct(r.rel_ci_high, 2)}</div></td>
              <td className="text-right">{fmt.p(role === "guardrails" ? r.p_value : r.p_value_adjusted)}{role !== "guardrails" && <div className="text-[11px] text-ink2">raw {fmt.p(r.p_value)}</div>}</td>
              <td className="pl-3">{role === "guardrails"
                ? <span title={r.status_reason}><StatusBadge status={r.status === "pass" ? "pass" : r.status === "fail" ? "fail" : "warn"} label={r.status} /></span>
                : r.significant ? <StatusBadge status={r.effect_direction === "good" ? "pass" : "fail"} label={r.effect_direction === "good" ? "Significant improvement" : "Significant harm"} />
                  : <span className="text-xs text-ink2">Not significant</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function ExperimentDetail() {
  const { id = "" } = useParams();
  const exp = useApi(`/v1/experiments/${id}`);
  const [cuped, setCuped] = useState(true);
  const res = useApi(exp.data && exp.data.status !== "draft" ? `/v1/experiments/${id}/results?cuped=${cuped}&persist=false` : null);
  const plain = useApi(exp.data && exp.data.status !== "draft" ? `/v1/experiments/${id}/results?cuped=false&persist=false` : null);
  const runs = useApi<any[]>(`/v1/experiments/${id}/analysis-runs`);
  const [msg, setMsg] = useState<string | null>(null);
  const [unit, setUnit] = useState("");
  const [assignment, setAssignment] = useState<any>(null);

  const changeStatus = async (to: string) => {
    if (!confirm(`Move experiment to '${to}'? Status changes are recorded in the audit history.`)) return;
    try { await post(`/v1/experiments/${id}/status`, { status: to, note: "changed from dashboard" }); setMsg(null); exp.reload(); }
    catch (e: any) { setMsg(e.message); }
  };
  const saveRun = async () => {
    try { await api(`/v1/experiments/${id}/results?cuped=${cuped}&persist=true`); runs.reload(); setMsg("Analysis run saved."); }
    catch (e: any) { setMsg(e.message); }
  };
  const lookup = async () => {
    try { setAssignment(await api(`/v1/experiments/${id}/assignment?unit_id=${encodeURIComponent(unit)}`)); }
    catch (e: any) { setAssignment({ error: e.message }); }
  };

  if (exp.error) return <ErrorBox error={exp.error} onRetry={exp.reload} />;
  if (!exp.data) return <Loading />;
  const e = exp.data;
  const d = res.data;
  const primary: any[] = d?.results?.primary ?? [];
  const forest = [...primary, ...(d?.results?.secondary ?? []), ...(d?.results?.guardrails ?? [])]
    .filter((r) => r.relative_lift != null)
    .map((r) => ({ label: `${r.label} · ${r.treatment_variant}`, value: r.relative_lift, lo: r.rel_ci_low, hi: r.rel_ci_high,
                   significant: r.significant ?? r.status === "fail" }));
  const warnings = [...(d?.warnings ?? [])].sort((a, b) => SEV_ORDER.indexOf(a.severity) - SEV_ORDER.indexOf(b.severity));
  const srm = d?.checks?.sample_ratio_mismatch;
  const integ = d?.checks?.exposure_integrity;
  const pwr = d?.checks?.power;
  const weekly = d?.checks?.effect_by_exposure_week;

  return (
    <>
      <PageHeader title={e.name} description={<><Link to="/experiments" className="text-accent hover:underline">Experiments</Link> / {e.experiment_id}</>}>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="rounded bg-raised px-2 py-1 text-xs">Status: <b>{e.status}</b></span>
          {NEXT[e.status]?.map((s) => <button key={s} className="btn" onClick={() => changeStatus(s)}>Mark {s}</button>)}
          {e.status !== "draft" && <>
            <label className="ml-2 flex items-center gap-1.5 text-xs"><input type="checkbox" checked={cuped} onChange={(x) => setCuped(x.target.checked)} />CUPED variance reduction</label>
            <button className="btn" onClick={saveRun}>Save analysis run</button></>}
        </div>
        {msg && <Note>{msg}</Note>}
      </PageHeader>

      <div className="space-y-4">
        <Card title="Design">
          <div className="grid gap-x-8 gap-y-2 text-sm md:grid-cols-3">
            <p className="md:col-span-3"><span className="label">Hypothesis</span><br />{e.hypothesis}</p>
            <p><span className="label">Primary metric</span><br />{e.primary_metric}</p>
            <p><span className="label">Secondary</span><br />{e.secondary_metrics?.join(", ") || "—"}</p>
            <p><span className="label">Guardrails (margin {fmt.pct(e.guardrail_margin, 0)})</span><br />{e.guardrail_metrics?.join(", ") || "—"}</p>
            <p><span className="label">α / power / relative MDE</span><br />{e.alpha} / {e.power} / {fmt.pct(e.mde_relative, 0)}</p>
            <p><span className="label">Runtime</span><br />{e.started_at?.slice(0, 10) ?? "not started"} → {(e.ended_at ?? e.planned_end)?.slice(0, 10) ?? "—"} (min {e.min_runtime_days} days)</p>
            <p><span className="label">Metric window</span><br />{e.metric_window_days} days after first exposure</p>
          </div>
          <div className="mt-3"><DataTable rows={e.variants.map((v: any) => ({ variant: v.variant_key ?? v.key, weight: v.weight, control: v.is_control ? "yes" : "",
            assigned: e.unit_counts.find((c: any) => c.variant_key === (v.variant_key ?? v.key))?.assigned ?? 0,
            exposed: e.unit_counts.find((c: any) => c.variant_key === (v.variant_key ?? v.key))?.exposed ?? 0 }))} /></div>
        </Card>

        {e.status === "draft" && <Note>Draft experiments have no results. Start it to begin serving assignments; analyse only at the planned end.</Note>}
        {res.error && <ErrorBox error={res.error} onRetry={res.reload} />}
        {e.status !== "draft" && !d && !res.error && <Loading />}
        {d && (
          <div className={`space-y-4 ${res.loading ? "opacity-60" : ""}`}>
            {d.recommendation === "invalid" ? <Withheld d={d} /> : (
              <Card title="Recommendation" subtitle={`Analysed ${String(d.analysed_at).slice(0, 16).replace("T", " ")} UTC, data through ${String(d.analysis_window_end).slice(0, 10)}`}
                    actions={<Link to="/experiments/onboarding_tour" className="rounded-full bg-raised px-3 py-1 text-xs font-semibold text-ink hover:bg-accent hover:text-accent-ink"
                                   data-demo="to-broken">Compare: a broken experiment</Link>}>
                <div className="space-y-2">
                  <RecBadge rec={d.recommendation} />
                  <ul className="list-disc pl-5 text-sm">{d.reasons.map((r: string, i: number) => <li key={i}>{r}</li>)}</ul>
                  <p className="text-xs text-ink2">{d.causal_interpretation}</p>
                </div>
              </Card>)}

            {plain.data && <CupedCompare withC={d} without={plain.data} />}

            {warnings.length > 0 && (
              <Card title="Warnings" rows={warnings}>
                <ul className="space-y-1.5 text-sm">
                  {warnings.map((w, i) => (
                    <li key={i} className="flex items-start gap-2"><StatusBadge status={w.severity} /><span><b className="font-medium">{w.code.replace(/_/g, " ")}</b> — {w.message}</span></li>
                  ))}
                </ul>
              </Card>
            )}

            <div className="grid gap-4 lg:grid-cols-3">
              <Card title="Sample ratio mismatch" subtitle={`χ² goodness-of-fit, alert at p < ${srm?.threshold}`}>
                {srm && <>
                  <StatusBadge status={srm.detected ? "fail" : "pass"} label={srm.detected ? "SRM detected" : "Split as configured"} />
                  <p className="mt-2 text-sm tabular">p = {fmt.p(srm.p_value)}</p>
                  <DataTable rows={srm.variants.map((v: string, i: number) => ({ variant: v, units: srm.observed?.[i], observed_share: srm.observed_share[i], expected_share: srm.expected_share[i] }))} />
                </>}
              </Card>
              <Card title="Exposure integrity" subtitle="Logged variant vs deterministic hash">
                {integ && <>
                  <StatusBadge status={integ.mismatch_rate > 0.01 ? "fail" : "pass"} label={integ.mismatch_rate > 0.01 ? "Tracking mismatch" : "Consistent"} />
                  <dl className="mt-2 grid grid-cols-2 gap-1 text-sm tabular">
                    <dt className="text-ink2">Exposed units</dt><dd>{fmt.int(integ.exposed_units)}</dd>
                    <dt className="text-ink2">Hash mismatches</dt><dd>{fmt.int(integ.variant_mismatch_vs_hash)}</dd>
                    <dt className="text-ink2">Conflicting variants</dt><dd>{fmt.int(integ.units_with_conflicting_variants)}</dd>
                    <dt className="text-ink2">Exposed before start</dt><dd>{fmt.int(integ.exposures_before_start)}</dd>
                    <dt className="text-ink2">Runtime</dt><dd>{fmt.num(d.checks.runtime_days, 1)} days</dd>
                    <dt className="text-ink2">Interim looks</dt><dd>{d.checks.interim_looks}</dd>
                  </dl>
                </>}
              </Card>
              <Card title="Power" subtitle={`Primary metric: ${pwr?.metric}`}>
                {pwr && <dl className="grid grid-cols-2 gap-1 text-sm tabular">
                  <dt className="text-ink2">Required / variant</dt><dd>{fmt.int(pwr.required_per_variant)}</dd>
                  <dt className="text-ink2">Smallest arm</dt><dd>{fmt.int(Math.min(...(Object.values(pwr.n_per_variant) as number[])))}</dd>
                  <dt className="text-ink2">Power at planned MDE</dt><dd>{fmt.pct(pwr.achieved_power_at_planned_mde, 0)}</dd>
                  <dt className="text-ink2">Detectable effect</dt><dd>{fmt.pct(pwr.detectable_mde_relative, 1)} relative</dd>
                </dl>}
                {pwr && <p className="mt-2 text-[11px] text-ink2">{pwr.note}</p>}
              </Card>
            </div>

            <div className={d.recommendation === "invalid" ? "pointer-events-none select-none space-y-4 opacity-35" : "space-y-4"}
                 aria-hidden={d.recommendation === "invalid"}>
            <Card title="Relative lift with 95% confidence intervals" subtitle="Filled dot: significant (after Holm for primary/secondary) or failed guardrail. Zero line = no effect."
                  rows={forest}>
              <Forest data={forest} format={(v) => fmt.signedPct(v, 1)} />
            </Card>

            <Card title="Primary metric"><ResultTable rows={primary} role="primary" /></Card>
            <Card title="Guardrail metrics" subtitle={`Non-inferiority: pass if harm beyond ${fmt.pct(e.guardrail_margin, 0)} is ruled out by the CI`}>
              <ResultTable rows={d.results.guardrails ?? []} role="guardrails" /></Card>
            <Card title="Secondary metrics" subtitle="Exploratory: Holm-adjusted across all secondary comparisons">
              <ResultTable rows={d.results.secondary ?? []} role="secondary" /></Card>
            </div>

            <div className="grid gap-4 lg:grid-cols-2">
              <Card title="Cumulative estimate over time" subtitle={`Primary metric absolute difference (${weekly?.treatment} − control) by date of first exposure; for monitoring only, not for stopping`}
                    rows={d.cumulative_primary}>
                <CiLine data={d.cumulative_primary ?? []} format={(v) => fmtMetric(primary[0]?.kind ?? "binary", v)} />
              </Card>
              <Card title="Effect by exposure week (novelty check)"
                    subtitle={weekly?.trend ? `Weighted trend ${fmt.num(weekly.trend.slope_per_week, 5)}/week, p = ${fmt.p(weekly.trend.p_value)}` : "Too few weeks for a trend test"}
                    rows={weekly?.weeks}>
                <Forest data={(weekly?.weeks ?? []).map((w: any) => ({ label: `Week ${w.week} (n=${fmt.int(w.n_control + w.n_treatment)})`, value: w.difference,
                  lo: w.ci_low, hi: w.ci_high, significant: w.ci_low > 0 || w.ci_high < 0 }))} format={(v) => fmtMetric(primary[0]?.kind ?? "binary", v)} />
              </Card>
            </div>
          </div>
        )}

        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Assignment lookup" subtitle="Deterministic: SHA-256(experiment:salt:unit) → bucket. The same unit always gets the same variant.">
            <div className="flex gap-2"><input className="input flex-1" placeholder="user id" value={unit} onChange={(x) => setUnit(x.target.value)} />
              <button className="btn" disabled={!unit || e.status !== "running"} onClick={lookup} title={e.status !== "running" ? "Assignments are served only while running" : ""}>Assign</button></div>
            {e.status !== "running" && <p className="mt-2 text-xs text-ink2">Assignments are served only while the experiment is running.</p>}
            {assignment && <pre className="mt-2 overflow-auto rounded bg-raised p-2 text-xs">{JSON.stringify(assignment, null, 2)}</pre>}
          </Card>
          <Card title="Audit trail" rows={[...(e.history ?? []), ...(runs.data ?? [])]}>
            <DataTable rows={(e.history ?? []).map((h: any) => ({ at: String(h.changed_at).slice(0, 16), from: h.from_status, to: h.to_status, note: h.note }))} />
            {runs.data && runs.data.length > 0 && <div className="mt-3"><p className="label mb-1">Saved analysis runs</p>
              <DataTable rows={runs.data.map((r) => ({ id: r.id, at: String(r.run_at).slice(0, 16), status: r.experiment_status, recommendation: r.recommendation }))} /></div>}
          </Card>
        </div>
      </div>
    </>
  );
}

/** An invalid experiment: the engine refuses to interpret the metrics, and the page says why before anything else. */
function Withheld({ d }: { d: any }) {
  const srm = d.checks?.sample_ratio_mismatch;
  return (
    <section className="rounded-panel border border-critical/40 bg-[#2a1414] p-6" data-demo="withheld">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="inline-flex items-center gap-2 rounded-full bg-critical/20 px-3 py-1 text-xs font-semibold text-[#ff8a80]">
            <span aria-hidden>⛔</span>Result withheld
          </p>
          <h2 className="mt-3 text-[26px] font-semibold leading-tight text-ink">The groups are not comparable, so the lift is not reported</h2>
        </div>
        <Link to="/experiments/checkout_redesign_v2" className="btn">Back to the valid experiment</Link>
      </div>
      {srm && (
        <div className="mt-5 grid gap-3 sm:grid-cols-3">
          {srm.variants.map((v: string, i: number) => (
            <div key={v} className="rounded-control bg-black/25 px-4 py-3">
              <p className="text-xs text-ink2">{v}: expected {fmt.pct(srm.expected_share[i], 0)}</p>
              <p className="mt-1 text-2xl font-semibold text-ink">{fmt.int(srm.observed[i])} <span className="text-sm font-normal text-ink2">users ({fmt.pct(srm.observed_share[i], 1)})</span></p>
            </div>
          ))}
          <div className="rounded-control bg-black/25 px-4 py-3">
            <p className="text-xs text-ink2">Chance of a split this uneven by luck</p>
            <p className="mt-1 text-2xl font-semibold text-[#ff8a80]">p = {fmt.p(srm.p_value)}</p>
          </div>
        </div>
      )}
      <ul className="mt-4 list-disc space-y-1 pl-5 text-sm text-ink">{d.reasons.map((r: string, i: number) => <li key={i}>{r}</li>)}</ul>
    </section>
  );
}

/** CUPED before/after: the same experiment analysed without and with the pre-experiment covariate. */
function CupedCompare({ withC, without }: { withC: any; without: any }) {
  const rows = (withC.results?.secondary ?? [])
    .filter((r: any) => (r.notes ?? []).some((n: string) => n.startsWith("CUPED")))
    .map((r: any) => ({ r, o: (without.results?.secondary ?? []).find((x: any) => x.metric === r.metric && x.treatment_variant === r.treatment_variant) }))
    .filter((x: any) => x.o);
  if (!rows.length) return null;
  return (
    <Card title="Variance reduction with CUPED" subtitle="Same users, same data. Adjusting for each user's pre-experiment spend removes noise the experiment did not cause, so the interval tightens.">
      <div className="space-y-6">
        {rows.map(({ r, o }: any) => {
          const lo = Math.min(r.ci_low, o.ci_low), hi = Math.max(r.ci_high, o.ci_high);
          const pad = (hi - lo) * 0.08, a = lo - pad, span = hi - lo + 2 * pad;
          const x = (v: number) => `${((v - a) / span) * 100}%`;
          const w0 = o.ci_high - o.ci_low, w1 = r.ci_high - r.ci_low;
          const Row = ({ label, m, tone }: { label: string; m: any; tone: string }) => (
            <div className="grid grid-cols-[130px_1fr_150px] items-center gap-4">
              <span className="text-sm text-ink2">{label}</span>
              <div className="relative h-8">
                <div className="absolute inset-y-[15px] left-0 right-0 bg-hair" />
                <div className="absolute top-[13px] h-[6px] rounded-full transition-all duration-700" style={{ left: x(m.ci_low), width: `calc(${x(m.ci_high)} - ${x(m.ci_low)})`, background: tone }} />
                <div className="absolute top-[9px] h-[14px] w-[14px] -translate-x-1/2 rounded-full border-2 border-surface" style={{ left: x(m.difference), background: tone }} />
                <div className="absolute bottom-0 top-0 w-px bg-ink2/60" style={{ left: x(0) }} />
              </div>
              <span className="text-right font-data text-sm text-ink tabular">±${fmt.num((m.ci_high - m.ci_low) / 2, 2)}</span>
            </div>
          );
          return (
            <div key={r.metric + r.treatment_variant}>
              <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
                <p className="font-medium text-ink">{r.label} <span className="text-sm text-ink2">(treatment − control, per user)</span></p>
                <p className="text-sm"><span className="text-[22px] font-semibold text-accent">{fmt.pct(1 - w1 / w0, 0)}</span>
                  <span className="text-ink2"> narrower interval, variance −{fmt.pct(1 - (w1 / w0) ** 2, 0)}</span></p>
              </div>
              <Row label="Without CUPED" m={o} tone="#6b6b6b" />
              <Row label="With CUPED" m={r} tone="#e76624" />
            </div>
          );
        })}
      </div>
    </Card>
  );
}
