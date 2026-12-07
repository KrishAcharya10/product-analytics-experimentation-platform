"""Experiment analysis: validity checks → metric tests → multiplicity → decision.

The recommendation is deliberately conservative. A p-value below alpha is *not*
sufficient to ship. The analysis first establishes that the comparison is valid
(no sample ratio mismatch, exposure logging consistent with deterministic
assignment, planned sample size and runtime reached, no repeated interim looks
treated as final), then evaluates the primary metric with multiplicity control,
then checks guardrails for harm, and reports caveats that a human must weigh.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.analytics.common import clean
from app.experiments import power as pw
from app.experiments.assignment import VariantSpec, assign
from app.experiments.metrics import METRICS, MetricDef, unit_metrics
from app.experiments.service import get_experiment
from app.experiments.stats import (TestResult, adjust_pvalues, binary_test, bootstrap_mean_diff_ci, continuous_test,
                                   cuped_adjust, ratio_test, srm_test)

SRM_THRESHOLD = 0.001
EXPOSURE_MISMATCH_THRESHOLD = 0.01


def _test(m: MetricDef, c: pd.DataFrame, t: pd.DataFrame, alpha: float, use_cuped: bool) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if m.kind == "binary":
        r: TestResult = binary_test(int(c[m.column].sum()), len(c), int(t[m.column].sum()), len(t), alpha)
    elif m.kind == "ratio":
        if c[m.denominator].sum() == 0 or t[m.denominator].sum() == 0:
            return {"metric": m.key, "error": "no denominator events in one of the groups"}
        r = ratio_test(c[m.column], c[m.denominator], t[m.column], t[m.denominator], alpha)
    else:
        y_c, y_t = c[m.column].to_numpy(float), t[m.column].to_numpy(float)
        r = continuous_test(y_c, y_t, alpha)
        lo, hi = bootstrap_mean_diff_ci(y_c, y_t, alpha, n_boot=1000)
        extra["bootstrap_ci"] = [lo, hi]
        if use_cuped and m.covariate:
            both = pd.concat([c, t])
            y_adj, theta, vr = cuped_adjust(both[m.column].to_numpy(float), both[m.covariate].to_numpy(float))
            if vr > 0.01:
                adj_c, adj_t = y_adj[: len(c)], y_adj[len(c):]
                rc = continuous_test(adj_c, adj_t, alpha, f"CUPED with pre-exposure {m.covariate}: θ={theta:.3f}, "
                                                          f"variance reduced {vr:.1%}")
                # Relative lift should stay relative to the unadjusted control mean.
                rc.control_value, rc.treatment_value = float(y_c.mean()), float(y_t.mean())
                rc.relative_lift = rc.difference / y_c.mean() if y_c.mean() else None
                if rc.relative_lift is not None:
                    half = (rc.ci_high - rc.ci_low) / 2 / y_c.mean()
                    rc.rel_ci_low, rc.rel_ci_high = rc.relative_lift - half, rc.relative_lift + half
                rc.method = "Welch t-test on CUPED-adjusted values"
                extra["unadjusted"] = r.as_dict()
                extra["cuped"] = {"theta": theta, "variance_reduction": vr, "covariate": m.covariate}
                r = rc
    out = {"metric": m.key, "label": m.label, "kind": m.kind, "direction": m.direction, **r.as_dict(), **extra}
    good = r.difference > 0 if m.direction == "increase" else r.difference < 0
    out["effect_direction"] = "good" if good else ("bad" if r.difference != 0 else "none")
    return out


def _guardrail_status(res: dict[str, Any], margin: float) -> tuple[str, str]:
    """Harm check on the relative lift CI with a non-inferiority margin.
    For a metric where higher is good, 'fail' if the whole CI is below 0 (significant harm);
    'pass' if the CI lower bound is above −margin (harm larger than the margin is ruled out);
    otherwise 'inconclusive'. Mirrored for metrics where lower is good."""
    lo, hi = res.get("rel_ci_low"), res.get("rel_ci_high")
    if lo is None or hi is None:
        return "inconclusive", "relative interval unavailable"
    if res["direction"] == "increase":
        if hi < 0:
            return "fail", f"significant degradation (relative CI [{lo:.2%}, {hi:.2%}] entirely below 0)"
        if lo > -margin:
            return "pass", f"degradation worse than −{margin:.0%} ruled out"
    else:
        if lo > 0:
            return "fail", f"significant increase in a metric that should not increase (CI [{lo:.2%}, {hi:.2%}])"
        if hi < margin:
            return "pass", f"increase worse than +{margin:.0%} ruled out"
    return "inconclusive", f"CI [{lo:.2%}, {hi:.2%}] cannot rule out harm beyond the ±{margin:.0%} margin"


def _trend(cohorts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Inverse-variance weighted slope of the effect across exposure weeks."""
    pts = [(c["week"], c["difference"], c["se"]) for c in cohorts if c["se"] and c["se"] > 0]
    if len(pts) < 3:
        return None
    x = np.array([p[0] for p in pts], float)
    y = np.array([p[1] for p in pts], float)
    w = 1 / np.array([p[2] for p in pts], float) ** 2
    xb, yb = np.average(x, weights=w), np.average(y, weights=w)
    sxx = np.sum(w * (x - xb) ** 2)
    slope = float(np.sum(w * (x - xb) * (y - yb)) / sxx)
    se = float(1 / math.sqrt(sxx))
    from scipy import stats
    return {"slope_per_week": slope, "se": se, "p_value": float(2 * stats.norm.sf(abs(slope / se)))}


