"""External validity checks on public datasets.

Four stages:
1. Scan four public tabular datasets with the pinned DataSentry core.
2. Reproduce Simpson's paradox on the public kidney-stone data, test the
   FDR-controlled statistical confounder screen and the causal guardrail, and
   probe the IHDP semi-synthetic causal benchmark.
3. Train logistic models on Titanic, Wine Quality and Adult, then compare a
   softmax threshold with the split-conformal gate; Adult is evaluated in both
   directions under three modes (blind unweighted, blind covariate-weighted,
   labeled target-slice canary).
4. Run a strict chronological T1/T2/T3 split on UCI Bike Sharing and report
   the same four decision modes plus the declared-drift refusal.

All downloads are cached in ``.external_data/``. Results are written to
``benchmarks/external_results.json`` and ``docs/EXTERNAL_VALIDITY.md``.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import KFold, train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from veristack.contracts import CertificationRequest, Decision
from veristack.pipeline import certify_records
from veristack_analysis.guardrails import guardrail_checks
from veristack_certify import (
    BlindDecisionRecord,
    DecisionRecord,
    blind_audit,
    blind_certify,
    estimate_covariate_weights,
)
from veristack_data import detector_timings, scan_dataset

SEED = 20261201
BETA = 0.05

DATASETS = {
    "penguins": {
        "url": "https://raw.githubusercontent.com/allisonhorst/palmerpenguins/main/inst/extdata/penguins.csv",
        "source": "Palmer Penguins (CC0)",
    },
    "titanic": {
        "url": "https://raw.githubusercontent.com/datasciencedojo/datasets/master/titanic.csv",
        "source": "Titanic manifest (public domain / widely redistributed)",
    },
    "wine": {
        "url": "https://archive.ics.uci.edu/ml/machine-learning-databases/wine-quality/winequality-red.csv",
        "source": "UCI Wine Quality, red (CC BY 4.0)",
    },
    "adult": {
        "url": "https://archive.ics.uci.edu/ml/machine-learning-databases/adult/adult.data",
        "source": "UCI Adult / Census Income (CC BY 4.0)",
    },
    "kidney_stone": {
        "url": "https://raw.githubusercontent.com/HritikDataLabs/Kidney-Stones-and-Simpson-s-Paradox/main/kidney_stone_data.csv",
        "source": "Charig et al. 1986 kidney-stone data, simulated tabular copy",
    },
    "ihdp": {
        "url": "https://raw.githubusercontent.com/AMLab-Amsterdam/CEVAE/master/datasets/IHDP/csv/ihdp_npci_1.csv",
        "source": "IHDP semi-synthetic causal benchmark (Hill 2011)",
    },
    "bike_sharing": {
        "url": "https://archive.ics.uci.edu/static/public/275/bike+sharing+dataset.zip",
        "source": "UCI Bike Sharing, hourly (Fanaee-T & Gama 2013)",
    },
}

ADULT_COLUMNS = [
    "age",
    "workclass",
    "fnlwgt",
    "education",
    "education-num",
    "marital-status",
    "occupation",
    "relationship",
    "race",
    "sex",
    "capital-gain",
    "capital-loss",
    "hours-per-week",
    "native-country",
    "income",
]


def download(name: str, path: Path) -> None:
    if path.exists() and path.stat().st_size > 0:
        return
    url = str(DATASETS[name]["url"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60) as response:
        path.write_bytes(response.read())


def load_all(data_dir: Path) -> dict[str, Any]:
    data_dir.mkdir(parents=True, exist_ok=True)
    for name in DATASETS:
        suffix = ".data" if name == "adult" else ".zip" if name == "bike_sharing" else ".csv"
        download(name, data_dir / f"{name}{suffix}")

    hour_csv = data_dir / "bike_hour.csv"
    if not hour_csv.exists():
        with zipfile.ZipFile(data_dir / "bike_sharing.zip") as archive:
            hour_csv.write_bytes(archive.read("hour.csv"))

    penguins = pd.read_csv(data_dir / "penguins.csv")
    titanic = pd.read_csv(data_dir / "titanic.csv")
    wine = pd.read_csv(data_dir / "winequality-red.csv", sep=";")
    adult = pd.read_csv(
        data_dir / "adult.data", names=ADULT_COLUMNS, skipinitialspace=True
    ).replace("?", np.nan)
    kidney = pd.read_csv(data_dir / "kidney_stone.csv")
    ihdp = pd.read_csv(data_dir / "ihdp.csv", header=None)
    bike = pd.read_csv(data_dir / "bike_hour.csv")
    return {
        "penguins": penguins,
        "titanic": titanic,
        "wine": wine,
        "adult": adult,
        "kidney": kidney,
        "ihdp": ihdp,
        "bike": bike,
    }


def normalize(data: dict[str, Any], target_dir: Path) -> dict[str, Path]:
    target_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name in ("penguins", "titanic", "wine", "adult", "kidney"):
        path = target_dir / f"{name}.csv"
        data[name].to_csv(path, index=False)
        paths[name] = path
    return paths


def stage1(paths: dict[str, Path]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for name in ("penguins", "titanic", "wine", "adult"):
        path = paths[name]
        frame = pd.read_csv(path)
        started = time.perf_counter()
        summary = scan_dataset(path, workspace=path.parent)
        elapsed = time.perf_counter() - started
        profile = detector_timings(summary.scan_id, workspace=path.parent)
        detector_total_ms = sum(item["duration_ms"] for item in profile)
        records.append(
            {
                "dataset": name,
                "rows": int(frame.shape[0]),
                "columns": int(frame.shape[1]),
                "issues": summary.issue_count,
                "score": summary.overall,
                "dimensions": summary.dimensions,
                "issue_types": summary.issue_types,
                "seconds": round(elapsed, 3),
                "detector_profile": {
                    "top3": profile[:3],
                    "detector_total_ms": detector_total_ms,
                    "detector_share": round(detector_total_ms / (elapsed * 1000.0), 6),
                },
            }
        )
    return records


def _rate(frame: pd.DataFrame, treatment: str, size: str | None = None) -> tuple[float, int]:
    subset = frame[frame["treatment"] == treatment]
    if size is not None:
        subset = subset[subset["stone_size"] == size]
    return float(subset["success"].mean()), int(len(subset))


def _rf_t_learner_ate(
    covariates: np.ndarray,
    treatment: np.ndarray,
    outcome: np.ndarray,
) -> float:
    """Cross-fitted RandomForest T-learner as a light nonlinear control."""
    predicted_treated = np.zeros(len(outcome))
    predicted_control = np.zeros(len(outcome))
    folds = KFold(n_splits=5, shuffle=True, random_state=SEED)
    for train_index, test_index in folds.split(covariates):
        treated_train = train_index[treatment[train_index] == 1]
        control_train = train_index[treatment[train_index] == 0]
        if len(treated_train) == 0 or len(control_train) == 0:
            continue
        model_treated = RandomForestRegressor(
            n_estimators=200,
            min_samples_leaf=5,
            random_state=SEED,
            n_jobs=-1,
        ).fit(covariates[treated_train], outcome[treated_train])
        model_control = RandomForestRegressor(
            n_estimators=200,
            min_samples_leaf=5,
            random_state=SEED,
            n_jobs=-1,
        ).fit(covariates[control_train], outcome[control_train])
        predicted_treated[test_index] = model_treated.predict(covariates[test_index])
        predicted_control[test_index] = model_control.predict(covariates[test_index])
    return float(np.mean(predicted_treated - predicted_control))


def stage2(data: dict[str, Any]) -> dict[str, Any]:
    kidney = data["kidney"]
    rate_a, n_a = _rate(kidney, "A")
    rate_b, n_b = _rate(kidney, "B")
    strata: dict[str, Any] = {}
    for size in ("large", "small"):
        a_rate, a_n = _rate(kidney, "A", size)
        b_rate, b_n = _rate(kidney, "B", size)
        strata[size] = {
            "treatment_a_rate": round(a_rate, 6),
            "treatment_a_n": a_n,
            "treatment_b_rate": round(b_rate, 6),
            "treatment_b_n": b_n,
            "difference": round(a_rate - b_rate, 6),
        }
    weights = {size: int((kidney["stone_size"] == size).sum()) for size in ("large", "small")}
    adjusted = sum(
        weights[size] * strata[size]["difference"] for size in ("large", "small")
    ) / sum(weights.values())
    checks = guardrail_checks(
        "Does treatment A cause a higher success rate than treatment B?",
        list(kidney.columns),
        records=kidney.to_dict("records"),
        treatment="treatment",
        outcome="success",
    )
    inventory = next(check for check in checks if check["name"] == "confounder_inventory")
    screening = list(inventory.get("evidence", []))

    ihdp = data["ihdp"]
    treatment = ihdp[0].to_numpy(dtype=float)
    outcome = ihdp[1].to_numpy(dtype=float)
    mu0 = ihdp[3].to_numpy(dtype=float)
    mu1 = ihdp[4].to_numpy(dtype=float)
    covariates = ihdp.iloc[:, 5:30].to_numpy(dtype=float)
    naive = float(outcome[treatment == 1].mean() - outcome[treatment == 0].mean())
    true_ate = float((mu1 - mu0).mean())
    design = np.column_stack([np.ones(len(ihdp)), treatment, covariates])
    coefficients = np.linalg.lstsq(design, outcome, rcond=None)[0]
    adjusted_ihdp = float(coefficients[1])
    rf_ate = _rf_t_learner_ate(covariates, treatment, outcome)

    return {
        "kidney_stone": {
            "rows": int(len(kidney)),
            "naive_a_rate": round(rate_a, 6),
            "naive_b_rate": round(rate_b, 6),
            "naive_difference": round(rate_a - rate_b, 6),
            "strata": strata,
            "standardized_difference": round(adjusted, 6),
            "sign_reversal": (rate_a - rate_b) * adjusted < 0,
            "confounder_screen": screening,
            "statistically_flagged": [
                item["column"] for item in screening if item.get("both_significant")
            ],
            "guardrail": checks,
            "guardrail_blocked": any(
                check["name"] == "causal_vs_association" and not check["passed"]
                for check in checks
            ),
        },
        "ihdp_secondary": {
            "rows": int(len(ihdp)),
            "treated": int(treatment.sum()),
            "naive_ate": round(naive, 6),
            "ols_ate": round(adjusted_ihdp, 6),
            "rf_t_learner_ate": round(rf_ate, 6),
            "true_ate": round(true_ate, 6),
            "naive_abs_error": round(abs(naive - true_ate), 6),
            "ols_abs_error": round(abs(adjusted_ihdp - true_ate), 6),
            "rf_t_learner_abs_error": round(abs(rf_ate - true_ate), 6),
            "note": (
                "secondary probe; naive error is small on this realization due to "
                "cancellation, while OLS and RF T-learner both introduce model error"
            ),
        },
    }


def _pipeline(numeric: list[str], categorical: list[str]) -> Pipeline:
    preprocessing = ColumnTransformer(
        [
            (
                "num",
                Pipeline(
                    [
                        ("impute", SimpleImputer(strategy="median")),
                        ("scale", StandardScaler()),
                    ]
                ),
                numeric,
            ),
            (
                "cat",
                Pipeline(
                    [
                        ("impute", SimpleImputer(strategy="most_frequent")),
                        ("onehot", OneHotEncoder(handle_unknown="ignore")),
                    ]
                ),
                categorical,
            ),
        ]
    )
    return Pipeline(
        [
            ("preprocess", preprocessing),
            ("model", LogisticRegression(max_iter=1000, random_state=SEED)),
        ]
    )


def _to_decisions(probabilities: np.ndarray, labels: np.ndarray) -> list[Decision]:
    return [
        Decision(probs=[float(1.0 - probability), float(probability)], label=int(label), u=0.5)
        for probability, label in zip(probabilities, labels, strict=True)
    ]


def _to_core_records(records: Sequence[Decision]) -> list[DecisionRecord]:
    return [
        DecisionRecord(probs=tuple(record.probs), label=record.label, u=record.u)
        for record in records
    ]


def _blind_target(records: Sequence[Decision]) -> list[BlindDecisionRecord]:
    """Build the label-free target view used by the two blind modes."""
    return [
        BlindDecisionRecord(probs=tuple(record.probs), u=record.u) for record in records
    ]


def _deployed(payload: dict[str, Any]) -> dict[str, Any]:
    certified = payload["status"] == "CERTIFIED"
    deployed_automated = int(payload["automated"]) if certified else 0
    deployed_rate = deployed_automated / int(payload["evaluated"]) if payload["evaluated"] else 0.0
    return {
        "status": payload["status"],
        "deployed_automated": deployed_automated,
        "deployed_automation_rate": round(deployed_rate, 6),
        "empirical_test_error": (
            round(int(payload["errors"]) / deployed_automated, 6)
            if certified and deployed_automated
            else None
        ),
        "candidate_automated": int(payload["automated"]),
        "candidate_coverage": round(float(payload["automation_rate"]), 6),
        "candidate_errors": int(payload["errors"]),
        "candidate_observed_error": round(float(payload["observed_error"]), 6),
        "diagnostic_upper_bound": round(float(payload["error_upper_bound"]), 6),
    }


def _baseline(records: list[Decision], threshold: float = 0.9) -> dict[str, float]:
    automated = [record for record in records if max(record.probs) > threshold]
    errors = 0
    for record in automated:
        submitted = int(record.probs[1] > record.probs[0])
        errors += int(submitted != record.label)
    return {
        "automated": len(automated),
        "automation_rate": round(len(automated) / len(records), 6),
        "observed_error": round(errors / len(automated), 6) if automated else 0.0,
    }


def _fit_and_certify(
    frame: pd.DataFrame,
    target: str,
    numeric: list[str],
    categorical: list[str],
    *,
    group_column: str | None = None,
    calibration_group: str | None = None,
    evaluation_group: str | None = None,
) -> dict[str, Any]:
    frame = frame.dropna(subset=[target]).copy()
    if group_column is not None:
        train = frame[frame[group_column] == calibration_group]
        calibration, _ = train_test_split(
            train, test_size=0.3, random_state=SEED, stratify=train[target]
        )
        evaluation = frame[frame[group_column] == evaluation_group]
    else:
        train, rest = train_test_split(
            frame, test_size=0.4, random_state=SEED, stratify=frame[target]
        )
        calibration, evaluation = train_test_split(
            rest, test_size=0.5, random_state=SEED, stratify=rest[target]
        )

    model = _pipeline(numeric, categorical)
    features = numeric + categorical
    model.fit(train[features], train[target])
    calibration_probabilities = model.predict_proba(calibration[features])[:, 1]
    evaluation_probabilities = model.predict_proba(evaluation[features])[:, 1]
    calibration_records = _to_decisions(
        calibration_probabilities, calibration[target].to_numpy()
    )
    evaluation_records = _to_decisions(
        evaluation_probabilities, evaluation[target].to_numpy()
    )
    baseline = _baseline(evaluation_records)
    conformal = certify_records(
        calibration_records,
        evaluation_records,
        CertificationRequest(beta=BETA),
    )
    payload = conformal.model_dump(mode="json")
    return {
        "train_rows": int(len(train)),
        "calibration_rows": int(len(calibration)),
        "evaluation_rows": int(len(evaluation)),
        "baseline": baseline,
        "deployment": _deployed(payload),
        "conformal": payload,
    }


def _features(model: Pipeline, frame: pd.DataFrame, features: list[str]) -> np.ndarray:
    """Preprocessed feature matrix for the domain classifier (no labels used)."""
    matrix = model.named_steps["preprocess"].transform(frame[features])
    dense = matrix.toarray() if hasattr(matrix, "toarray") else matrix
    return np.asarray(dense, dtype=float)


def _shift_experiment(
    source_train: pd.DataFrame,
    source_cal: pd.DataFrame,
    evaluation: pd.DataFrame,
    target: str,
    numeric: list[str],
    categorical: list[str],
) -> dict[str, Any]:
    """Three modes on one source/target split, with a strict label boundary.

    Modes A and B never read target labels before the decision is fixed. Target
    labels are consumed only by ``blind_audit`` after the conformal threshold
    and the deployment counts are frozen. Mode C is the labeled target-slice/
    canary gate and is computed on the identical split.
    """
    features = numeric + categorical
    model = _pipeline(numeric, categorical).fit(source_train[features], source_train[target])
    calibration_probabilities = model.predict_proba(source_cal[features])[:, 1]
    evaluation_probabilities = model.predict_proba(evaluation[features])[:, 1]
    calibration_records = _to_decisions(
        calibration_probabilities, source_cal[target].to_numpy()
    )
    evaluation_records = _to_decisions(
        evaluation_probabilities, evaluation[target].to_numpy()
    )
    baseline = _baseline(evaluation_records)
    blind_target = _blind_target(evaluation_records)
    core_calibration = _to_core_records(calibration_records)
    core_evaluation = _to_core_records(evaluation_records)

    # Mode A: source-calibrated split conformal, blind deployment.
    mode_a = blind_certify(core_calibration, blind_target, beta=BETA)
    audit_a = blind_audit(core_evaluation, mode_a.qhat, beta=BETA)

    # Mode B: density-ratio weighted conformal from unlabeled target features.
    source_matrix = _features(model, source_cal, features)
    target_matrix = _features(model, evaluation, features)
    weights, diagnostics = estimate_covariate_weights(
        source_matrix, target_matrix, seed=SEED
    )
    mode_b = blind_certify(core_calibration, blind_target, beta=BETA, weights=weights)
    audit_b = blind_audit(core_evaluation, mode_b.qhat, beta=BETA)

    # Mode C: labeled target-slice / canary audit (unchanged baseline contract).
    conformal = certify_records(
        calibration_records,
        evaluation_records,
        CertificationRequest(beta=BETA),
    )
    payload = conformal.model_dump(mode="json")
    declared = certify_records(
        calibration_records,
        evaluation_records,
        CertificationRequest(beta=BETA, drift_detected=True),
    )
    return {
        "train_rows": int(len(source_train)),
        "calibration_rows": int(len(source_cal)),
        "evaluation_rows": int(len(evaluation)),
        "baseline": baseline,
        "deployment": _deployed(payload),
        "conformal": payload,
        "declared_drift_gate": {
            "status": declared.status,
            "reason": declared.reason,
        },
        "modes": {
            "A_blind_unweighted": {
                "decision": mode_a.to_dict(),
                "audit": audit_a.to_dict(),
            },
            "B_blind_weighted": {
                "decision": mode_b.to_dict(),
                "audit": audit_b.to_dict(),
                "domain_classifier": diagnostics.__dict__,
            },
            "C_labeled_canary": {
                "status": payload["status"],
                "deployed_automation_rate": _deployed(payload)["deployed_automation_rate"],
                "empirical_test_error": _deployed(payload)["empirical_test_error"],
                "diagnostic_upper_bound": _deployed(payload)["diagnostic_upper_bound"],
            },
        },
    }


def _adult_modes(
    frame: pd.DataFrame,
    target: str,
    numeric: list[str],
    categorical: list[str],
    *,
    group_column: str,
    calibration_group: str,
    evaluation_group: str,
) -> dict[str, Any]:
    """Adult group shift with the original random source split preserved."""
    frame = frame.dropna(subset=[target]).copy()
    train = frame[frame[group_column] == calibration_group]
    source_train, source_cal = train_test_split(
        train, test_size=0.3, random_state=SEED, stratify=train[target]
    )
    evaluation = frame[frame[group_column] == evaluation_group]
    return _shift_experiment(
        source_train, source_cal, evaluation, target, numeric, categorical
    )


def _temporal_modes(data: dict[str, Any]) -> dict[str, Any]:
    """UCI Bike Sharing: strict chronological T1/T2/T3 split, no shuffling."""
    frame = data["bike"].sort_values(["dteday", "hr"]).reset_index(drop=True)
    days = sorted(str(day) for day in frame["dteday"].unique())
    train_end = int(len(days) * 0.70)
    calibration_end = int(len(days) * 0.85)
    train_days = days[:train_end]
    calibration_days = days[train_end:calibration_end]
    evaluation_days = days[calibration_end:]
    train = frame[frame["dteday"].isin(train_days)].copy()
    calibration = frame[frame["dteday"].isin(calibration_days)].copy()
    evaluation = frame[frame["dteday"].isin(evaluation_days)].copy()
    # The operating threshold is frozen on T1 only; later labels never define it.
    cutoff = float(train["cnt"].median())
    for part in (train, calibration, evaluation):
        part["high_demand"] = (part["cnt"] > cutoff).astype(int)
    numeric = ["temp", "atemp", "hum", "windspeed"]
    categorical = ["season", "mnth", "hr", "holiday", "weekday", "workingday", "weathersit"]
    result = _shift_experiment(
        train, calibration, evaluation, "high_demand", numeric, categorical
    )
    result.update(
        {
            "dataset": "bike_sharing_temporal",
            "target": "hourly demand above T1 median",
            "split": (
                f"T1 {train_days[0]}..{train_days[-1]} / "
                f"T2 {calibration_days[0]}..{calibration_days[-1]} / "
                f"T3 {evaluation_days[0]}..{evaluation_days[-1]}"
            ),
            "threshold": round(cutoff, 6),
            "day_counts": {
                "train": len(train_days),
                "calibration": len(calibration_days),
                "evaluation": len(evaluation_days),
            },
        }
    )
    return result


def stage3(data: dict[str, Any]) -> list[dict[str, Any]]:
    titanic = data["titanic"].copy()
    titanic["Survived"] = titanic["Survived"].astype(int)
    wine = data["wine"].copy()
    wine["good"] = (wine["quality"] >= 6).astype(int)
    adult = data["adult"].copy()
    adult["high_income"] = (adult["income"].str.strip() == ">50K").astype(int)
    adult_numeric = [
        "age",
        "fnlwgt",
        "education-num",
        "capital-gain",
        "capital-loss",
        "hours-per-week",
    ]
    adult_categorical = [
        "workclass",
        "education",
        "marital-status",
        "occupation",
        "relationship",
        "race",
        "native-country",
    ]

    return [
        {
            "dataset": "titanic",
            "target": "Survived",
            "split": "random 60/20/20",
            **_fit_and_certify(
                titanic,
                "Survived",
                ["Age", "SibSp", "Parch", "Fare"],
                ["Sex", "Embarked"],
            ),
        },
        {
            "dataset": "wine",
            "target": "quality >= 6",
            "split": "random 60/20/20",
            **_fit_and_certify(
                wine,
                "good",
                [column for column in wine.columns if column not in ("quality", "good")],
                [],
            ),
        },
        {
            "dataset": "adult_male_to_female",
            "target": "income > 50K",
            "split": "train+calibrate male, evaluate female",
            **_adult_modes(
                adult,
                "high_income",
                adult_numeric,
                adult_categorical,
                group_column="sex",
                calibration_group="Male",
                evaluation_group="Female",
            ),
        },
        {
            "dataset": "adult_female_to_male",
            "target": "income > 50K",
            "split": "train+calibrate female, evaluate male",
            **_adult_modes(
                adult,
                "high_income",
                adult_numeric,
                adult_categorical,
                group_column="sex",
                calibration_group="Female",
                evaluation_group="Male",
            ),
        },
    ]


def _fmt_error(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.4f}"


def _fmt_optional(value: float | None, digits: int = 4) -> str:
    return "N/A" if value is None else f"{value:.{digits}f}"


def _mode_rows(item: dict[str, Any]) -> list[str]:
    """Rows for the Adult three-mode comparison table."""
    modes = item.get("modes")
    if not modes:
        return []
    rows: list[str] = []
    mode_a = modes["A_blind_unweighted"]
    mode_b = modes["B_blind_weighted"]
    mode_c = modes["C_labeled_canary"]
    specs = [
        (
            "A · Blind unweighted",
            mode_a["decision"],
            mode_a["audit"],
            None,
        ),
        (
            "B · Blind weighted",
            mode_b["decision"],
            mode_b["audit"],
            mode_b["domain_classifier"],
        ),
    ]
    for label, decision, audit, domain in specs:
        auc = "N/A" if domain is None else f"{domain['auc']:.4f}"
        ess = "N/A" if domain is None else f"{domain['ess_ratio']:.4f}"
        rows.append(
            f"| {item['dataset']} | {label} | {decision['status']} | "
            f"{decision['candidate_automation_rate']:.3f} | {audit['coverage']:.4f} | "
            f"{_fmt_optional(audit['empirical_test_error'])} | "
            f"{audit['empirical_error_exceeds_beta']} | "
            f"{audit['error_upper_bound']:.4f} | {auc} | {ess} |"
        )
    rows.append(
        f"| {item['dataset']} | C · Labeled canary | {mode_c['status']} | "
        f"{mode_c['deployed_automation_rate']:.3f} | N/A (labeled audit) | "
        f"{_fmt_optional(mode_c['empirical_test_error'])} | N/A | "
        f"{mode_c['diagnostic_upper_bound']:.4f} | N/A | N/A |"
    )
    return rows


def _mode_tex_rows(item: dict[str, Any]) -> list[str]:
    """LaTeX rows for the Adult three-mode comparison."""
    modes = item.get("modes")
    if not modes:
        return []
    name = item["dataset"].replace("_", "\\_")
    rows: list[str] = []
    for key, label in (
        ("A_blind_unweighted", "A blind"),
        ("B_blind_weighted", "B weighted"),
    ):
        mode = modes[key]
        decision, audit = mode["decision"], mode["audit"]
        domain = mode.get("domain_classifier")
        auc = "N/A" if domain is None else f"{domain['auc']:.3f}"
        ess = "N/A" if domain is None else f"{domain['ess_ratio']:.3f}"
        rows.append(
            f"{name} & {label} & {decision['candidate_automation_rate']:.3f} & "
            f"{audit['coverage']:.3f} & {_fmt_optional(audit['empirical_test_error'], 3)} & "
            f"{audit['error_upper_bound']:.3f} & {auc} & {ess} \\\\"
        )
    canary = modes["C_labeled_canary"]
    rows.append(
        f"{name} & C canary & {canary['deployed_automation_rate']:.3f} & N/A & "
        f"{_fmt_optional(canary['empirical_test_error'], 3)} & "
        f"{canary['diagnostic_upper_bound']:.3f} & N/A & N/A \\\\"
    )
    return rows


def _profile_line(item: dict[str, Any]) -> str:
    top = item["detector_profile"]["top3"]
    parts = ", ".join(
        f"`{entry['detector_id']}` {entry['duration_ms']} ms" for entry in top
    )
    total = item["detector_profile"]["detector_total_ms"]
    share = item["detector_profile"]["detector_share"]
    return (
        f"- **{item['dataset']}**: {parts}; detector sum {total:,} ms / scan "
        f"{item['seconds'] * 1000:.0f} ms ({share:.1%})."
    )


def _write_markdown(root: Path, results: dict[str, Any]) -> None:
    stage1_rows = "\n".join(
        f"| {item['dataset']} | {item['rows']:,} | {item['columns']} | {item['issues']} | "
        f"{item['score']:.1f} | {item['seconds']:.2f} |"
        for item in results["stage1"]
    )
    profile_lines = "\n".join(_profile_line(item) for item in results["stage1"])
    stage2 = results["stage2"]["kidney_stone"]
    ihdp = results["stage2"]["ihdp_secondary"]
    stage3_rows = "\n".join(
        f"| {item['dataset']} | {item['split']} | {item['baseline']['automation_rate']:.3f} | "
        f"{item['baseline']['observed_error']:.4f} | {item['deployment']['status']} | "
        f"{item['deployment']['deployed_automation_rate']:.3f} | "
        f"{_fmt_error(item['deployment']['empirical_test_error'])} | "
        f"{item['deployment']['candidate_coverage']:.3f} | "
        f"{item['deployment']['diagnostic_upper_bound']:.4f} |"
        for item in results["stage3"]
    )
    adult_m2f = next(item for item in results["stage3"] if item["dataset"] == "adult_male_to_female")
    adult_f2m = next(item for item in results["stage3"] if item["dataset"] == "adult_female_to_male")
    mode_table = "\n".join([*_mode_rows(adult_m2f), *_mode_rows(adult_f2m)])
    temporal = results["temporal_drift"][0]
    temporal_table = "\n".join(_mode_rows(temporal))
    stone_evidence = next(
        (
            item
            for item in stage2.get("confounder_screen", [])
            if item["column"] == "stone_size"
        ),
        None,
    )
    if stone_evidence is None:
        screen_line = "The FDR-controlled screen flagged no confounder candidate."
    else:
        treatment_test = stone_evidence["treatment"]
        outcome_test = stone_evidence["outcome"]
        screen_line = (
            "The **data-driven two-sided screen** (no column-name heuristic) flagged "
            f"`stone_size`: association with treatment via {treatment_test['test']} "
            f"p={treatment_test['p_value']:.3g}, BH q={treatment_test['adjusted_p_value']:.3g}; "
            f"association with outcome via {outcome_test['test']} "
            f"p={outcome_test['p_value']:.3g}, BH q={outcome_test['adjusted_p_value']:.3g}. "
            f"Both endpoints significant: **{stone_evidence['both_significant']}**."
        )
    text = f"""# External validity on public datasets

