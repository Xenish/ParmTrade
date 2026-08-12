"""Transparent Stage-8 experiments with DEV-only exploration and frozen holdout gates."""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Mapping, Sequence

from .config import AnalysisConfig, stable_hash
from .dataset import value_at
from .hypothesis import EXPLORATORY, FROZEN, validate_hypothesis
from .metrics import binary_metrics, bootstrap_binary_risk_difference, bootstrap_continuous_mean_difference, continuous_metrics, lifecycle_equal_weights
from .registry import require_feature, require_label
from .dataset import build_lifecycle_dataset
from .splits import rows_for_split, validate_split_manifest


def _value(row: Mapping[str, Any], item_path: str) -> Any:
    return value_at(row, item_path)


def _quality_ok(row: Mapping[str, Any], dependency: str | None, *, source: str) -> bool:
    if row.get("sourceQuality") != "COMPLETE": return False
    if dependency is None: return True
    family, required = dependency.split("=", 1)
    source_row = row.get(source)
    if not isinstance(source_row, Mapping): return False
    if source == "label":
        quality = source_row.get("labelQuality", {}).get(family)
    elif source == "derived":
        quality = source_row.get("derivedQuality", {}).get(family)
    else:
        quality = None
    return quality == required


def _matches(value: Any, cohort: Mapping[str, Any]) -> bool:
    if not cohort: return True
    operation, target = cohort.get("operator", "EQ"), cohort.get("value")
    if operation == "EQ": return value == target
    if operation == "NE": return value != target
    if not isinstance(value, (int, float)) or isinstance(value, bool): return False
    if operation == "GE": return float(value) >= float(target)
    if operation == "GT": return float(value) > float(target)
    if operation == "LE": return float(value) <= float(target)
    if operation == "LT": return float(value) < float(target)
    raise ValueError("Desteklenmeyen Stage8 cohort operator.")


def _first_trigger(rows: Sequence[Mapping[str, Any]], selected: Sequence[bool]) -> list[bool]:
    result = [False] * len(rows); seen: set[str] = set()
    for index, (row, passes) in enumerate(zip(rows, selected)):
        lifecycle_id = str(row["identity"]["lifecycleId"])
        if passes and lifecycle_id not in seen:
            result[index] = True; seen.add(lifecycle_id)
    return result


def _direction(effect: Any) -> str:
    if isinstance(effect, bool) or not isinstance(effect, (int, float)):
        return "UNAVAILABLE"
    numeric = float(effect)
    if numeric > 0.0: return "POSITIVE"
    if numeric < 0.0: return "NEGATIVE"
    return "NEUTRAL"


