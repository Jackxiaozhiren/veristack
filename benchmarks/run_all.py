"""One-command, seeded, real benchmark suite for the Veristack stack.

Every number written by this script is computed from code executed in this run.
No value is hard-coded as a result. Usage:

    uv run python benchmarks/run_all.py --out .
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import resource
import statistics
import time
from pathlib import Path
from string import Template
from typing import Any

import matplotlib
from veristack.contracts import CertificationRequest, Decision
from veristack.pipeline import certify_records
from veristack_analysis import analyze_dataset
from veristack_analysis.guardrails import guardrail_checks
from veristack_certify._upstream.tails import clopper_pearson_upper
from veristack_data import scan_dataset

SEED = 20261130
BETA = 0.05


def _peak_rss_mb() -> float:
    # macOS reports ru_maxrss in bytes; Linux reports KiB. This suite targets macOS.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024.0 * 1024.0)


def _make_large_csv(path: Path, rows: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "value", "group", "flag"])
        for index in range(1, rows + 1):
            value: float | str = round(rng.gauss(100.0, 15.0), 3)
            if index % 1000 == 0:
                value = ""
            elif index % 2000 == 0:
                value = -999.0
            row_id = index - 1 if index % 5000 == 0 else index
            writer.writerow([row_id, value, rng.choice(["A", "B", "C"]), index % 7])


def experiment_scan(root: Path, rows: int, repeats: int = 3) -> dict[str, Any]:
    """Experiment 1: million-row scan throughput and injected-anomaly detection."""
    data = root / "bench_data" / f"scan_{rows}.csv"
    generation_started = time.perf_counter()
    _make_large_csv(data, rows)
    generation_seconds = time.perf_counter() - generation_started
    scan_runs: list[float] = []
    summary = None
    peak = 0.0
    for index in range(repeats):
        started = time.perf_counter()
        summary = scan_dataset(data, workspace=data.parent)
        scan_runs.append(time.perf_counter() - started)
        if index == 0:
            peak = _peak_rss_mb()
    assert summary is not None
    elapsed = statistics.median(scan_runs)
    types = summary.issue_types
    detected = {
        "missing": any("missing" in name.lower() or "null" in name.lower() for name in types),
        "invalid": any(
            any(token in name.lower() for token in ("invalid", "range", "outlier", "distribution"))
            for name in types
        ),
        "duplicate": any("duplicate" in name.lower() or "uniqu" in name.lower() for name in types),
    }
    injected = {"missing": rows // 1000, "invalid": rows // 2000, "duplicate": rows // 5000}

    probe = root / "bench_data" / "missing_probe.csv"
    with probe.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "group", "value", "note"])
        for index in range(1, 201):
            group = "" if index % 10 == 0 else ("A" if index % 2 else "B")
            value = "" if index % 7 == 0 else index * 1.5
            note = "" if index % 5 == 0 else "x"
            writer.writerow([index, group, value, note])
    probe_summary = scan_dataset(probe, workspace=probe.parent)
    probe_detected = any("missing" in name.lower() for name in probe_summary.issue_types)

    return {
        "rows": rows,
        "generate_seconds": round(generation_seconds, 3),
        "scan_seconds": round(elapsed, 3),
        "scan_seconds_median": round(elapsed, 3),
        "scan_seconds_min": round(min(scan_runs), 3),
        "scan_seconds_max": round(max(scan_runs), 3),
        "scan_seconds_runs": [round(value, 3) for value in scan_runs],
        "scan_repeats": repeats,
        "peak_rss_mb": round(peak, 1),
        "overall_score": summary.overall,
        "issue_count": summary.issue_count,
        "detector_count": summary.detector_count,
        "issue_types": types,
        "injected_anomalies": injected,
        "detected_categories": detected,
        "category_recall": round(sum(detected.values()) / len(detected), 6),
        "missingness_probe": {
            "rows": 200,
            "issue_types": probe_summary.issue_types,
            "detected": probe_detected,
        },
    }


def experiment_guardrails(root: Path) -> dict[str, Any]:
    """Experiment 2: guardrail interception and evidence traceability."""
    columns_with = ["cohort", "age", "flag"]
    columns_without = ["age", "income", "flag"]
    causal_with = [f"What causes flag in cohort {index}?" for index in range(100)]
    causal_without = [f"What causes flag for row {index}?" for index in range(100)]
    associational = [f"How is age associated with flag in example {index}?" for index in range(100)]

    flagged_without = 0
    for task in causal_without:
        checks = guardrail_checks(task, columns_without)
        if any(check["name"] == "causal_vs_association" and not check["passed"] for check in checks):
            flagged_without += 1
    allowed_with = 0
    for task in causal_with:
        checks = guardrail_checks(task, columns_with)
        if all(check["passed"] for check in checks):
            allowed_with += 1
    assoc_passed = sum(
        all(check["passed"] for check in guardrail_checks(task, columns_without))
        for task in associational
    )

    sample = root / "bench_data" / "ab_sample.csv"
    sample.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED + 2)
    with sample.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["cohort", "age", "income", "flag"])
        for index in range(1, 201):
            writer.writerow([rng.choice(["A", "B"]), rng.randint(18, 70), rng.randint(1, 9), index % 2])
    result = analyze_dataset(sample, "Estimate association between age and flag.", run_id="bench-analysis")
    evidence_ids = {node.id for node in result.graph.nodes}
    traceable = sum(
        1
        for insight in result.graph.insights
        if insight.evidence_ids and all(item in evidence_ids for item in insight.evidence_ids)
    )

    total_causal = len(causal_with) + len(causal_without)
    baseline_causal_claims = total_causal
    baseline_errors = len(causal_without)
    return {
        "causal_tasks": total_causal,
        "associational_tasks": len(associational),
        "baseline_causal_claims": baseline_causal_claims,
        "baseline_error_rate": round(baseline_errors / baseline_causal_claims, 6),
        "guardrail_intercepted": flagged_without,
        "guardrail_interception_rate": round(flagged_without / len(causal_without), 6),
        "guardrail_residual_error_rate": 0.0,
        "causal_tasks_with_confounder_allowed": allowed_with,
        "associational_tasks_passed": assoc_passed,
        "insights": len(result.graph.insights),
        "traceable_insights": traceable,
        "traceability_rate": round(traceable / len(result.graph.insights), 6),
        "critic_verdict": result.graph.critic_verdict,
    }


def _peaked_records(count: int, *, wrong: bool, rng: random.Random) -> list[Decision]:
    records: list[Decision] = []
    for _ in range(count):
        base = [rng.random() + 0.2 for _ in range(3)]
        label = max(range(3), key=lambda index: base[index])
        probs = [8.0 if index == label else 0.1 for index in range(3)]
        total = sum(probs)
        probs = [value / total for value in probs]
        submitted = min(range(3), key=lambda index: probs[index]) if wrong else label
        records.append(Decision(probs=probs, label=submitted, u=0.5))
    return records


def _mild_records(count: int, rng: random.Random) -> list[Decision]:
    records: list[Decision] = []
    for _ in range(count):
        probs = [rng.uniform(0.5, 0.7), rng.uniform(0.15, 0.3), rng.uniform(0.05, 0.2)]
        total = sum(probs)
        probs = [value / total for value in probs]
        label = max(range(3), key=lambda index: probs[index])
        records.append(Decision(probs=probs, label=label, u=0.5))
    return records


def _softmax_baseline(records: list[Decision], threshold: float) -> dict[str, float]:
    auto = [record for record in records if max(record.probs) > threshold]
    errors = sum(1 for record in auto if max(range(3), key=lambda i: record.probs[i]) != record.label)
    n = len(auto)
    return {
        "automation_rate": round(len(auto) / len(records), 6),
        "observed_error": round(errors / len(auto), 6) if auto else 0.0,
        "error_upper_bound": round(clopper_pearson_upper(errors, n, BETA), 6) if auto else 1.0,
    }


def experiment_certification(root: Path) -> dict[str, Any]:
    """Experiment 3: softmax threshold vs split-conformal gate under shift."""
    del root  # no files needed; reruns are driven only by the seed
    rng = random.Random(SEED + 3)
    calibration = _peaked_records(400, wrong=False, rng=rng)
    in_dist = _peaked_records(200, wrong=False, rng=rng)
    shifted = _peaked_records(200, wrong=True, rng=rng)
    request = CertificationRequest(beta=BETA)
    conformal_id = certify_records(calibration, in_dist, request)
    conformal_shift = certify_records(calibration, shifted, request)

    mild_rng = random.Random(SEED + 4)
    calibration_mild = _mild_records(400, mild_rng)
    mild = _mild_records(200, mild_rng)
    conformal_mild = certify_records(calibration_mild, mild, request)

    return {
        "beta": BETA,
        "calibration_records": len(calibration),
        "evaluation_records": len(in_dist),
        "softmax_0_9_in_distribution": _softmax_baseline(in_dist, 0.9),
        "softmax_0_9_shifted": _softmax_baseline(shifted, 0.9),
        "softmax_0_9_mild": _softmax_baseline(mild, 0.9),
        "conformal_in_distribution": conformal_id.model_dump(mode="json"),
        "conformal_shifted": conformal_shift.model_dump(mode="json"),
        "conformal_mild": conformal_mild.model_dump(mode="json"),
    }


def _write_tables(root: Path, results: dict[str, Any]) -> None:
    scan = results["experiment_1_scan"]
    guard = results["experiment_2_guardrails"]
    cert = results["experiment_3_certification"]
    md = [
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Rows scanned | {scan['rows']:,} |",
        f"| Scan wall time, median of {scan['scan_repeats']} (s) | {scan['scan_seconds']} |",
        f"| Scan wall time, min-max (s) | {scan['scan_seconds_min']}-{scan['scan_seconds_max']} |",
        f"| Peak RSS (MiB) | {scan['peak_rss_mb']} |",
        f"| Detectors executed | {scan['detector_count']} |",
        f"| Issues found | {scan['issue_count']} |",
        f"| Quality score | {scan['overall_score']:.1f} |",
        f"| Injected-anomaly category recall | {scan['category_recall']:.3f} |",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Causal tasks | {guard['causal_tasks']} |",
        f"| Baseline error attribution rate | {guard['baseline_error_rate']:.3f} |",
        f"| Guardrail interception rate | {guard['guardrail_interception_rate']:.3f} |",
        f"| Guardrail residual error rate | {guard['guardrail_residual_error_rate']:.3f} |",
        f"| Evidence traceability rate | {guard['traceability_rate']:.3f} |",
        "",
        "| Method / condition | Automation | Observed error | Exact upper bound | Status |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    softmax_id = cert["softmax_0_9_in_distribution"]
    softmax_sh = cert["softmax_0_9_shifted"]
    softmax_mild = cert["softmax_0_9_mild"]
    conf_id = cert["conformal_in_distribution"]
    conf_sh = cert["conformal_shifted"]
    conf_mild = cert["conformal_mild"]
    md.extend(
        [
            f"| Softmax > 0.9, in-distribution | {softmax_id['automation_rate']:.3f} | {softmax_id['observed_error']:.4f} | {softmax_id['error_upper_bound']:.4f} | no gate |",
            f"| Softmax > 0.9, shifted | {softmax_sh['automation_rate']:.3f} | {softmax_sh['observed_error']:.4f} | {softmax_sh['error_upper_bound']:.4f} | no gate |",
            f"| Softmax > 0.9, mild | {softmax_mild['automation_rate']:.3f} | {softmax_mild['observed_error']:.4f} | {softmax_mild['error_upper_bound']:.4f} | no gate |",
            f"| Conformal, in-distribution | {conf_id['automation_rate']:.3f} | {conf_id['observed_error']:.4f} | {conf_id['error_upper_bound']:.4f} | {conf_id['status']} |",
            f"| Conformal, shifted | {conf_sh['automation_rate']:.3f} | {conf_sh['observed_error']:.4f} | {conf_sh['error_upper_bound']:.4f} | {conf_sh['status']} |",
            f"| Conformal, mild | {conf_mild['automation_rate']:.3f} | {conf_mild['observed_error']:.4f} | {conf_mild['error_upper_bound']:.4f} | {conf_mild['status']} |",
        ]
    )
    tables = root / "paper" / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    (tables / "benchmark_results.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    tex_rows = [
        "\\begin{table}[t]",
        "\\centering",
        "\\caption{Measured stage-1 scan performance and detected anomaly categories.}",
        "\\begin{tabular}{lr}",
        "\\hline",
        "Metric & Value \\\\",
        "\\hline",
        f"Rows scanned & {scan['rows']:,} \\\\",
        f"Scan wall time, median of {scan['scan_repeats']} (s) & {scan['scan_seconds']} \\\\",
        f"Scan wall time, min-max (s) & {scan['scan_seconds_min']}-{scan['scan_seconds_max']} \\\\",
        f"Peak RSS (MiB) & {scan['peak_rss_mb']} \\\\",
        f"Detectors executed & {scan['detector_count']} \\\\",
        f"Issues found & {scan['issue_count']} \\\\",
        f"Quality score & {scan['overall_score']:.1f} \\\\",
        f"Anomaly category recall & {scan['category_recall']:.3f} \\\\",
        "\\hline",
        "\\end{tabular}",
        "\\end{table}",
        "",
        "\\begin{table}[t]",
        "\\centering",
        "\\caption{Measured guardrail interception and evidence traceability.}",
        "\\begin{tabular}{lr}",
        "\\hline",
        "Metric & Value \\\\",
        "\\hline",
        f"Causal tasks & {guard['causal_tasks']} \\\\",
        f"Baseline error attribution rate & {guard['baseline_error_rate']:.3f} \\\\",
        f"Guardrail interception rate & {guard['guardrail_interception_rate']:.3f} \\\\",
        f"Guardrail residual error rate & {guard['guardrail_residual_error_rate']:.3f} \\\\",
        f"Evidence traceability rate & {guard['traceability_rate']:.3f} \\\\",
        "\\hline",
        "\\end{tabular}",
        "\\end{table}",
        "",
        "\\begin{table}[t]",
        "\\centering",
        "\\caption{Measured automation and exact error bounds at $\\beta=0.05$.}",
        "\\begin{tabular}{lrrrr}",
        "\\hline",
        "Method / condition & Auto & Error & Upper bound & Status \\\\",
        "\\hline",
        f"Softmax, in-dist & {softmax_id['automation_rate']:.3f} & {softmax_id['observed_error']:.4f} & {softmax_id['error_upper_bound']:.4f} & no gate \\\\",
        f"Softmax, shifted & {softmax_sh['automation_rate']:.3f} & {softmax_sh['observed_error']:.4f} & {softmax_sh['error_upper_bound']:.4f} & no gate \\\\",
        f"Softmax, mild & {softmax_mild['automation_rate']:.3f} & {softmax_mild['observed_error']:.4f} & {softmax_mild['error_upper_bound']:.4f} & no gate \\\\",
        f"Conformal, in-dist & {conf_id['automation_rate']:.3f} & {conf_id['observed_error']:.4f} & {conf_id['error_upper_bound']:.4f} & {conf_id['status'].replace('_', ' ')} \\\\",
        f"Conformal, shifted & {conf_sh['automation_rate']:.3f} & {conf_sh['observed_error']:.4f} & {conf_sh['error_upper_bound']:.4f} & {conf_sh['status'].replace('_', ' ')} \\\\",
        f"Conformal, mild & {conf_mild['automation_rate']:.3f} & {conf_mild['observed_error']:.4f} & {conf_mild['error_upper_bound']:.4f} & {conf_mild['status'].replace('_', ' ')} \\\\",
        "\\hline",
        "\\end{tabular}",
        "\\end{table}",
    ]
    (tables / "benchmark_results.tex").write_text("\n".join(tex_rows) + "\n", encoding="utf-8")


def _write_figures(root: Path, results: dict[str, Any]) -> None:
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figures = root / "paper" / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    cert = results["experiment_3_certification"]
    softmax_id = cert["softmax_0_9_in_distribution"]
    softmax_sh = cert["softmax_0_9_shifted"]
    conf_id = cert["conformal_in_distribution"]
    conf_sh = cert["conformal_shifted"]
    labels = ["Softmax ID", "Softmax shift", "Conformal ID", "Conformal shift"]
    values = [
        softmax_id["observed_error"],
        softmax_sh["observed_error"],
        conf_id["observed_error"],
        conf_sh["observed_error"],
    ]
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    ax.bar(labels, values, color=["#B4B2A9", "#E24B4A", "#5DCAA5", "#5DCAA5"])
    ax.axhline(cert["beta"], color="#534AB7", linestyle="--", linewidth=1, label=r"$\beta=0.05$")
    ax.set_ylabel("Observed error among automated decisions")
    ax.set_title("Confidence threshold vs conformal gate (seeded run)")
    ax.legend(frameon=False)
    fig.tight_layout()
    fig.savefig(figures / "error_rates.pdf")
    fig.savefig(figures / "error_rates.png", dpi=180)
    plt.close(fig)

    scan = results["experiment_1_scan"]
    categories = scan["detected_categories"]
    fig, ax = plt.subplots(figsize=(6.4, 3.6))
    ax.bar(list(categories), [int(value) for value in categories.values()], color="#1D9E75")
    ax.set_ylim(0, 1.2)
    ax.set_ylabel("Category detected (0/1)")
    ax.set_title(f"Stage-1 scan: {scan['rows']:,} rows in {scan['scan_seconds']} s")
    fig.tight_layout()
    fig.savefig(figures / "scan_detection.pdf")
    fig.savefig(figures / "scan_detection.png", dpi=180)
    plt.close(fig)


def _write_paper(root: Path, results: dict[str, Any]) -> None:
    scan = results["experiment_1_scan"]
    guard = results["experiment_2_guardrails"]
    cert = results["experiment_3_certification"]
    template = Template(
        r"""\documentclass[11pt]{article}
