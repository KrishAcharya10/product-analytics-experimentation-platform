import { useState } from "react";
import { fmt, post, useApi } from "../api";
import { Bars, TimeLines } from "../components/charts";
import { Card, DataTable, ErrorBox, Loading, Note, PageHeader } from "../components/ui";
import { MUTED, SERIES } from "../theme";

export default function Churn() {
  const r = useApi("/v1/ml/churn");
  const [training, setTraining] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const train = async () => {
    setTraining(true); setErr(null);
    try { await post("/v1/ml/churn/train", {}); r.reload(); } catch (e: any) { setErr(e.message); } finally { setTraining(false); }
  };
  const d = r.data;
  const calibrated = d?.models.filter((m: any) => m.calibration_curve) ?? [];
  const calRows = calibrated.length ? calibrated[0].calibration_curve.map((_: any, i: number) => ({
    bin: `D${i + 1}`, perfect: calibrated[0].calibration_curve[i].mean_predicted,
    ...Object.fromEntries(calibrated.map((m: any) => [m.model, m.calibration_curve[i]?.observed_rate])),
  })) : [];

  return (
    <>
      <PageHeader title="Churn prediction (ML extension)"
                  description="Which currently-active users will go inactive? Trained on past snapshots, evaluated on a later, non-overlapping snapshot so no future information leaks into training.">
        <button className="btn" disabled={training} onClick={train}>{training ? "Training…" : "Retrain models"}</button>
      </PageHeader>
      {err && <ErrorBox error={err} />}
      {r.error && <Note tone="warn">{r.error}</Note>}
      {!d && !r.error && <Loading />}
      {d && (
        <div className="space-y-4">
          <Card title="Task">
            <div className="grid gap-2 text-sm md:grid-cols-3">
              <p className="md:col-span-3">{d.task}</p>
              <p><span className="label">Train snapshots</span><br />{d.snapshots.train_cutoffs.join(", ")}</p>
              <p><span className="label">Validation / test</span><br />{d.snapshots.validation_cutoff} / {d.snapshots.test_cutoff}</p>
              <p><span className="label">Rows (train / test)</span><br />{fmt.int(d.sizes.train_refit)} / {fmt.int(d.sizes.test)} · churn rate {fmt.pct(d.base_rate.train)} / {fmt.pct(d.base_rate.test)}</p>
            </div>
          </Card>
          <Card title="Model comparison on the held-out test snapshot" subtitle={`Best by PR-AUC: ${d.best_model_by_pr_auc}. Thresholds chosen on validation, not test.`} rows={d.models}>
            <DataTable rows={d.models.map((m: any) => ({ model: m.model, roc_auc: m.roc_auc, pr_auc: m.pr_auc, precision: m.precision, recall: m.recall, f1: m.f1, brier: m.brier, ece: m.ece }))} />
            <p className="mt-2 text-xs text-ink2">PR-AUC of a random model equals the base rate ({fmt.pct(d.base_rate.test)}). The recency heuristic is the bar a model must clear to be worth deploying.</p>
          </Card>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Calibration" subtitle="Observed churn rate vs mean predicted probability per decile; on the diagonal = calibrated" rows={calRows}>
              <TimeLines data={calRows} x="bin" format={(v) => fmt.pct(v, 0)} yDomain={[0, 1]}
                         series={[{ key: "perfect", label: "Perfect calibration", color: MUTED },
                                  ...calibrated.map((m: any, i: number) => ({ key: m.model, label: m.model, color: SERIES[i] }))]} />
            </Card>
            <Card title="Permutation importance (test set)" subtitle="Drop in PR-AUC when the feature is shuffled; predictive reliance, not causal effect" rows={d.permutation_importance}>
              <Bars data={d.permutation_importance.slice(0, 12)} x="feature" layout="horizontal" height={320} series={[{ key: "importance", label: "PR-AUC drop" }]} format={(v) => v.toFixed(3)} />
            </Card>
          </div>
          <Note>{d.interpretation}</Note>
        </div>
      )}
    </>
  );
}
