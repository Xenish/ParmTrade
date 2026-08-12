"""Small explicit audit helpers used by Stage-8 callers and tests."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .registry import require_feature, require_label


def audit_feature_label_separation(feature_names: Sequence[str], label_name: str) -> dict[str, Any]:
    features = [require_feature(name).to_dict() for name in feature_names]
    label = require_label(label_name).to_dict()
    if any(item["causalOrFuture"] != "CAUSAL" for item in features):
        raise ValueError("Stage8 X matrix future feature içeremez.")
    return {"status": "PASS", "featureOrigins": features, "labelOrigin": label}


def audit_split_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    audit = manifest.get("leakageAudit", {})
    if audit.get("lifecycleOverlapCount") != 0 or audit.get("footprintBoundaryViolations") != 0:
        raise ValueError("Stage8 split leakage audit failed.")
    return {"status": "PASS", **audit}