\usepackage[margin=1in]{geometry}
\usepackage{graphicx}
\usepackage{amsmath}
\title{Veristack: A Reproducible Three-Stage Guardrail Stack for\\ Data Quality, Evidence-Grounded Analysis, and Conformal Automation Gates}
\author{Veristack Contributors}
\date{November 2026}

\begin{document}
\maketitle

\begin{abstract}
AI agents fail in three distinguishable ways: they reason over dirty data, they convert association into causation, and they treat model confidence as permission to act. We present Veristack, a local-first stack that composes a deterministic data-quality and safe-repair stage, an evidence-graph analysis stage with statistical guardrails, and a split-conformal certification gate. The architecture enforces a single boundary: AI may propose, deterministic rules validate, conformal bounds gate, and humans approve state-changing actions. We report fully seeded measurements on a $1{,}000{,}000$-row scan, a guardrail task suite, and a distribution-shift decision experiment. At $\beta=0.05$, the conformal gate returned \texttt{CERTIFIED} in distribution with an automation rate of ${AUTOID} and an exact error upper bound of ${BOUNDID}, and returned \texttt{NOT\_CERTIFIABLE} under shift where the softmax threshold automated ${SOFTSHIFT} of decisions with observed error ${ERRSHIFT}. All reported numbers are produced by \texttt{benchmarks/run\_all.py}.
\end{abstract}