def run_experiment(snapshot_rows: Sequence[Mapping[str, Any]], split_manifest: Mapping[str, Any], hypothesis: Mapping[str, Any], *, split_role: str = "DEV", analysis_config: AnalysisConfig = AnalysisConfig()) -> dict[str, Any]:
    validate_hypothesis(hypothesis)
    if hypothesis["mode"] == EXPLORATORY and split_role != "DEV":
        raise ValueError("EXPLORATORY Stage8 hypothesis yalnız DEV üzerinde çalışabilir.")
    validate_split_manifest(build_lifecycle_dataset(snapshot_rows), split_manifest)
    if hypothesis["mode"] == "CONFIRMATORY":
        if split_role in {"VALIDATION", "HOLDOUT"} and hypothesis["status"] != FROZEN:
            raise ValueError("Confirmatory VALIDATION/HOLDOUT frozen hypothesis gerektirir.")
        actual_source_hashes = {row.get("sourceManifestHash") for row in snapshot_rows}
        if actual_source_hashes != {hypothesis["sourceManifestHash"]}:
            raise ValueError("Confirmatory hypothesis actual sourceManifestHash ile uyuşmuyor.")
        if hypothesis["configHash"] != stable_hash(analysis_config.to_dict()):
            raise ValueError("Confirmatory hypothesis current AnalysisConfig hash ile uyuşmuyor.")
        if stable_hash(hypothesis["splitSpec"]) != split_manifest["splitSpecHash"]:
            raise ValueError("Confirmatory hypothesis splitSpec actual split manifest ile uyuşmuyor.")
    rows = list(rows_for_split(snapshot_rows, split_manifest, split_role))
    feature_names = hypothesis["featureSpec"]["features"]
    cohort = hypothesis["cohortSpec"]
    if len(feature_names) > 1:
        raise ValueError("Stage8 v1 explicit interaction engine olmadan iki-feature hypothesis kabul etmez.")
    if not feature_names:
        raise ValueError("Stage8 experiment explicit en az bir registered feature gerektirir.")
    primary = require_feature(feature_names[0]); label = require_label(hypothesis["labelSpec"]["label"])
    filtered = [row for row in rows if _quality_ok(row, primary.quality_dependency, source="derived" if primary.origin_stage == 5 else "feature") and _quality_ok(row, label.quality_dependency, source="label")]
    values = [_value(row, primary.path) for row in filtered]; outcomes = [_value(row, label.path) for row in filtered]
    valid = [(row, value, outcome) for row, value, outcome in zip(filtered, values, outcomes) if value is not None and outcome is not None]
    filtered = [x[0] for x in valid]; values = [x[1] for x in valid]; outcomes = [x[2] for x in valid]
    selected = [_matches(value, cohort) for value in values]
    trigger_mode = hypothesis["metricSpec"].get("triggerMode", "SNAPSHOT_TRIGGER")
    if trigger_mode == "FIRST_TRIGGER_PER_LIFECYCLE": selected = _first_trigger(filtered, selected)
    elif trigger_mode == "ANY_TRIGGER_PER_LIFECYCLE":
        raise ValueError("ANY_TRIGGER_PER_LIFECYCLE Stage8 V1'de implement edilmedi; kullanılamaz.")
    elif trigger_mode != "SNAPSHOT_TRIGGER": raise ValueError("Geçersiz Stage8 trigger mode.")
    weights = lifecycle_equal_weights(filtered, mode=hypothesis["weightingSpec"].get("mode", "LIFECYCLE_EQUAL"))
    binary = label.value_type == "BOOLEAN"
    if binary:
        metrics = binary_metrics(selected=selected, labels=[bool(x) for x in outcomes], weights=weights)
    else:
        numeric = [float(x) for x in outcomes]
        metrics = continuous_metrics(selected=selected, values=numeric, weights=weights)
    lifecycle_count = len({row["identity"]["lifecycleId"] for row in filtered})
    selected_lifecycle_count = len({row["identity"]["lifecycleId"] for row, flag in zip(filtered, selected) if flag})
    if binary:
        positive_lifecycles = {str(row["identity"]["lifecycleId"]) for row, value in zip(filtered, outcomes) if bool(value)}
        negative_lifecycles = {str(row["identity"]["lifecycleId"]) for row, value in zip(filtered, outcomes) if not bool(value)}
        positives, negatives = len(positive_lifecycles), len(negative_lifecycles)
        support_ok = lifecycle_count >= analysis_config.min_lifecycle_support and selected_lifecycle_count >= analysis_config.min_lifecycle_support and positives >= analysis_config.min_positive_count and negatives >= analysis_config.min_negative_count
        confidence = bootstrap_binary_risk_difference(selected=selected, labels=[bool(x) for x in outcomes], weights=weights, lifecycle_ids=[str(row["identity"]["lifecycleId"]) for row in filtered], resamples=analysis_config.bootstrap_resamples, seed=int(stable_hash({"spec": hypothesis.get("specHash"), "role": split_role})[:8], 16), confidence_level=analysis_config.confidence_level)
        primary_effect = metrics["riskDifference"]
    else:
        support_ok = lifecycle_count >= analysis_config.min_lifecycle_support and selected_lifecycle_count >= analysis_config.min_lifecycle_support
        confidence = bootstrap_continuous_mean_difference(
            selected=selected, values=numeric, weights=weights,
            lifecycle_ids=[str(row["identity"]["lifecycleId"]) for row in filtered],
            seed=int(stable_hash({"spec": hypothesis.get("specHash"), "role": split_role})[:8], 16),
            resamples=analysis_config.bootstrap_resamples,
            confidence_level=analysis_config.confidence_level,
        )
        primary_effect = metrics["meanDifference"]
    observed_direction = _direction(primary_effect)
    matches_expected = observed_direction == hypothesis["expectedDirection"] if observed_direction in {"POSITIVE", "NEGATIVE"} else None
    if hypothesis["mode"] == "CONFIRMATORY":
        if not support_ok or matches_expected is None:
            confirmatory_status = "INCONCLUSIVE"
        elif matches_expected:
            confirmatory_status = "PASS"
        else:
            confirmatory_status = "FAIL"
    else:
        confirmatory_status = "NOT_APPLICABLE"
    result = {
        "hypothesisId": hypothesis["hypothesisId"], "revision": hypothesis["revision"], "splitRole": split_role,
        "populationCount": len(filtered), "lifecycleCount": lifecycle_count,
        "symbolCount": len({row["identity"]["symbol"] for row in filtered}), "selectedCount": sum(selected),
        "selectedLifecycleCount": selected_lifecycle_count,
        "metricValues": metrics, "confidenceIntervals": confidence,
        "observedDirection": observed_direction, "matchesExpectedDirection": matches_expected,
        "confirmatoryStatus": confirmatory_status,
        "coverage": metrics.get("coverage"), "missingCount": len(rows) - len(filtered),
        "sourceManifestHash": hypothesis["sourceManifestHash"], "splitHash": split_manifest["splitHash"], "splitSpecHash": split_manifest["splitSpecHash"],
        "configHash": stable_hash(analysis_config.to_dict()), "specHash": hypothesis.get("specHash"),
        "status": "COMPLETE" if support_ok else "INSUFFICIENT_SUPPORT", "apiRequestCount": 0,
    }
    result["resultId"] = stable_hash({k: result[k] for k in ("hypothesisId", "revision", "splitRole", "sourceManifestHash", "splitHash", "specHash")})
    return result