Generated by `uv run python benchmarks/external_validity.py --out .` with seed `{SEED}`.
All numbers are real outputs; no value is estimated.

## Protocol

1. **Stage 1**: scan four public CSVs with the pinned DataSentry core.
2. **Stage 2**: reproduce Simpson's paradox on the public kidney-stone data, run an FDR-controlled two-sided confounder screen and the causal guardrail; a secondary IHDP probe and a nonlinear T-learner control are reported honestly.
3. **Stage 3**: train logistic models on Titanic, Wine Quality and Adult; compare softmax > 0.9 with the split-conformal gate at beta = {BETA}. Adult is run in both directions: male-to-female and female-to-male, each under three modes: **A** blind unweighted conformal, **B** blind covariate-shift weighted conformal (domain classifier on unlabeled target features only), and **C** labeled target-slice / canary audit. Modes A/B fix the decision before target labels are read; target labels are used only in the post-hoc audit and never for model fitting or calibration.
4. **Stage 4**: strict chronological T1/T2/T3 split on UCI Bike Sharing, with the same four decision modes and an explicit declared-drift refusal.

## Stage 1: public-data scans

| Dataset | Rows | Columns | Issues | Score | Seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
{stage1_rows}

## Stage 1 profiling

{profile_lines}

The three slowest Adult detectors are `model_outlier`, `group_missingness` and `rare_category`.
`model_outlier` is a scikit-learn IsolationForest over reservoir-sampled numeric columns; the other two are SQL aggregates (grouped null rates and per-column rare-category queries), not Python row loops. No safe low-hanging DuckDB pushdown was found in the top three, so the core was not rewritten. The full-suite time includes detector execution, profiling and non-detector overhead; detector sum is not the same as wall time.

