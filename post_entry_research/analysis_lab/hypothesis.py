"""Immutable/revisioned Stage-8 hypothesis specifications."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Mapping

from .config import canonical_json, stable_hash
from .registry import require_feature, require_label

EXPLORATORY = "EXPLORATORY"
CONFIRMATORY = "CONFIRMATORY"
FROZEN = "FROZEN"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def validate_hypothesis(spec: Mapping[str, Any]) -> None:
    required = {
        "hypothesisId", "revision", "title", "researchFamily", "researchQuestion", "mode", "status",
        "cohortSpec", "featureSpec", "labelSpec", "metricSpec", "splitSpec", "weightingSpec",
        "expectedDirection", "createdAt", "frozenAt", "sourceManifestHash", "configHash",
    }
    allowed = required | {"specHash"}
    if set(spec) != required and set(spec) != allowed:
        raise ValueError("Stage8 hypothesis exact schema uyuşmuyor.")
    if not isinstance(spec["hypothesisId"], str) or not spec["hypothesisId"]:
        raise ValueError("hypothesisId non-empty str olmalıdır.")
    if isinstance(spec["revision"], bool) or not isinstance(spec["revision"], int) or spec["revision"] < 1:
        raise ValueError("hypothesis revision positive int olmalıdır.")
    if spec["mode"] not in {EXPLORATORY, CONFIRMATORY}:
        raise ValueError("Geçersiz hypothesis mode.")
    if spec["expectedDirection"] not in {"POSITIVE", "NEGATIVE"}:
        raise ValueError("expectedDirection POSITIVE veya NEGATIVE olmalıdır.")
    if spec["status"] not in {"DRAFT", FROZEN}:
        raise ValueError("Geçersiz hypothesis status.")
    if spec["status"] == FROZEN and not isinstance(spec["frozenAt"], str):
        raise ValueError("Frozen hypothesis frozenAt gerektirir.")
    if spec["status"] != FROZEN and spec["frozenAt"] is not None:
        raise ValueError("Unfrozen hypothesis frozenAt=null gerektirir.")
    feature_spec = spec["featureSpec"]
    if not isinstance(feature_spec, Mapping) or not isinstance(feature_spec.get("features"), list):
        raise ValueError("featureSpec.features list olmalıdır.")
    for feature in feature_spec["features"]:
        require_feature(str(feature))
    label_spec = spec["labelSpec"]
    if not isinstance(label_spec, Mapping) or not isinstance(label_spec.get("label"), str):
        raise ValueError("labelSpec.label gerekir.")
    require_label(label_spec["label"])
    canonical_json(dict(spec))
    persisted_hash = spec.get("specHash")
    if persisted_hash is not None:
        if not isinstance(persisted_hash, str) or len(persisted_hash) != 64:
            raise ValueError("hypothesis.specHash SHA-256 olmalıdır.")
        unhashed = dict(spec); unhashed.pop("specHash", None)
        if persisted_hash != stable_hash(unhashed):
            raise ValueError("Frozen/persisted hypothesis specHash canonical payload ile uyuşmuyor.")


def register_hypothesis(payload: Mapping[str, Any], *, source_manifest_hash: str, config_hash: str, now: str | None = None) -> dict[str, Any]:
    if payload.get("status") == FROZEN or payload.get("frozenAt") is not None:
        raise ValueError("Yeni hypothesis frozen olarak kayıt edilemez; önce review sonra freeze gerekir.")
    record = {
        "hypothesisId": payload["hypothesisId"], "revision": payload.get("revision", 1),
        "title": payload["title"], "researchFamily": payload["researchFamily"], "researchQuestion": payload["researchQuestion"],
        "mode": payload["mode"], "status": "DRAFT", "cohortSpec": copy.deepcopy(payload.get("cohortSpec", {})),
        "featureSpec": copy.deepcopy(payload.get("featureSpec", {"features": []})), "labelSpec": copy.deepcopy(payload["labelSpec"]),
        "metricSpec": copy.deepcopy(payload.get("metricSpec", {})), "splitSpec": copy.deepcopy(payload.get("splitSpec", {})),
        "weightingSpec": copy.deepcopy(payload.get("weightingSpec", {"mode": "LIFECYCLE_EQUAL"})),
        "expectedDirection": payload.get("expectedDirection", "POSITIVE"), "createdAt": now or _now(), "frozenAt": None,
        "sourceManifestHash": source_manifest_hash, "configHash": config_hash,
    }
    validate_hypothesis(record)
    record["specHash"] = stable_hash(record)
    return record


def freeze_hypothesis(spec: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    validate_hypothesis(spec)
    if spec["mode"] != CONFIRMATORY:
        raise ValueError("Stage8 holdout'a gidecek frozen hypothesis CONFIRMATORY olmalıdır.")
    if spec["status"] == FROZEN:
        return copy.deepcopy(dict(spec))
    result = copy.deepcopy(dict(spec)); result["status"] = FROZEN; result["frozenAt"] = now or _now()
    result.pop("specHash", None); validate_hypothesis(result); result["specHash"] = stable_hash(result)
    return result


def assert_hypothesis_immutable(stored: Mapping[str, Any], candidate: Mapping[str, Any]) -> None:
    if stored.get("status") == FROZEN:
        a, b = dict(stored), dict(candidate); a.pop("specHash", None); b.pop("specHash", None)
        if canonical_json(a) != canonical_json(b):
            raise ValueError("Frozen Stage8 hypothesis immutable; değişiklik yeni revision gerektirir.")
