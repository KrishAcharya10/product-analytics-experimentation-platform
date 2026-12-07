import { useState } from "react";
import { fmt, useApi } from "../api";
import { Bars, CiLine } from "../components/charts";
import { Card, DataTable, ErrorBox, Loading, Note, PageHeader, StatusBadge } from "../components/ui";

const rate = (r: any) => r ? `${fmt.pct(r.rate, 1)} [${fmt.pct(r.ci95[0], 1)}, ${fmt.pct(r.ci95[1], 1)}]` : "—";
/** pass when the nominal value lies inside the Monte Carlo CI (with a small tolerance for coverage). */
const within = (r: any, target: number, tol = 0.005) => r && r.ci95[0] - tol <= target && target <= r.ci95[1] + tol;

export default function Simulation() {
  const [cfg, setCfg] = useState({ n_users: 20000, control_rate: 0.10, treatment_rate: 0.11, treatment_share: 0.5, duration_days: 14, alpha: 0.05, n_reps: 2000, seed: 1 });
  const [body, setBody] = useState(cfg);
  const sim = useApi("/v1/simulation/experiment", body);
  const val = useApi("/v1/simulation/validation");
  const f = (k: string, label: string, step: number) => (
    <label><span className="label">{label}</span>
      <input type="number" step={step} className="input mt-1 w-full" value={(cfg as any)[k]} onChange={(e) => setCfg({ ...cfg, [k]: Number(e.target.value) })} /></label>);
  const s = sim.data;

  return (
    <>
      <PageHeader title="Simulation lab"
                  description="Simulate an experiment with a known true effect through the real assignment hash and the real test code, then repeat it thousands of times to see power, false positives and interval coverage." />
      <div className="space-y-4">
        <Card title="Simulate an experiment">
          <div className="grid gap-4 lg:grid-cols-[300px_1fr]">
            <div className="grid grid-cols-2 gap-3 text-sm">
              {f("n_users", "Users", 1000)}{f("duration_days", "Days", 1)}
              {f("control_rate", "Control rate", 0.005)}{f("treatment_rate", "Treatment rate", 0.005)}
              {f("treatment_share", "Treatment share", 0.05)}{f("alpha", "α", 0.01)}
              {f("n_reps", "Repetitions", 500)}{f("seed", "Seed", 1)}
              <button className="btn btn-primary col-span-2" onClick={() => setBody({ ...cfg })}>Run simulation</button>
              <p className="col-span-2 text-xs text-ink2">Set the two rates equal to simulate an A/A test.</p>
            </div>
            <div>
              {sim.error && <ErrorBox error={sim.error} />}
              {!s && !sim.error && <Loading />}
              {s && (
                <div className={`space-y-3 ${sim.loading ? "opacity-60" : ""}`}>
                  <div className="grid grid-cols-2 gap-4 text-sm md:grid-cols-4">
                    <div><p className="label">True relative lift</p><p className="text-xl font-semibold tabular">{fmt.signedPct(s.config.true_relative_lift, 1)}</p></div>
                    <div><p className="label">This run's estimate</p><p className="text-xl font-semibold tabular">{fmt.signedPct(s.single_run.result.relative_lift, 1)}</p>
                      <p className="text-xs text-ink2">p = {fmt.p(s.single_run.result.p_value)} · SRM p = {fmt.p(s.single_run.srm_p_value)}</p></div>
                    <div><p className="label">{s.repeated.empirical_power ? "Empirical power" : "False-positive rate"}</p>
                      <p className="text-xl font-semibold tabular">{fmt.pct((s.repeated.empirical_power ?? s.repeated.empirical_false_positive).rate, 1)}</p>
                      <p className="text-xs text-ink2">analytic {fmt.pct(s.repeated.analytic_power, 1)}</p></div>
                    <div><p className="label">CI coverage</p><p className="text-xl font-semibold tabular">{fmt.pct(s.repeated.ci_coverage.rate, 1)}</p>
                      <p className="text-xs text-ink2">nominal {fmt.pct(1 - s.config.alpha, 0)}</p></div>
                  </div>
                  <p className="text-xs text-ink2">Across {fmt.int(s.repeated.n_reps)} repetitions the estimated difference had mean {fmt.num(s.repeated.estimate_distribution.mean, 4)} (true {fmt.num(s.config.true_difference, 4)}),
                    90% of estimates between {fmt.num(s.repeated.estimate_distribution.p05, 4)} and {fmt.num(s.repeated.estimate_distribution.p95, 4)}.
                    Units per arm for 80% power: {fmt.int(s.sample_size_for_80pct_power?.n_control)}.</p>
                  <div>
                    <p className="label mb-1">Daily looks at this single run (absolute difference, 95% CI)</p>
                    <CiLine data={s.single_run.daily.map((d: any) => ({ ...d, date: `Day ${d.day}` }))} format={(v) => fmt.signedPct(v, 2)} height={200} />
                    <p className="text-xs text-ink2">p &lt; α on {s.single_run.times_significant_during_daily_looks} of {s.single_run.daily.length} daily looks. Stopping at the first one would be peeking.</p>
                  </div>
                </div>
              )}
            </div>
          </div>
        </Card>

        <h2 className="pt-2 text-base font-semibold text-ink">Statistical validation report</h2>
        {val.error && <Note tone="warn">{val.error}</Note>}
        {val.data && <Validation v={val.data} />}
      </div>
    </>
  );
}