## Stage 2: confounding and guardrails

Kidney-stone data: treatment A naive rate {stage2['naive_a_rate']:.4f}, treatment B {stage2['naive_b_rate']:.4f}; naive difference **{stage2['naive_difference']:+.4f}**. After standardizing by stone size, the difference is **{stage2['standardized_difference']:+.4f}**. Sign reversal: **{stage2['sign_reversal']}**. The causal guardrail blocked the unqualified causal claim: **{stage2['guardrail_blocked']}**.

{screen_line}

Secondary IHDP probe: naive ATE {ihdp['naive_ate']:.4f}, OLS ATE {ihdp['ols_ate']:.4f}, RandomForest T-learner ATE {ihdp['rf_t_learner_ate']:.4f}, true ATE {ihdp['true_ate']:.4f}. Absolute errors: naive {ihdp['naive_abs_error']:.4f}, OLS {ihdp['ols_abs_error']:.4f}, RandomForest {ihdp['rf_t_learner_abs_error']:.4f}. The naive estimate is nearly exact on this single realization, which is a finite-sample cancellation, not evidence that naive differencing is unbiased. IHDP has nonlinear response surfaces and heterogeneous treatment effects; the linear OLS adjustment imposes a misspecified response surface, and the cross-fitted RandomForest T-learner is itself a noisy estimator. All three estimators are reported, including the two that did worse than naive.