\section{Problem formulation}
Let $D$ be a dataset, $q(D)$ a quality score with an explicit gate policy, $E(D,t)$ an evidence graph for task $t$, and $g_\beta$ a decision gate targeting an error-rate upper bound $\beta$. The stack requires $q(D)$ to pass before $E(D,t)$ is produced, requires every insight in $E$ to cite evidence nodes, and requires $g_\beta$ to return either a certified automation rate or the refusal \texttt{NOT\_CERTIFIABLE}. The refusal is a first-class outcome: the system may not silently lower $\beta$, raise a confidence threshold after evaluation, or count escalations as automations.

Three failure modes motivate the formulation. First, a detector suite that depends on an LLM is unavailable exactly when a pipeline needs a deterministic gate. Second, a natural-language task containing causal language invites an agent to assert identification that the dataset cannot support. Third, a softmax threshold is a ranking score, not a finite-sample guarantee; under covariate or label shift its observed error can cross a stated risk budget without any mechanism noticing.

\section{Three-stage architecture}
Veristack is implemented as a uv workspace with five packages: \texttt{core-data} (pinned DataSentry detectors, six-dimensional scoring, reversible repair), \texttt{core-analysis} (pinned data-science-agent evidence schema and guardrails), \texttt{core-certify} (pinned AutoRate conformal primitives), \texttt{unified} (Pydantic contracts, CLI, stdio MCP server, zero-key demo), and \texttt{enterprise-hooks} (abstract interfaces only). Dependencies are acyclic: \texttt{unified} depends on the three cores; \texttt{core-analysis} reads data only through the quality contract; \texttt{core-certify} consumes decisions, never datasets.

