import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { fmt, post, useApi } from "../api";
import { TimeLines } from "../components/charts";
import { Card, DataTable, ErrorBox, Loading, Note, PageHeader, StatusBadge } from "../components/ui";

export const REC_STYLE: Record<string, { status: string; label: string }> = {
  ship_candidate: { status: "pass", label: "Ship candidate" },
  no_detectable_effect: { status: "info", label: "No detectable effect" },
  keep_running: { status: "info", label: "Keep running" },
  investigate_tradeoff: { status: "warn", label: "Investigate trade-off" },
  do_not_ship: { status: "fail", label: "Do not ship" },
  invalid: { status: "critical", label: "Invalid — checks failed" },
  no_data: { status: "info", label: "No data yet" },
};

export function RecBadge({ rec }: { rec?: string | null }) {
  if (!rec) return <span className="text-xs text-ink2">Not analysed</span>;
  const s = REC_STYLE[rec] ?? { status: "info", label: rec };
  return <StatusBadge status={s.status} label={s.label} />;
}

export default function Experiments() {
  const list = useApi<any[]>("/v1/experiments");
  const [creating, setCreating] = useState(false);
  return (
    <>
      <PageHeader title="Experiments"
                  description="Fixed-horizon A/B tests with deterministic hash assignment. Analysis runs validity checks (SRM, exposure integrity, runtime, peeking) before any metric is interpreted.">
        <div className="flex gap-2">
          <button className="btn btn-primary" onClick={() => setCreating((c) => !c)}>{creating ? "Close form" : "New experiment"}</button>
        </div>
      </PageHeader>
      <div className="space-y-4">
        {creating && <CreateForm onCreated={() => { setCreating(false); list.reload(); }} />}
        {list.error && <ErrorBox error={list.error} onRetry={list.reload} />}
        {!list.data && !list.error && <Loading />}
        {list.data && (
          <Card title="All experiments" rows={list.data}>
            <table className="w-full text-sm">
              <thead><tr className="text-left text-xs text-ink2">
                <th className="py-1.5 font-medium">Experiment</th><th className="font-medium">Status</th><th className="font-medium">Primary metric</th>
                <th className="text-right font-medium">Exposed units</th><th className="font-medium">Window</th><th className="font-medium">Last recommendation</th>
              </tr></thead>
              <tbody>
                {list.data.map((e) => (
                  <tr key={e.experiment_id} className="border-t border-hair">
                    <td className="py-2"><Link className="font-medium text-accent hover:underline" to={`/experiments/${e.experiment_id}`}>{e.name}</Link>
                      <div className="text-xs text-ink2">{e.experiment_id}</div></td>
                    <td><span className="rounded bg-raised px-1.5 py-0.5 text-xs">{e.status}</span></td>
                    <td className="text-xs">{e.primary_metric}</td>
                    <td className="text-right tabular">{fmt.int(e.exposed_units)}</td>
                    <td className="text-xs text-ink2">{e.started_at ? e.started_at.slice(0, 10) : "—"} → {(e.ended_at ?? e.planned_end)?.slice(0, 10) ?? "—"}</td>
                    <td><RecBadge rec={e.last_recommendation} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        )}
        <PowerCalculator />
      </div>
    </>
  );
}

function CreateForm({ onCreated }: { onCreated: () => void }) {
  const metrics = useApi<any[]>("/v1/experiments/metrics");
  const nav = useNavigate();
  const [f, setF] = useState({
    experiment_id: "", name: "", hypothesis: "", primary_metric: "purchase_conversion", secondary: [] as string[],
    guardrails: ["average_order_value"] as string[], variants: "control:50,treatment:50", alpha: 0.05, power: 0.8,
    mde_relative: 0.05, min_runtime_days: 14, metric_window_days: 14, traffic_fraction: 1,
  });
  const [err, setErr] = useState<string | null>(null);
  const set = (k: string, v: any) => setF({ ...f, [k]: v });
  const toggle = (k: "secondary" | "guardrails", m: string) => set(k, f[k].includes(m) ? f[k].filter((x) => x !== m) : [...f[k], m]);
  const submit = async () => {
    setErr(null);
    try {
      const variants = f.variants.split(",").map((s, i) => { const [key, w] = s.trim().split(":"); return { key, weight: Number(w), is_control: i === 0 }; });
      const body = { experiment_id: f.experiment_id, name: f.name, hypothesis: f.hypothesis, variants, primary_metric: f.primary_metric,
        secondary_metrics: f.secondary.filter((m) => m !== f.primary_metric), guardrail_metrics: f.guardrails.filter((m) => m !== f.primary_metric),
        alpha: f.alpha, power: f.power, mde_relative: f.mde_relative, min_runtime_days: f.min_runtime_days,
        metric_window_days: f.metric_window_days, traffic_fraction: f.traffic_fraction };
      await post("/v1/experiments", body);
      onCreated();
      nav(`/experiments/${f.experiment_id}`);
    } catch (e: any) { setErr(e.message); }
  };
  const num = (k: string, step: number) => <input type="number" step={step} className="input mt-1 w-full" value={(f as any)[k]} onChange={(e) => set(k, Number(e.target.value))} />;
  return (
    <Card title="New experiment" subtitle="Created as a draft. The first variant is the control. Pre-register the primary metric, MDE and runtime before starting.">
      <div className="grid gap-3 text-sm md:grid-cols-3">
        <label><span className="label">ID (snake_case)</span><input className="input mt-1 w-full" value={f.experiment_id} onChange={(e) => set("experiment_id", e.target.value)} placeholder="free_shipping_banner" /></label>
        <label><span className="label">Name</span><input className="input mt-1 w-full" value={f.name} onChange={(e) => set("name", e.target.value)} /></label>
        <label><span className="label">Variants (key:weight, control first)</span><input className="input mt-1 w-full" value={f.variants} onChange={(e) => set("variants", e.target.value)} /></label>
        <label className="md:col-span-3"><span className="label">Hypothesis</span>
          <textarea className="input mt-1 w-full" rows={2} value={f.hypothesis} onChange={(e) => set("hypothesis", e.target.value)}
                    placeholder="Showing X to users at step Y will increase Z because …" /></label>
        <label><span className="label">Primary metric</span>
          <select className="input mt-1 w-full" value={f.primary_metric} onChange={(e) => set("primary_metric", e.target.value)}>
            {metrics.data?.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}</select></label>
        <label><span className="label">α</span>{num("alpha", 0.01)}</label>
        <label><span className="label">Power</span>{num("power", 0.05)}</label>
        <label><span className="label">Relative MDE</span>{num("mde_relative", 0.01)}</label>
        <label><span className="label">Minimum runtime (days)</span>{num("min_runtime_days", 1)}</label>
        <label><span className="label">Metric window after exposure (days)</span>{num("metric_window_days", 1)}</label>
        <fieldset className="md:col-span-3">
          <legend className="label">Secondary metrics (exploratory, Holm-adjusted)</legend>
          <div className="mt-1 flex flex-wrap gap-3">{metrics.data?.filter((m) => m.key !== f.primary_metric).map((m) =>
            <label key={m.key} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={f.secondary.includes(m.key)} onChange={() => toggle("secondary", m.key)} />{m.label}</label>)}</div>
        </fieldset>
        <fieldset className="md:col-span-3">
          <legend className="label">Guardrails (must not degrade)</legend>
          <div className="mt-1 flex flex-wrap gap-3">{metrics.data?.filter((m) => m.key !== f.primary_metric).map((m) =>
            <label key={m.key} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={f.guardrails.includes(m.key)} onChange={() => toggle("guardrails", m.key)} />{m.label}</label>)}</div>
        </fieldset>
      </div>
      {err && <div className="mt-3"><ErrorBox error={err} /></div>}
      <button className="btn btn-primary mt-4" onClick={submit}>Create draft</button>
    </Card>
  );
}

function PowerCalculator() {
  const [p, setP] = useState({ metric_type: "binary", baseline: 0.1, sd: 50, mde_relative: 0.05, alpha: 0.05, power: 0.8,
    treatment_share: 0.5, n_treatments: 1, daily_eligible_units: 2000 });
  const body = { ...p, sd: p.metric_type === "continuous" ? p.sd : null };
  const r = useApi("/v1/experiments/power", body);
  const field = (k: string, label: string, step: number) => (
    <label><span className="label">{label}</span>
      <input type="number" step={step} className="input mt-1 w-full" value={(p as any)[k]} onChange={(e) => setP({ ...p, [k]: Number(e.target.value) })} /></label>);
  return (
    <Card title="Power and sample-size calculator" subtitle="Two-sided test, normal approximation; cross-checked against statsmodels (Cohen's h)">
      <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
        <div className="grid grid-cols-2 gap-3 text-sm">
          <label className="col-span-2"><span className="label">Metric type</span>
            <select className="input mt-1 w-full" value={p.metric_type} onChange={(e) => setP({ ...p, metric_type: e.target.value })}>
              <option value="binary">Binary (conversion rate)</option><option value="continuous">Continuous (mean)</option></select></label>
          {field("baseline", p.metric_type === "binary" ? "Baseline rate" : "Baseline mean", 0.01)}
          {p.metric_type === "continuous" ? field("sd", "Standard deviation", 1) : <div />}
          {field("mde_relative", "Relative MDE", 0.01)}
          {field("alpha", "α (two-sided)", 0.01)}
          {field("power", "Power", 0.05)}
          {field("treatment_share", "Treatment share", 0.05)}
          {field("n_treatments", "Treatment arms", 1)}
          {field("daily_eligible_units", "Eligible units / day", 100)}
        </div>
        <div>
          {r.error && <ErrorBox error={r.error} />}
          {r.data && (
            <div className={`space-y-3 ${r.loading ? "opacity-60" : ""}`}>
              <div className="flex flex-wrap gap-6">
                <div><p className="label">Control units</p><p className="text-2xl font-semibold tabular">{fmt.int(r.data.plan.n_control)}</p></div>
                <div><p className="label">Per treatment arm</p><p className="text-2xl font-semibold tabular">{fmt.int(r.data.plan.n_treatment)}</p></div>
                <div><p className="label">Total</p><p className="text-2xl font-semibold tabular">{fmt.int(r.data.n_total_all_arms)}</p></div>
                <div><p className="label">Estimated duration</p><p className="text-2xl font-semibold tabular">{r.data.estimated_days ? `${Math.ceil(r.data.estimated_days)} days` : "—"}</p></div>
              </div>
              {r.data.plan.n_control_statsmodels_cohens_h != null &&
                <p className="text-xs text-ink2">statsmodels (Cohen's h) cross-check: {fmt.int(r.data.plan.n_control_statsmodels_cohens_h)} per arm. Per-comparison α = {r.data.per_comparison_alpha.toFixed(4)}.</p>}
              <div className="grid gap-4 md:grid-cols-2">
                <div><p className="label mb-1">Power vs sample size per arm</p>
                  <TimeLines data={r.data.power_curve} x="n_per_arm" series={[{ key: "power", label: "Power" }]} format={(v) => fmt.pct(v, 0)} yDomain={[0, 1]} height={180} /></div>
                <div><p className="label mb-1">Detectable relative effect vs sample size per arm</p>
                  <TimeLines data={r.data.mde_curve} x="n_per_arm" series={[{ key: "mde_relative", label: "Relative MDE" }]} format={(v) => fmt.pct(v, 0)} height={180} /></div>
              </div>
              <Note>{r.data.notes.join(" · ")}</Note>
            </div>
          )}
        </div>
      </div>
      {r.data && <details className="mt-3 text-xs"><summary className="cursor-pointer text-ink2">Curve data</summary><DataTable rows={r.data.power_curve} /></details>}
    </Card>
  );
}