def _by_exposure_week(m: MetricDef, df: pd.DataFrame, control: str, treatment: str, start: datetime) -> list[dict[str, Any]]:
    if m.kind == "ratio":
        return []
    d = df[df["variant_key"].isin([control, treatment])].copy()
    d["week"] = ((pd.to_datetime(d["first_exposure_at"], utc=True) - pd.Timestamp(start)).dt.days // 7).clip(lower=0)
    out = []
    for wk, g in d.groupby("week"):
        c, t = g[g["variant_key"] == control][m.column], g[g["variant_key"] == treatment][m.column]
        if len(c) < 30 or len(t) < 30:
            continue
        diff = t.mean() - c.mean()
        se = math.sqrt(c.var(ddof=1) / len(c) + t.var(ddof=1) / len(t))
        out.append({"week": int(wk), "n_control": len(c), "n_treatment": len(t), "control": float(c.mean()),
                    "treatment": float(t.mean()), "difference": float(diff), "se": se,
                    "ci_low": float(diff - 1.96 * se), "ci_high": float(diff + 1.96 * se)})
    return out


def _cumulative(m: MetricDef, df: pd.DataFrame, control: str, treatment: str) -> list[dict[str, Any]]:
    if m.kind == "ratio":
        return []
    d = df[df["variant_key"].isin([control, treatment])].copy()
    d["day"] = pd.to_datetime(d["first_exposure_at"], utc=True).dt.floor("D")
    out = []
    for day in sorted(d["day"].unique()):
        g = d[d["day"] <= day]
        c, t = g[g["variant_key"] == control][m.column], g[g["variant_key"] == treatment][m.column]
        if len(c) < 30 or len(t) < 30:
            continue
        diff = t.mean() - c.mean()
        se = math.sqrt(c.var(ddof=1) / len(c) + t.var(ddof=1) / len(t))
        out.append({"date": pd.Timestamp(day).date().isoformat(), "n": int(len(g)), "difference": float(diff),
                    "ci_low": float(diff - 1.96 * se), "ci_high": float(diff + 1.96 * se),
                    "relative_lift": float(diff / c.mean()) if c.mean() else None})
    return out


def analyze_experiment(conn: Connection, experiment_id: str, as_of: datetime | None = None,
                       use_cuped: bool = True, persist: bool = True) -> dict[str, Any]:
    e = get_experiment(conn, experiment_id)
    now = as_of or datetime.now(timezone.utc)
    variants = e["variants"]
    control = next(v["key"] for v in variants if v["is_control"])
    treatments = [v["key"] for v in variants if not v["is_control"]]
    alpha = e["alpha"]
    start = pd.Timestamp(e["started_at"] or e["planned_start"] or now).to_pydatetime()
    end_candidates = [x for x in (e["ended_at"], now) if x is not None]
    analysis_end = pd.Timestamp(min(pd.Timestamp(x) for x in end_candidates)).to_pydatetime()
    warnings: list[dict[str, str]] = []
    checks: dict[str, Any] = {}

    df = unit_metrics(conn, experiment_id, analysis_end, e["metric_window_days"])
    base = {"experiment": {k: e[k] for k in ("experiment_id", "name", "hypothesis", "status", "primary_metric",
                                              "secondary_metrics", "guardrail_metrics", "alpha", "power", "mde_relative",
                                              "started_at", "ended_at", "planned_end", "metric_window_days", "variants")},
            "analysed_at": now, "analysis_window_end": analysis_end, "control": control, "treatments": treatments}
    if df.empty:
        return clean({**base, "recommendation": "no_data", "reasons": ["no exposed units yet"], "warnings": [],
                      "checks": {}, "results": {}})

    # ---------------------------------------------------------------- validity checks
    known = {v["key"] for v in variants}
    unknown = df[~df["variant_key"].isin(known)]
    if len(unknown):
        warnings.append({"code": "unknown_variant", "severity": "high",
                         "message": f"{len(unknown)} units logged exposures to variants not in the configuration; excluded"})
        df = df[df["variant_key"].isin(known)]
    weights = [v["weight"] for v in variants]
    counts = [int((df["variant_key"] == v["key"]).sum()) for v in variants]
    srm = srm_test(counts, weights)
    srm["variants"] = [v["key"] for v in variants]
    srm["threshold"] = SRM_THRESHOLD
    srm["detected"] = srm["p_value"] < SRM_THRESHOLD
    checks["sample_ratio_mismatch"] = srm
    if srm["detected"]:
        warnings.append({"code": "srm", "severity": "critical",
                         "message": f"Sample ratio mismatch (χ² p = {srm['p_value']:.2e}). Observed split "
                                    f"{[round(s, 4) for s in srm['observed_share']]} vs expected "
                                    f"{[round(s, 4) for s in srm['expected_share']]}. Results are not trustworthy until the cause "
                                    f"(exposure logging, bot filtering, redirects, eligibility) is found."})

    # Exposure logging vs deterministic assignment
    specs = [VariantSpec(v["key"], v["weight"]) for v in variants]
    expected = df["unit_id"].map(lambda u: assign(experiment_id, u, specs, e["traffic_fraction"]).variant)
    mismatch = int((expected != df["variant_key"]).sum())
    conflicts = int((df["n_variant_conflicts"] > 0).sum())
    pre_start = int((pd.to_datetime(df["first_exposure_at"], utc=True) < pd.Timestamp(start)).sum()) if e["started_at"] else 0
    checks["exposure_integrity"] = {
        "exposed_units": int(len(df)), "variant_mismatch_vs_hash": mismatch, "mismatch_rate": mismatch / len(df),
        "units_with_conflicting_variants": conflicts, "exposures_before_start": pre_start,
        "mean_exposures_per_unit": float(df["n_exposures"].mean()),
    }
    if mismatch / len(df) > EXPOSURE_MISMATCH_THRESHOLD:
        warnings.append({"code": "exposure_mismatch", "severity": "critical",
                         "message": f"{mismatch / len(df):.1%} of units logged a variant different from their deterministic "
                                    "assignment: exposure tracking is incorrect."})
    if conflicts:
        warnings.append({"code": "variant_conflicts", "severity": "medium",
                         "message": f"{conflicts} units were exposed to more than one variant (kept first exposure; intent-to-treat)."})
    assigned = conn.execute(text("SELECT variant_key, count(*) FROM exp.assignments WHERE experiment_id = :id GROUP BY 1"),
                            {"id": experiment_id}).all()
    if assigned:
        a_counts = {k: n for k, n in assigned}
        checks["assignment_to_exposure"] = [{"variant": v["key"], "assigned": a_counts.get(v["key"], 0),
                                             "exposed": c, "exposure_rate": (c / a_counts[v["key"]]) if a_counts.get(v["key"]) else None}
                                            for v, c in zip(variants, counts)]

    # Runtime and peeking
    runtime_days = (analysis_end - start).total_seconds() / 86400
    checks["runtime_days"] = runtime_days
    if runtime_days < e["min_runtime_days"]:
        warnings.append({"code": "short_runtime", "severity": "high",
                         "message": f"Ran {runtime_days:.1f} days < minimum {e['min_runtime_days']}: weekly cycles and "
                                    "novelty effects are not averaged out."})
    prior_looks = conn.execute(text("SELECT count(*) FROM exp.analysis_runs WHERE experiment_id = :id AND experiment_status = 'running'"),
                               {"id": experiment_id}).scalar()
    checks["interim_looks"] = int(prior_looks) + (1 if e["status"] == "running" else 0)
    if e["status"] == "running":
        warnings.append({"code": "peeking", "severity": "high",
                         "message": f"Interim look #{checks['interim_looks']} on a fixed-horizon design. Stopping as soon as "
                                    "p < α inflates the false-positive rate (≈4–5× with daily looks, see STATISTICAL_VALIDATION.md). "
                                    "Decide only at the planned sample size / end date."})

    # ---------------------------------------------------------------- metric tests
    groups = {k: df[df["variant_key"] == k] for k in known}
    c_df = groups[control]
    results: dict[str, Any] = {"primary": [], "secondary": [], "guardrails": []}
    for role, keys in (("primary", [e["primary_metric"]]), ("secondary", e["secondary_metrics"]),
                       ("guardrails", e["guardrail_metrics"])):
        for mk in keys:
            m = METRICS[mk]
            for tv in treatments:
                if len(c_df) < 2 or len(groups[tv]) < 2:
                    continue
                r = _test(m, c_df, groups[tv], alpha, use_cuped)
                r["treatment_variant"] = tv
                results[role].append(r)

    # Multiplicity: Holm across treatment arms for the primary metric; Holm across all secondary comparisons.
    for role in ("primary", "secondary"):
        rs = [r for r in results[role] if "p_value" in r]
        for r, p_adj in zip(rs, adjust_pvalues([r["p_value"] for r in rs], "holm")):
            r["p_value_adjusted"] = p_adj
            r["significant"] = p_adj < alpha
    for r in results["guardrails"]:
        if "p_value" in r:
            r["status"], r["status_reason"] = _guardrail_status(r, e["guardrail_margin"])
    n_tests = sum(len(v) for v in results.values())
    if n_tests > 3:
        warnings.append({"code": "multiple_comparisons", "severity": "medium",
                         "message": f"{n_tests} metric × variant comparisons. Primary and secondary p-values are Holm-adjusted; "
                                    "secondary metrics are exploratory and should not drive the decision on their own."})

    # ---------------------------------------------------------------- power & sample size
    pm = METRICS[e["primary_metric"]]
    power_info: dict[str, Any] = {"metric": pm.key}
    n_c = len(c_df)
    n_t_min = min(len(groups[t]) for t in treatments)
    alpha_eff = alpha / len(treatments)  # Bonferroni planning bound across arms
    try:
        if pm.kind == "binary":
            base_rate = e["baseline_rate"] or float(c_df[pm.column].mean())
            plan = pw.sample_size_proportions(base_rate, mde_rel=e["mde_relative"], alpha=alpha_eff, power=e["power"])
            power_info.update({"baseline": base_rate, "required_per_variant": plan["n_control"],
                               "achieved_power_at_planned_mde": pw.power_proportions(base_rate, base_rate * (1 + e["mde_relative"]), n_c, n_t_min, alpha_eff),
                               "detectable_mde_relative": pw.mde_proportions(base_rate, n_c, n_t_min, alpha_eff, e["power"]) / base_rate})
        elif pm.kind == "continuous":
            mean, sd = float(c_df[pm.column].mean()), float(c_df[pm.column].std(ddof=1))
            if mean > 0 and sd > 0:
                plan = pw.sample_size_means(sd, mean * e["mde_relative"], alpha_eff, e["power"])
                power_info.update({"baseline": mean, "sd": sd, "required_per_variant": plan["n_control"],
                                   "achieved_power_at_planned_mde": pw.power_means(sd, mean * e["mde_relative"], n_c, n_t_min, alpha_eff),
                                   "detectable_mde_relative": pw.mde_means(sd, n_c, n_t_min, alpha_eff, e["power"]) / mean})
    except ValueError as exc:
        power_info["error"] = str(exc)
    power_info["n_per_variant"] = {k: len(g) for k, g in groups.items()}
    power_info["note"] = ("required sample is for the configured relative MDE at the configured power; "
                          "with >1 treatment the per-comparison α is Bonferroni-adjusted for planning; "
                          "CUPED variance reduction (if applied) makes this conservative")
    checks["power"] = power_info
    underpowered = power_info.get("required_per_variant") is not None and n_t_min < power_info["required_per_variant"]
    if underpowered:
        warnings.append({"code": "insufficient_sample", "severity": "high",
                         "message": f"{n_t_min:,} units in the smallest arm vs {power_info['required_per_variant']:,} required to detect "
                                    f"a {e['mde_relative']:.0%} relative effect with {e['power']:.0%} power. A non-significant result "
                                    f"is not evidence of no effect; a significant one is more likely to overstate the true effect."})

    # ---------------------------------------------------------------- stability over time (novelty)
    first_t = treatments[0]
    weekly = _by_exposure_week(pm, df, control, first_t, start)
    trend = _trend(weekly)
    checks["effect_by_exposure_week"] = {"treatment": first_t, "weeks": weekly, "trend": trend}
    overall_primary = results["primary"][0] if results["primary"] else None
    if trend and overall_primary and trend["p_value"] < 0.05 and np.sign(trend["slope_per_week"]) != np.sign(overall_primary["difference"]):
        warnings.append({"code": "novelty_effect", "severity": "medium",
                         "message": "The treatment effect shrinks across exposure weeks (weighted trend p = "
                                    f"{trend['p_value']:.3f}). Possible novelty effect: the long-run effect may be smaller."})
    cumulative = _cumulative(pm, df, control, first_t)

    # Standing caveats that always apply
    warnings.append({"code": "external_validity", "severity": "info",
                     "message": "Effects are estimated for the exposed population during the test window; seasonality, "
                                "traffic mix and long-term (learning / novelty) effects may differ after launch."})

    # ---------------------------------------------------------------- decision
    reasons: list[str] = []
    invalid = srm["detected"] or checks["exposure_integrity"]["mismatch_rate"] > EXPOSURE_MISMATCH_THRESHOLD
    sig_good = [r for r in results["primary"] if r.get("significant") and r["effect_direction"] == "good"]
    sig_bad = [r for r in results["primary"] if r.get("significant") and r["effect_direction"] == "bad"]
    failed_guardrails = [r for r in results["guardrails"] if r.get("status") == "fail"]
    unclear_guardrails = [r for r in results["guardrails"] if r.get("status") == "inconclusive"]
    if invalid:
        rec = "invalid"
        reasons.append("validity check failed (sample ratio mismatch or exposure tracking); do not interpret metric results")
    elif e["status"] == "running":
        rec = "keep_running"
        reasons.append("experiment still running: fixed-horizon results are only valid at the planned end")
    elif sig_bad:
        rec = "do_not_ship"
        reasons.append(f"primary metric significantly worse for {[r['treatment_variant'] for r in sig_bad]}")
    elif sig_good and failed_guardrails:
        rec = "investigate_tradeoff"
        reasons.append(f"primary improved but guardrails failed: {[r['metric'] for r in failed_guardrails]}")
    elif sig_good:
        best = max(sig_good, key=lambda r: r["relative_lift"] or 0)
        rec = "ship_candidate"
        reasons.append(f"{best['treatment_variant']}: {best['label']} {best['relative_lift']:+.2%} relative "
                       f"(95% CI {best['rel_ci_low']:+.2%} to {best['rel_ci_high']:+.2%}), Holm-adjusted p = {best['p_value_adjusted']:.4f}")
        if underpowered:
            reasons.append("sample below plan: the estimate is likely inflated (winner's curse)")
        if unclear_guardrails:
            reasons.append(f"guardrails inconclusive: {[r['metric'] for r in unclear_guardrails]} — review before launch")
        if (best["rel_ci_low"] or 0) < e["mde_relative"] / 4:
            reasons.append("the interval includes effects too small to matter in practice; weigh against launch cost")
    else:
        rec = "no_detectable_effect"
        mde = power_info.get("detectable_mde_relative")
        reasons.append("no statistically significant difference on the primary metric"
                       + (f"; with this sample, effects smaller than ~{mde:.1%} relative could not reliably be detected" if mde else ""))
    result = clean({**base, "recommendation": rec, "reasons": reasons, "warnings": warnings, "checks": checks,
                    "results": results, "cumulative_primary": cumulative,
                    "causal_interpretation": ("Randomised assignment with passing validity checks supports a causal "
                                              "interpretation of the primary metric difference for the exposed population."
                                              if not invalid else
                                              "Validity checks failed: the difference cannot be interpreted causally.")})
    if persist:
        import json
        conn.execute(text("INSERT INTO exp.analysis_runs (experiment_id, experiment_status, recommendation, results)"
                          " VALUES (:e, :s, :r, CAST(:j AS jsonb))"),
                     {"e": experiment_id, "s": e["status"], "r": rec, "j": json.dumps(result, default=str)})
    return result