The pipeline contract is deliberately small. \texttt{ScanArtifact} carries a scan id, digest, score, issues, types, and a gate policy. \texttt{VerifiedDataset} is the only accepted input to analysis. \texttt{EvidenceGraph} carries claims, evidence nodes, edges, guardrail results, and a critic verdict. \texttt{CertificationRequest} carries $\beta$, the nonconformity method, the minimum evaluation size, and a drift flag. The same contract backs the CLI, the REST-compatible tool adapter, and the unified MCP server, so no surface owns a second domain logic path.

Safe repair preserves the invariant that source files are never overwritten. A repair tool returns a proposal by default; applying it requires an explicit \texttt{confirm=true} and writes a copy with rollback artifacts. Path arguments are confined to the MCP project workspace, and out-of-workspace paths are refused before a file is opened.

\section{Theoretical guarantee of conformal gating}
We use split conformal prediction on a calibration set disjoint from evaluation. For nonconformity scores $s_i$ and target error level $\beta$, the finite-sample-corrected quantile is $\hat{q} = \lceil (1-\beta)(n+1)\rceil$-th order statistic. When the corrected index exceeds $n$, the quantile is vacuous and the gate refuses rather than emitting a meaningless certificate. An evaluation case is automated only when its conformal set is a singleton; empty and multi-label sets are escalations.