def _calculate_holdout(snapshot_rows: Sequence[Mapping[str, Any]], split_manifest: Mapping[str, Any], hypothesis: Mapping[str, Any], *, validation_result: Mapping[str, Any], prior_ledger: Sequence[Mapping[str, Any]] = (), analysis_config: AnalysisConfig = AnalysisConfig()) -> tuple[dict[str, Any], dict[str, Any]]:
    validate_hypothesis(hypothesis)
    if hypothesis["status"] != FROZEN:
        raise ValueError("Stage8 holdout yalnız FROZEN hypothesis kabul eder.")
    validate_split_manifest(build_lifecycle_dataset(snapshot_rows), split_manifest)
    holdout_rows = list(rows_for_split(snapshot_rows, split_manifest, "HOLDOUT"))
    statuses = {row.get("sourceKnowledgeStatus") for row in holdout_rows}
    if not holdout_rows or statuses != {"UNTOUCHED_HOLDOUT"}:
        raise ValueError("Stage8 holdout yalnız explicit UNTOUCHED_HOLDOUT source dataset üzerinde çalışabilir.")
    source_hashes = {row.get("sourceManifestHash") for row in holdout_rows}
    if source_hashes != {hypothesis["sourceManifestHash"]}:
        raise ValueError("Stage8 holdout source manifest hash frozen hypothesis ile uyuşmuyor.")
    expected_validation = {
        "hypothesisId": hypothesis["hypothesisId"], "revision": hypothesis["revision"],
        "specHash": hypothesis.get("specHash"), "splitRole": "VALIDATION",
        "sourceManifestHash": hypothesis["sourceManifestHash"], "splitHash": split_manifest["splitHash"],
        "splitSpecHash": split_manifest["splitSpecHash"], "configHash": stable_hash(analysis_config.to_dict()),
        "status": "COMPLETE",
        "confirmatoryStatus": "PASS", "matchesExpectedDirection": True,
    }
    for key, expected in expected_validation.items():
        if validation_result.get(key) != expected:
            raise ValueError(f"Stage8 holdout exact COMPLETE validation evidence mismatch: {key}")
    result = run_experiment(snapshot_rows, split_manifest, hypothesis, split_role="HOLDOUT", analysis_config=analysis_config)
    ledger = {
        "hypothesisId": hypothesis["hypothesisId"], "revision": hypothesis["revision"], "specHash": hypothesis.get("specHash"),
        "holdoutSplitHash": split_manifest["splitHash"], "sourceManifestHash": hypothesis["sourceManifestHash"],
        "resultArtifactHash": stable_hash(result),
        "validationResultHash": stable_hash(dict(validation_result)),
        "accessType": "RERUN_SAME_SPEC" if any(x.get("specHash") == hypothesis.get("specHash") and x.get("holdoutSplitHash") == split_manifest["splitHash"] for x in prior_ledger) else "FIRST_ACCESS",
    }
    return result, ledger


