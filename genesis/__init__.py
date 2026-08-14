"""Pure, pre-entry Genesis classification contracts."""

from .classifier import (
    GENESIS_CLASSIFIER_VERSION,
    GENESIS_OUTPUT_FIELDS,
    GENESIS_REQUIRED_FEATURES,
    classify_genesis,
)

__all__ = [
    "GENESIS_CLASSIFIER_VERSION",
    "GENESIS_OUTPUT_FIELDS",
    "GENESIS_REQUIRED_FEATURES",
    "classify_genesis",
]