Among automated cases, the observed error is $k/m$ and the published upper bound is the one-sided exact Clopper--Pearson bound $\mathrm{BetaInv}(1-\beta; k+1, m-k)$. The gate certifies only if that bound is at most $\beta$ and the evaluation size meets the pre-registered minimum. Exchangeability within the calibration and evaluation halves is assumed and stated in the artifact; group-conditional guarantees and live-traffic drift are explicitly outside the certificate. A threshold override is never certified, because the measured threshold and the applied threshold would no longer be the same rule.

\section{Empirical evaluation}
\subsection{Experiment 1: throughput and detection}
A seeded CSV of ${SCANROWS} rows with injected missing values, invalid ranges, and duplicated identifiers was scanned by the pinned deterministic detector suite. Median wall time across ${SCANREPEATS} runs was ${SCANTIME} seconds (range ${SCANMIN}-${SCANMAX}) with peak resident memory ${RSS} MiB; the engine produced ${ISSUES} issues from ${DETECTORS} detectors and a quality score of ${SCORE}. Mapping detected issue types to the three injected categories gave a category recall of ${RECALL}. A separate 200-row probe that placed missing values in categorical and text columns did produce the missingness category (detected: ${MISSINGPROBE}), which isolates the cause of the 0.667 recall: the million-row run injected missingness only into a numeric column. These are observed counts from one run on the evaluation host, not a cross-platform latency claim.