function Validation({ v }: { v: any }) {
  const a = v.alpha;
  const peek = Object.entries(v.peeking.stop_at_first_significant_by_number_of_looks).map(([looks, r]: any) => ({ looks: `${looks} look${looks === "1" ? "" : "s"}`, rate: r.rate }));
  return (
    <div className="space-y-4">
      <Note>Seed {v.seed}, {fmt.int(v.n_sims)} simulations per scenario, runtime {fmt.num(v.runtime_s, 0)} s. Each rate shows its Monte Carlo 95% Wilson interval. Full write-up: docs/STATISTICAL_VALIDATION.md.</Note>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="A/A tests: false-positive rate and CI coverage" subtitle={`Two-proportion z-test, nominal α = ${a}`} rows={v.binary_null.map((r: any) => ({ baseline: r.baseline, n_per_arm: r.n_per_arm, fpr: r.false_positive.rate, coverage: r.ci_coverage.rate, ks_p: r.p_value_uniformity_ks_p }))}>
          <table className="w-full text-sm tabular"><thead><tr className="text-left text-xs text-ink2"><th className="font-medium">Baseline · n/arm</th><th className="font-medium">False positives</th><th className="font-medium">Coverage</th><th /></tr></thead>
            <tbody>{v.binary_null.map((r: any, i: number) => (
              <tr key={i} className="border-t border-hair"><td className="py-1">{fmt.pct(r.baseline, 0)} · {fmt.int(r.n_per_arm)}</td><td>{rate(r.false_positive)}</td><td>{rate(r.ci_coverage)}</td>
                <td><StatusBadge status={within(r.false_positive, a) && within(r.ci_coverage, 1 - a) ? "pass" : "warn"} /></td></tr>))}</tbody></table>
        </Card>
        <Card title="Power: simulated vs analytic" rows={v.binary_power.map((r: any) => ({ lift: r.relative_lift, n_per_arm: r.n_per_arm, analytic: r.analytic_power, empirical: r.empirical_power.rate, mean_lift_if_significant: r.mean_rel_lift_when_significant }))}>
          <table className="w-full text-sm tabular"><thead><tr className="text-left text-xs text-ink2"><th className="font-medium">Lift · n/arm</th><th className="font-medium">Analytic</th><th className="font-medium">Simulated</th><th className="font-medium">Mean lift if significant</th></tr></thead>
            <tbody>{v.binary_power.map((r: any, i: number) => (
              <tr key={i} className="border-t border-hair"><td className="py-1">{fmt.pct(r.relative_lift, 0)} · {fmt.int(r.n_per_arm)}</td><td>{fmt.pct(r.analytic_power, 1)}</td><td>{rate(r.empirical_power)}</td>
                <td>{fmt.signedPct(r.mean_rel_lift_when_significant, 1)}</td></tr>))}</tbody></table>
          <p className="mt-2 text-xs text-ink2">When power is low, significant estimates overstate the true lift (winner's curse).</p>
        </Card>
        <Card title="Peeking inflates false positives" subtitle={`A/A test analysed up to ${v.peeking.days} times, stopping at the first p < ${a}`} rows={peek}>
          <Bars data={peek} x="looks" series={[{ key: "rate", label: "False-positive rate" }]} format={(x) => fmt.pct(x, 0)} height={200} />
        </Card>
        <Card title="Multiple comparisons" subtitle={`${v.multiple_comparisons.independent_null_metrics} independent null metrics: chance of ≥1 false positive`}
              rows={[{ method: "uncorrected", ...v.multiple_comparisons.family_wise_error_uncorrected }, { method: "holm", ...v.multiple_comparisons.family_wise_error_holm }, { method: "bonferroni", ...v.multiple_comparisons.family_wise_error_bonferroni }]}>
          <Bars data={[{ m: "Uncorrected", r: v.multiple_comparisons.family_wise_error_uncorrected.rate }, { m: "Holm", r: v.multiple_comparisons.family_wise_error_holm.rate },
                       { m: "Bonferroni", r: v.multiple_comparisons.family_wise_error_bonferroni.rate }]} x="m" series={[{ key: "r", label: "Family-wise error" }]} format={(x) => fmt.pct(x, 0)} height={200} />
        </Card>
        <Card title="SRM detection power" subtitle={`${fmt.int(v.srm.n_total)} units, treatment exposures silently lost`} rows={v.srm.results.map((r: any) => ({ loss: r.treatment_logging_loss, detected_p001: r["detection_rate_p<0.001"].rate }))}>
          <DataTable rows={v.srm.results.map((r: any) => ({ treatment_logging_loss: fmt.pct(r.treatment_logging_loss, 1), "detected at p<0.001": rate(r["detection_rate_p<0.001"]) }))} />
        </Card>
        <Card title="CUPED" subtitle="Variance reduction should match ρ²" rows={v.cuped}>
          <DataTable rows={v.cuped.map((r: any) => ({ rho: r.rho_pre_post, lift: r.relative_lift, variance_reduction: r.mean_variance_reduction, theory: r.theoretical_variance_reduction,
            unadjusted: rate(r.power_unadjusted ?? r.false_positive_unadjusted), cuped: rate(r.power_cuped ?? r.false_positive_cuped) }))} />
        </Card>
        <Card title="Skewed revenue metric (Welch t-test)" rows={v.continuous_skewed}>
          <DataTable rows={v.continuous_skewed.map((r: any) => ({ n_per_arm: r.n_per_arm, lift: r.relative_lift, rejection_rate: rate(r.false_positive ?? r.empirical_power), ci_coverage: rate(r.ci_coverage) }))} />
        </Card>
        <Card title="Assignment hash">
          <dl className="grid grid-cols-2 gap-1 text-sm tabular">
            <dt className="text-ink2">Units hashed</dt><dd>{fmt.int(v.assignment.units)}</dd>
            <dt className="text-ink2">Throughput</dt><dd>{fmt.int(v.assignment.hash_throughput_per_s)} / s</dd>
            <dt className="text-ink2">Bucket uniformity χ² p</dt><dd>{fmt.p(v.assignment.bucket_uniformity_chi2_p_100_bins)}</dd>
            <dt className="text-ink2">Cross-experiment independence p</dt><dd>{fmt.p(v.assignment.cross_experiment_independence.chi2_p)}</dd>
            <dt className="text-ink2">Re-assignment identical</dt><dd>{String(v.assignment.deterministic_reassignment_identical)}</dd>
          </dl>
        </Card>
      </div>
    </div>
  );
}
