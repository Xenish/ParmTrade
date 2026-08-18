"""Pure, pre-entry Genesis classification contracts."""

from .classifier import (
    GENESIS_CLASSIFIER_VERSION,
    GENESIS_OUTPUT_FIELDS,
    GENESIS_REQUIRED_FEATURES,
    GENESIS_V1_SEMANTIC_MANIFEST,
    GENESIS_V1_SPEC_HASH,
    compute_genesis_spec_hash,
    classify_genesis,
)

__all__ = [
    "GENESIS_CLASSIFIER_VERSION",
    "GENESIS_OUTPUT_FIELDS",
    "GENESIS_REQUIRED_FEATURES",
    "GENESIS_V1_SEMANTIC_MANIFEST",
    "GENESIS_V1_SPEC_HASH",
    "compute_genesis_spec_hash",
    "classify_genesis",
]