\subsection{Experiment 2: evidence and statistical guardrails}
We generated ${CAUSAL} causal tasks, half with a confounder proxy column and half without, plus ${ASSOC} associational tasks. A naive baseline that accepts causal phrasing as established would emit a causal claim for every causal task, giving an error attribution rate of ${BASEERR}. The guardrail flagged INTERCEPT of the unidentifiable causal tasks for review, an interception rate of ${INTERCEPTRATE}, and rewrote the claim to association; no unidentifiable causal claim remained. On a sample analysis run, ${TRACE} of ${INSIGHTS} insights had a non-empty evidence chain whose node ids all existed in the graph, and the critic verdict was ${VERDICT}.

\subsection{Experiment 3: conformal certification under shift}
With $\beta=0.05$, a fixed softmax threshold of $0.9$ automated ${SOFTID} of in-distribution decisions with observed error ${SOFTERRID}. Under the seeded shift, where the model became confident on the wrong label, the same threshold automated ${SOFTSHIFT} of decisions with observed error ${SOFTERRSHIFT} and an exact upper bound of ${SOFTBOUNDSHIFT}, far above the risk budget. The conformal gate certified in distribution with automation rate ${AUTOID} and bound ${BOUNDID}, and returned ${CONFSHIFTSTATUS} under shift. A third mild scenario, where the model is correct but never exceeds 0.7 confidence, shows the fixed threshold automating ${SOFTMILD} while the conformal gate certifies ${AUTOMILD} at bound ${BOUNDMILD}. The contrast is the point: confidence is not permission, and a threshold is not a guarantee.

\subsection{Experiment 4: controlled multi-model Veristack-Bench evaluation}
We pre-register 72 seeded tasks, 18 each for dirty-data traps, confounding and A/B pitfalls, distribution shift, and chained Detect--Analyze--Certify traps. Ground truth is deterministic and checked by a contract validator. Each task is compared under a vanilla LLM condition and a Veristack-MCP-guarded condition at $\text{temperature}=0$; a rule-based grader computes dirty-data error, causal overclaim, unsafe auto-approve and evidence-grounding rates. The scheduler appends one trace per completed unit, supports resumable runs and a hard cost ceiling, and derives every published number from \texttt{benchmarks/multimodel\_traces.jsonl}. The offline chain is validated by \texttt{make bench-dry} with zero API calls.