## Stage 3: public-data decision gates

| Dataset | Split | Baseline auto | Baseline error | Gate status | Deployed auto | Empirical test error | Candidate coverage | Diagnostic bound |
| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
{stage3_rows}

### Adult three-mode comparison

| Direction | Mode | Decision | Candidate/deployed auto | Coverage | Empirical error | Error > beta | Diagnostic bound | Domain AUC | ESS ratio |
| --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
{mode_table}

**Mode semantics.** A and B are blind: their `Decision` is computed from source labels and target *features* only; `Empirical error`, `Coverage` and the bound below are measured afterwards with target labels. `Error > beta` compares the post-hoc empirical error of automated singleton decisions to {BETA}; it is an audit result, not a pre-deployment guarantee. Mode C is the original labeled canary gate whose status does consume target labels. Domain AUC and ESS ratio quantify how strong the covariate shift is and how many effective calibration weights remain after clipping.

## Temporal drift: UCI Bike Sharing (strict chronological split)

{temporal['split']}. Days: T1 {temporal['day_counts']['train']} / T2 {temporal['day_counts']['calibration']} / T3 {temporal['day_counts']['evaluation']}; rows: {temporal['train_rows']} / {temporal['calibration_rows']} / {temporal['evaluation_rows']}. The high-demand threshold is the T1 median `cnt` = {temporal['threshold']}, frozen before any later label is read. Features exclude `cnt`, `casual`, `registered` and the raw time index to avoid definition leakage; there is no random shuffle at any stage.

