"""Rebuild Genesis V1 golden outputs from causal inputs and an independent oracle."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from genesis_reference_oracle import (
    CLASSIFIER_VERSION,
    ORACLE_VERSION,
    OUTPUT_FIELDS,
    REQUIRED_FEATURES,
    classify_canonical_genesis_v1,
)


BASE_DIR = Path(__file__).resolve().parent
INPUT_PATH = BASE_DIR / "fixtures" / "genesis_v1_causal_inputs.json"
OUTPUT_PATH = BASE_DIR / "fixtures" / "genesis_v1_historical_parity.json"
SMOKE_INPUT_PATH = BASE_DIR / "fixtures" / "genesis_v1_smoke_22_causal_inputs.json"
IDENTITY_FIELDS = ("datasetId", "lifecycleId", "symbol", "signalTimeMs")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def extract_causal_inputs(legacy_fixture: dict[str, Any]) -> dict[str, Any]:
    """Strip all expected outputs from the legacy combined fixture."""

    legacy_columns = legacy_fixture["columnOrder"]
    input_columns = [*IDENTITY_FIELDS, *REQUIRED_FEATURES]
    rows = []
    for packed in legacy_fixture["rows"]:
        source = dict(zip(legacy_columns, packed))
        row = {field: source[field] for field in IDENTITY_FIELDS}
        for field in REQUIRED_FEATURES:
            row[field] = (
                source["acceleration30"]
                if field == "nonOverlapping30mAccelerationPctPoints"
                else source[field]
            )
        rows.append([row[field] for field in input_columns])
    return {
        "fixtureVersion": "genesis-v1-causal-inputs-v1.0.0",
        "dataClass": "CAUSAL_PRE_ENTRY_INPUTS_ONLY",
        "columnOrder": input_columns,
        "sourceBlocks": legacy_fixture["sourceBlocks"],
        "developmentRowCount": legacy_fixture["developmentRowCount"],
        "robustnessRowCount": legacy_fixture["robustnessRowCount"],
        "combinedRowCount": legacy_fixture["combinedRowCount"],
        "rows": rows,
    }


def build_expected_fixture(causal_fixture: dict[str, Any]) -> dict[str, Any]:
    """Generate expected outputs exclusively through the standalone oracle."""

    input_columns = causal_fixture["columnOrder"]
    output_columns = [*IDENTITY_FIELDS, *OUTPUT_FIELDS]
    rows = []
    for packed in causal_fixture["rows"]:
        source = dict(zip(input_columns, packed))
        expected = classify_canonical_genesis_v1({
            field: source[field] for field in REQUIRED_FEATURES
        })
        row = {
            **{field: source[field] for field in IDENTITY_FIELDS},
            **expected,
        }
        rows.append([row[field] for field in output_columns])
    return {
        "fixtureVersion": "genesis-v1-historical-parity-v2.0.0",
        "classifierVersion": CLASSIFIER_VERSION,
        "oracleVersion": ORACLE_VERSION,
        "oracleModule": "genesis_reference_oracle.py",
        "oracleImportsProductionClassifier": False,
        "dataClass": "CAUSAL_PRE_ENTRY_INPUTS_WITH_INDEPENDENT_EXPECTED_OUTPUT",
        "historicalAccelerationAlias": (
            "acceleration30 equals nonOverlapping30mAccelerationPctPoints; "
            "no second acceleration is calculated"
        ),
        "causalInputFixture": str(INPUT_PATH.relative_to(BASE_DIR)),
        "columnOrder": output_columns,
        "sourceBlocks": causal_fixture["sourceBlocks"],
        "developmentRowCount": causal_fixture["developmentRowCount"],
        "robustnessRowCount": causal_fixture["robustnessRowCount"],
        "combinedRowCount": causal_fixture["combinedRowCount"],
        "rows": rows,
    }


def extract_smoke_inputs(candidate_jsonl_path: Path) -> dict[str, Any]:
    source_bytes = candidate_jsonl_path.read_bytes()
    source_rows = [
        json.loads(line)
        for line in source_bytes.decode("utf-8").splitlines()
        if line.strip()
    ]
    columns = [*IDENTITY_FIELDS, *REQUIRED_FEATURES]
    rows = []
    for source in source_rows:
        normalized = {
            "datasetId": "STAGE6_READINESS_BLOCK_B",
            "lifecycleId": source.get("variantLifecycleId"),
            "symbol": source.get("symbol"),
            "signalTimeMs": source.get("signalTimeMs"),
            **{field: source.get(field) for field in REQUIRED_FEATURES},
        }
        rows.append([normalized[field] for field in columns])
    return {
        "fixtureVersion": "genesis-v1-smoke-causal-inputs-v1.0.0",
        "dataClass": "CAUSAL_PRE_ENTRY_INPUTS_ONLY",
        "datasetId": "STAGE6_READINESS_BLOCK_B",
        "sourceCandidateContextSha256": hashlib.sha256(source_bytes).hexdigest(),
        "rowCount": len(rows),
        "columnOrder": columns,
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--bootstrap-causal-inputs",
        action="store_true",
        help="One-time extraction of raw causal inputs from the legacy fixture.",
    )
    parser.add_argument(
        "--smoke-source",
        type=Path,
        help="Outcome-bearing candidate JSONL; only canonical causal inputs are retained.",
    )
    args = parser.parse_args()

    if args.bootstrap_causal_inputs:
        legacy = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        _write_json(INPUT_PATH, extract_causal_inputs(legacy))
    if not INPUT_PATH.exists():
        raise FileNotFoundError(
            f"{INPUT_PATH} missing; run once with --bootstrap-causal-inputs"
        )
    causal = json.loads(INPUT_PATH.read_text(encoding="utf-8"))
    _write_json(OUTPUT_PATH, build_expected_fixture(causal))

    if args.smoke_source is not None:
        _write_json(SMOKE_INPUT_PATH, extract_smoke_inputs(args.smoke_source))


if __name__ == "__main__":
    main()