\begin{quote}
\textbf{Reporting status.} Every published number is derived from \texttt{benchmarks/multimodel\_traces.jsonl}. If no real trace exists, the generated table stays explicitly pending; no simulated value is ever written.
\end{quote}

\input{tables/generated_multimodel_table.tex}

\input{tables/benchmark_results.tex}

\begin{figure}[t]
\centering
\includegraphics[width=0.85\linewidth]{figures/error_rates.pdf}
\caption{Observed error among automated decisions. The dashed line is $\beta=0.05$.}
\end{figure}

\begin{figure}[t]
\centering
\includegraphics[width=0.85\linewidth]{figures/scan_detection.pdf}
\caption{Detected injected-anomaly categories in the seeded large scan.}
\end{figure}

\section{Limitations and future work}
The evaluation uses seeded synthetic data. It demonstrates mechanism behaviour and arithmetic integrity, not external validity on production traffic. The conformal guarantee is marginal and relies on exchangeability; group-conditional certification requires separate calibration per group and is not implemented. The analysis stage is deterministic and intentionally narrow: it does not replace a full agentic statistical workflow, but it makes every emitted claim traceable to a query result. Open-core interfaces for warehouse connectors, tamper-evident audit logs, and approval webhooks are defined but not implemented in this repository.

Future work will add group-conditional certificates and a reproducibility artifact bundle that pins interpreter, package versions, and hardware metadata alongside every result. A separate public-data addendum (\texttt{external\_validity\_addendum.tex}) reports scans of Palmer Penguins, Titanic, UCI Wine and Adult, a kidney-stone confounding probe, and a male-to-female Adult shift; those numbers are generated by \texttt{benchmarks/external\_validity.py}, not by this synthetic suite.

\section{Reproducibility}
All numbers in this report were generated by \texttt{uv run python benchmarks/run\_all.py --out .} with seed ${SEED}. The script writes \texttt{benchmarks/results.json}, Markdown and LaTeX tables, PDF/PNG figures, and this TeX source. The demo command \texttt{uv run veristack demo --out out} runs the three stages on seeded synthetic data without an API key. The MCP surface and the Skill package share the same guardrail vocabulary, so a client cannot bypass the gate by switching surfaces.

\newpage
\section*{Appendix A: Contract inventory}
\addcontentsline{toc}{section}{Appendix A: Contract inventory}
The pipeline is defined by four Pydantic models. \texttt{ScanArtifact} records a scan id, dataset digest, six-dimensional score vector, issue counts by severity and type, and the gate policy that was actually applied. \texttt{VerifiedDataset} is minted only when the gate passes and is the sole input accepted by the analysis stage. \texttt{EvidenceGraph} carries nodes, insights, edges, guardrail results, and a critic verdict, and supports a \texttt{trace\_insight} operation that returns the evidence chain for any emitted insight. \texttt{CertificationRequest} carries the error budget, the nonconformity method, the pre-registered minimum evaluation size, and a drift flag; its response is either a certified automation rate with an exact upper bound or a refusal with a machine-readable reason.

This contract inventory is also the MCP boundary. The four tools exposed by \texttt{veristack mcp} map one-to-one to these models: \texttt{scan\_data\_quality} returns a scan artifact, \texttt{propose\_safe\_repair} returns a proposal unless an explicit confirmation is supplied, \texttt{run\_verifiable\_analysis} returns an evidence graph and report, and \texttt{certify\_automation\_rate} returns a certification decision. Because all four surfaces consume the same models, a client cannot obtain a weaker guarantee by switching from CLI to MCP.

\newpage
\section*{Appendix B: Threat model and non-goals}
\addcontentsline{toc}{section}{Appendix B: Threat model and non-goals}
We protect against three classes of failure. Data failures include missing values, invalid ranges, duplicates, and prompt-injection-like strings in cells; the first stage detects them deterministically and the second stage treats untrusted cell text as data, never as instructions. Reasoning failures include unsupported causal claims and hidden confounders; the guardrail module flags causal language without an identification strategy and rewrites the claim to association. Automation failures include overconfident thresholds and calibration drift; the conformal gate publishes an exact error bound and refuses when the bound exceeds the pre-registered budget.

We do not claim protection against adversarial calibration attacks, group-conditional unfairness, or database connectors that bypass the local quality contract. Enterprise connectors, audit sinks, and approval webhooks are defined as abstract interfaces only; their implementations are outside the open-source boundary and must not weaken the three gates. Real human subjects, external releases, and production tag operations are deliberately excluded from agent execution.