| Direction | Mode | Decision | Candidate/deployed auto | Coverage | Empirical error | Error > beta | Diagnostic bound | Domain AUC | ESS ratio |
| --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
{temporal_table}

Baseline softmax > 0.9 auto rate {temporal['baseline']['automation_rate']:.3f} and error {temporal['baseline']['observed_error']:.4f}. When temporal drift is *declared* to the gate, the stage-3 verdict is **{temporal['declared_drift_gate']['status']}** (`{temporal['declared_drift_gate']['reason']}`): the refusal is a designed gate behavior, not a failure of the audit modes above.

**Column semantics.** `Baseline auto` and `Baseline error` are the softmax > 0.9 threshold's actual deployment rate and error rate. `Deployed auto` is the gate's actual deployment rate: it is exactly 0.000 whenever the status is `NOT_CERTIFIABLE`. `Empirical test error` is the error rate among decisions the gate actually deployed; it is `N/A` when no decision was deployed. `Candidate coverage` and `Diagnostic bound` are counterfactual diagnostics computed from the singleton candidate sets; they explain why a gate refused, but they are **not** deployed performance and must not be read as a release rate.

**Labeled target-slice / canary audit.** Stage 3 uses the target slice's true labels to compute candidate errors, empirical test error and the diagnostic upper bound. These labels are never used in model fitting or calibration: for Adult female-to-male, the model is trained on female records and calibrated on held-out female records, while male labels are used only for the offline audit. This is a labeled target-slice/canary audit, **not test-set label leakage**. The {adult_f2m['deployment']['candidate_errors']:,} errors and {adult_f2m['deployment']['diagnostic_upper_bound']:.4f} bound are audit measurements on labeled male outcomes; they are not available at unlabeled inference time and do not by themselves constitute a deployment-time guarantee without a labeled canary or outcome-backfill process.