def execute_holdout(snapshot_rows: Sequence[Mapping[str, Any]], split_manifest: Mapping[str, Any],
                    hypothesis: Mapping[str, Any], *, validation_result_path: str,
                    output_root: str, source_registry_path: str,
                    analysis_config: AnalysisConfig = AnalysisConfig()) -> tuple[dict[str, Any], dict[str, Any]]:
    """Canonical holdout transaction: verify validation, persist result, append ledger."""
    import json
    from pathlib import Path
    from .artifacts import append_holdout_ledger, read_holdout_ledger, write_result
    from .source_registry import mark_source_keys_previously_seen

    validation_path = Path(validation_result_path)
    try:
        validation_result = json.loads(validation_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Stage8 validation result evidence okunamadı: {error}") from error
    if stable_hash(validation_result) != stable_hash(dict(validation_result)):
        raise ValueError("Stage8 validation result canonical evidence bozuk.")
    prior = read_holdout_ledger(output_root)
    result, ledger = _calculate_holdout(
        snapshot_rows, split_manifest, hypothesis, validation_result=validation_result,
        prior_ledger=prior, analysis_config=analysis_config,
    )
    source_keys = {row.get("sourceRegistryKey") for row in snapshot_rows if row.get("sourceKnowledgeStatus") == "UNTOUCHED_HOLDOUT"}
    if not source_keys or None in source_keys:
        raise ValueError("Stage8 holdout rows persistent sourceRegistryKey gerektirir.")
    # Consume untouched status conservatively before output persistence.  A crash
    # may waste a holdout, but can never make an inspected holdout untouched again.
    mark_source_keys_previously_seen(source_registry_path, sorted(source_keys))
    ledger["validationResultArtifactSha256"] = __import__("hashlib").sha256(validation_path.read_bytes()).hexdigest()
    result_path = write_result(output_root, result)
    persisted = json.loads(result_path.read_text(encoding="utf-8"))
    if stable_hash(persisted) != ledger["resultArtifactHash"]:
        raise ValueError("Stage8 persisted holdout result hash transaction içinde uyuşmuyor.")
    ledger_path = append_holdout_ledger(output_root, ledger)
    durable_ledger = read_holdout_ledger(output_root)
    if not durable_ledger or any(durable_ledger[-1].get(key) != value for key, value in ledger.items()):
        raise ValueError("Stage8 holdout ledger durable append doğrulanamadı.")
    if not result_path.exists() or not ledger_path.exists():
        raise ValueError("Stage8 holdout transaction artifact'leri eksik.")
    return result, durable_ledger[-1]


__all__ = ["run_experiment", "execute_holdout"]