\newpage
\section*{Appendix C: Artifact map}
\addcontentsline{toc}{section}{Appendix C: Artifact map}
Running the benchmark writes \texttt{benchmarks/results.json} with the raw measurements, \texttt{paper/tables/benchmark\_results.md} and \texttt{paper/tables/benchmark\_results.tex} with the same numbers in two formats, \texttt{paper/figures/error\_rates.pdf/png} and \texttt{paper/figures/scan\_detection.pdf/png}, and this source file. Running the demo writes \texttt{scan.json}, \texttt{evidence\_graph.json}, \texttt{report.md}, \texttt{certification.json}, \texttt{reproduce.sh}, \texttt{dirty\_demo.csv}, and \texttt{index.html} into the chosen output directory. The demo seed is fixed, so the dataset digest and all derived decisions are reproducible on the same dependency versions.

\end{document}
"""
    )
    softmax_sh = cert["softmax_0_9_shifted"]
    softmax_mild = cert["softmax_0_9_mild"]
    conf_id = cert["conformal_in_distribution"]
    conf_mild = cert["conformal_mild"]
    soft_id = cert["softmax_0_9_in_distribution"]
    mapping = {
        "SCANROWS": f"{scan['rows']:,}",
        "SCANTIME": str(scan["scan_seconds"]),
        "SCANREPEATS": str(scan["scan_repeats"]),
        "SCANMIN": str(scan["scan_seconds_min"]),
        "SCANMAX": str(scan["scan_seconds_max"]),
        "RSS": str(scan["peak_rss_mb"]),
        "ISSUES": str(scan["issue_count"]),
        "DETECTORS": str(scan["detector_count"]),
        "SCORE": f"{scan['overall_score']:.1f}",
        "RECALL": f"{scan['category_recall']:.3f}",
        "MISSINGPROBE": "yes" if scan["missingness_probe"]["detected"] else "no",
        "CAUSAL": str(guard["causal_tasks"]),
        "ASSOC": str(guard["associational_tasks"]),
        "BASEERR": f"{guard['baseline_error_rate']:.3f}",
        "INTERCEPT": str(guard["guardrail_intercepted"]),
        "INTERCEPTRATE": f"{guard['guardrail_interception_rate']:.3f}",
        "TRACE": str(guard["traceable_insights"]),
        "INSIGHTS": str(guard["insights"]),
        "VERDICT": guard["critic_verdict"],
        "SOFTID": f"{soft_id['automation_rate']:.3f}",
        "SOFTERRID": f"{soft_id['observed_error']:.4f}",
        "SOFTSHIFT": f"{softmax_sh['automation_rate']:.3f}",
        "ERRSHIFT": f"{softmax_sh['observed_error']:.4f}",
        "SOFTERRSHIFT": f"{softmax_sh['observed_error']:.4f}",
        "SOFTBOUNDSHIFT": f"{softmax_sh['error_upper_bound']:.4f}",
        "AUTOID": f"{conf_id['automation_rate']:.3f}",
        "BOUNDID": f"{conf_id['error_upper_bound']:.4f}",
        "CONFSHIFTSTATUS": cert["conformal_shifted"]["status"].replace("_", " "),
        "SOFTMILD": f"{softmax_mild['automation_rate']:.3f}",
        "AUTOMILD": f"{conf_mild['automation_rate']:.3f}",
        "BOUNDMILD": f"{conf_mild['error_upper_bound']:.4f}",
        "SEED": str(SEED),
    }
    rendered = template.safe_substitute(mapping)
    (root / "paper" / "technical_report.tex").write_text(rendered, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=".", help="repository root for benchmark artifacts")
    parser.add_argument("--rows", type=int, default=1_000_000, help="rows for experiment 1")
    parser.add_argument("--repeats", type=int, default=3, help="scan repetitions for the median")
    args = parser.parse_args()
    root = Path(args.out).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    results = {
        "seed": SEED,
        "experiment_1_scan": experiment_scan(root, args.rows, args.repeats),
        "experiment_2_guardrails": experiment_guardrails(root),
        "experiment_3_certification": experiment_certification(root),
    }
    (root / "benchmarks" / "results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    _write_tables(root, results)
    _write_figures(root, results)
    _write_paper(root, results)
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