## Findings

- Stage 1 detected issues on every public dataset (scores {min(item['score'] for item in results['stage1']):.1f}–{max(item['score'] for item in results['stage1']):.1f}); the detector suite does not require synthetic data.
- The kidney-stone data reverses sign after stratification, which is exactly the failure a causal guardrail must force an analyst to check.
- Titanic and Wine are refused by the conformal gate at beta = {BETA}. Their candidate coverage ({results['stage3'][0]['deployment']['candidate_coverage']:.3f} and {results['stage3'][1]['deployment']['candidate_coverage']:.3f}) is diagnostic only; deployed automation is 0.000 for both.
- Adult male-to-female: {adult_m2f['deployment']['status']}, deployed automation {adult_m2f['deployment']['deployed_automation_rate']:.3f}, empirical test error {_fmt_error(adult_m2f['deployment']['empirical_test_error'])}, diagnostic bound {adult_m2f['deployment']['diagnostic_upper_bound']:.4f}.
- Adult female-to-male: {adult_f2m['deployment']['status']}, deployed automation {adult_f2m['deployment']['deployed_automation_rate']:.3f}, empirical test error {_fmt_error(adult_f2m['deployment']['empirical_test_error'])}, diagnostic bound {adult_f2m['deployment']['diagnostic_upper_bound']:.4f}.
- Blind unweighted transfer (Mode A): male to female empirical error {_fmt_optional(adult_m2f['modes']['A_blind_unweighted']['audit']['empirical_test_error'])}, female to male {_fmt_optional(adult_f2m['modes']['A_blind_unweighted']['audit']['empirical_test_error'])}; coverage {adult_m2f['modes']['A_blind_unweighted']['audit']['coverage']:.4f} and {adult_f2m['modes']['A_blind_unweighted']['audit']['coverage']:.4f} respectively.
- Blind covariate-weighted transfer (Mode B): domain AUC {adult_m2f['modes']['B_blind_weighted']['domain_classifier']['auc']:.4f} / {adult_f2m['modes']['B_blind_weighted']['domain_classifier']['auc']:.4f}, ESS ratio {adult_m2f['modes']['B_blind_weighted']['domain_classifier']['ess_ratio']:.4f} / {adult_f2m['modes']['B_blind_weighted']['domain_classifier']['ess_ratio']:.4f}, empirical error {_fmt_optional(adult_m2f['modes']['B_blind_weighted']['audit']['empirical_test_error'])} / {_fmt_optional(adult_f2m['modes']['B_blind_weighted']['audit']['empirical_test_error'])}, coverage {adult_m2f['modes']['B_blind_weighted']['audit']['coverage']:.4f} / {adult_f2m['modes']['B_blind_weighted']['audit']['coverage']:.4f}. These numbers decide whether reweighting repairs the blind transfer; a failure is evidence of conditional/label shift rather than a reason to loosen beta.
- Temporal drift (Bike Sharing): Mode A coverage {temporal['modes']['A_blind_unweighted']['audit']['coverage']:.4f}, empirical error {_fmt_optional(temporal['modes']['A_blind_unweighted']['audit']['empirical_test_error'])}; Mode B coverage {temporal['modes']['B_blind_weighted']['audit']['coverage']:.4f}, empirical error {_fmt_optional(temporal['modes']['B_blind_weighted']['audit']['empirical_test_error'])} (domain AUC {temporal['modes']['B_blind_weighted']['domain_classifier']['auc']:.4f}, ESS ratio {temporal['modes']['B_blind_weighted']['domain_classifier']['ess_ratio']:.4f}). The declared-drift gate refuses with `{temporal['declared_drift_gate']['reason']}`.
- Split conformal prediction assumes exchangeability between calibration and evaluation. The two Adult directions are not symmetric guarantees; a certificate in one direction does not imply coverage in the other. The pair is reported to expose that boundary, not to claim group-conditional coverage.

## Limitations

The datasets are small or moderate and the model is logistic regression. The temporal experiment covers one city's two-year hourly log, not a production stream with concurrent concept drift. The conformal guarantee is marginal and depends on exchangeability; the Adult results should not be read as group-conditional guarantees. Weighted conformal targets pure covariate shift: it cannot repair a change in P(Y|X) and its variance grows as ESS falls, so a failed weighted mode is reported as a boundary finding, not tuned away. The IHDP probe is a single realization and is reported as a negative/ambiguous result for adjustment. These are mechanism checks on public data, not production coverage.

## Sources

{chr(10).join(f"- {name}: {entry['source']} ({entry['url']})" for name, entry in DATASETS.items())}
"""
    (root / "docs" / "EXTERNAL_VALIDITY.md").write_text(text, encoding="utf-8")

    tables = root / "paper" / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    (tables / "external_validity.md").write_text(text, encoding="utf-8")
    tex = [
        "\\begin{table}[t]",
        "\\centering",
        "\\caption{External validity: public-data scans.}",
        "\\begin{tabular}{lrrrr}",
        "\\hline",
        "Dataset & Rows & Issues & Score & Seconds \\\\",
        "\\hline",
    ]
    tex.extend(
        f"{item['dataset']} & {item['rows']:,} & {item['issues']} & {item['score']:.1f} & {item['seconds']:.2f} \\\\"
        for item in results["stage1"]
    )
    tex.extend(
        [
            "\\hline",
            "\\end{tabular}",
            "\\end{table}",
            "",
            "\\begin{table}[t]",
            "\\centering",
            "\\caption{Public-data deployment at $\\beta=0.05$. Deployed auto is exactly 0 when the gate refuses.}",
            "\\scriptsize",
            "\\setlength{\\tabcolsep}{3pt}",
            "\\resizebox{\\linewidth}{!}{%",
            "\\begin{tabular}{llrrlrr}",
            "\\hline",
            "Dataset & Split & Baseline auto & Baseline error & Status & Deployed auto & Empirical test error \\\\",
            "\\hline",
        ]
    )
    tex.extend(
        f"{item['dataset'].replace('_', '\\_')} & {item['split']} & {item['baseline']['automation_rate']:.3f} & "
        f"{item['baseline']['observed_error']:.4f} & {item['deployment']['status'].replace('_', ' ')} & "
        f"{item['deployment']['deployed_automation_rate']:.3f} & "
        f"{_fmt_error(item['deployment']['empirical_test_error'])} \\\\"
        for item in results["stage3"]
    )
    tex.extend(
        [
            "\\hline",
            "\\end{tabular}}",
            "\\end{table}",
            "",
            "\\begin{table}[t]",
            "\\centering",
            "\\caption{Diagnostic-only counters for refused or certified candidates. These are not deployed performance.}",
            "\\scriptsize",
            "\\begin{tabular}{lrrr}",
            "\\hline",
            "Dataset & Candidate coverage & Candidate errors & Diagnostic upper bound \\\\",
            "\\hline",
        ]
    )
    tex.extend(
        f"{item['dataset'].replace('_', '\\_')} & {item['deployment']['candidate_coverage']:.3f} & "
        f"{item['deployment']['candidate_errors']} & {item['deployment']['diagnostic_upper_bound']:.4f} \\\\"
        for item in results["stage3"]
    )
    tex.extend(["\\hline", "\\end{tabular}", "\\end{table}"])
    tex.extend(
        [
            "",
            "\\begin{table}[t]",
            "\\centering",
            "\\caption{Adult group shift: blind unweighted, blind covariate-weighted and labeled canary modes. A/B decisions use no target labels; error and coverage are post-hoc audits.}",
            "\\scriptsize",
            "\\setlength{\\tabcolsep}{3pt}",
            "\\resizebox{\\linewidth}{!}{%",
            "\\begin{tabular}{llrrrrrr}",
            "\\hline",
            "Direction & Mode & Auto & Coverage & Empirical error & Bound & Domain AUC & ESS ratio \\\\",
            "\\hline",
        ]
    )
    tex.extend(_mode_tex_rows(adult_m2f))
    tex.extend(_mode_tex_rows(adult_f2m))
    tex.extend(["\\hline", "\\end{tabular}}", "\\end{table}"])
    tex.extend(
        [
            "",
            "\\begin{table}[t]",
            "\\centering",
            "\\caption{Temporal drift on UCI Bike Sharing (T1/T2/T3 chronological split).}",
            "\\scriptsize",
            "\\setlength{\\tabcolsep}{3pt}",
            "\\resizebox{\\linewidth}{!}{%",
            "\\begin{tabular}{llrrrrrr}",
            "\\hline",
            "Direction & Mode & Auto & Coverage & Empirical error & Bound & Domain AUC & ESS ratio \\\\",
            "\\hline",
        ]
    )
    tex.extend(_mode_tex_rows(temporal))
    tex.extend(["\\hline", "\\end{tabular}}", "\\end{table}"])
    (tables / "external_validity.tex").write_text("\n".join(tex) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=".")
    parser.add_argument("--data-dir", default=".external_data")
    args = parser.parse_args()
    root = Path(args.out).expanduser().resolve()
    data_dir = (root / args.data_dir).resolve()
    data = load_all(data_dir)
    paths = normalize(data, data_dir / "normalized")

    results = {
        "seed": SEED,
        "beta": BETA,
        "datasets": {name: DATASETS[name]["source"] for name in DATASETS},
        "stage1": stage1(paths),
        "stage2": stage2(data),
        "stage3": stage3(data),
        "temporal_drift": [_temporal_modes(data)],
    }
    (root / "benchmarks" / "external_results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    _write_markdown(root, results)
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
