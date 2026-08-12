"""Pure descriptive threshold/gate context for Stage-4 snapshots."""
from __future__ import annotations

from typing import Mapping


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def evaluate_snapshot_threshold_membership(
    price_change_1h_pct,
) -> dict[str, bool | None]:
    value = _number(price_change_1h_pct)
    if value is None:
        return {"price1h1_0": None, "price1h1_5": None, "price1h2_0": None}
    return {
        "price1h1_0": value >= 1.0,
        "price1h1_5": value >= 1.5,
        "price1h2_0": value >= 2.0,
    }


def evaluate_snapshot_scanner_eligibility(
    feature_core: Mapping,
    *,
    eligibility_version: str,
    min_price_change_1h_pct: float,
    max_price_change_1h_pct: float,
    min_atr_pct_1h: float,
    min_relative_volume_15m: float,
    min_normalized_move_atr: float,
    oi_min_samples: int,
    oi_window_min_minutes: float,
    oi_window_max_minutes: float,
) -> dict[str, object]:
    price = _number(feature_core.get("priceChange1hPct"))
    atr_pct = _number(feature_core.get("atrPct1h"))
    rvol = _number(feature_core.get("relativeVolume15m"))
    normalized = _number(feature_core.get("normalizedMove1h"))
    oi_samples = feature_core.get("oiSampleCount")
    oi_window = _number(feature_core.get("openInterestWindowMinutes"))
    oi_change_available = feature_core.get("oiChangeAvailable") is True

    passes_price = (
        price is not None
        and min_price_change_1h_pct <= price <= max_price_change_1h_pct
    )
    passes_atr_pct = atr_pct is not None and atr_pct >= min_atr_pct_1h
    passes_rvol = rvol is not None and rvol >= min_relative_volume_15m
    passes_normalized = normalized is not None and normalized >= min_normalized_move_atr
    oi_usable = (
        isinstance(oi_samples, int) and not isinstance(oi_samples, bool)
        and oi_samples >= oi_min_samples
        and oi_window is not None
        and oi_window_min_minutes <= oi_window <= oi_window_max_minutes
        and oi_change_available
    )

    reasons: list[str] = []
    if price is None:
        reasons.append("PRICE_CHANGE_UNAVAILABLE")
    elif price < min_price_change_1h_pct:
        reasons.append("PRICE_CHANGE_BELOW_MIN")
    elif price > max_price_change_1h_pct:
        reasons.append("PRICE_CHANGE_ABOVE_MAX")
    if not passes_atr_pct:
        reasons.append(
            "ATR_PCT_1H_BELOW_MIN" if atr_pct is not None
            else "ATR_PCT_1H_UNAVAILABLE"
        )
    if not passes_rvol:
        reasons.append("RVOL_BELOW_MIN" if rvol is not None else "RVOL_UNAVAILABLE")
    if not passes_normalized:
        reasons.append(
            "NORMALIZED_MOVE_BELOW_MIN" if normalized is not None
            else "NORMALIZED_MOVE_UNAVAILABLE"
        )
    if not oi_usable:
        reasons.append("OI_WINDOW_UNUSABLE")

    return {
        "candidateEligibilityVersion": eligibility_version,
        "passesPriceGate": passes_price,
        "passesAtrPctGate": passes_atr_pct,
        "passesRvolGate": passes_rvol,
        "passesNormalizedMoveGate": passes_normalized,
        "oiWindowUsable": oi_usable,
        "passesCommonFilters": bool(
            passes_price and passes_atr_pct and passes_rvol
            and passes_normalized and oi_usable
        ),
        "rejectionReasons": reasons,
    }

SCANNER_ELIGIBILITY_PROVENANCES = frozenset({
    "LEGACY_MATCHED_RESULT",
    "RECOMPUTED_FROM_FEATURE_CORE",
})
SCANNER_ELIGIBILITY_KEYS = frozenset({
    "candidateEligibilityVersion",
    "passesPriceGate",
    "passesAtrPctGate",
    "passesRvolGate",
    "passesNormalizedMoveGate",
    "oiWindowUsable",
    "passesCommonFilters",
    "rejectionReasons",
    "eligibilityProvenance",
})
LEGACY_SCANNER_ELIGIBILITY_KEYS = frozenset({
    "passesPriceGate", "passesRvolGate", "passesNormalizedMoveGate",
    "oiWindowUsable", "passesCommonFilters", "rejectionReasons",
    "eligibilityProvenance",
})
SCANNER_ELIGIBILITY_REASON_FAMILIES = {
    "passesPriceGate": frozenset({
        "PRICE_CHANGE_UNAVAILABLE", "PRICE_CHANGE_BELOW_MIN", "PRICE_CHANGE_ABOVE_MAX",
    }),
    "passesAtrPctGate": frozenset({
        "ATR_PCT_1H_UNAVAILABLE", "ATR_PCT_1H_BELOW_MIN",
    }),
    "passesRvolGate": frozenset({"RVOL_UNAVAILABLE", "RVOL_BELOW_MIN"}),
    "passesNormalizedMoveGate": frozenset({
        "NORMALIZED_MOVE_UNAVAILABLE", "NORMALIZED_MOVE_BELOW_MIN",
    }),
    "oiWindowUsable": frozenset({"OI_WINDOW_UNUSABLE"}),
}
SCANNER_ELIGIBILITY_REASONS = frozenset().union(
    *SCANNER_ELIGIBILITY_REASON_FAMILIES.values()
)


def validate_snapshot_scanner_eligibility(value: Mapping) -> None:
    """Validate the durable descriptive eligibility contract.

    Threshold values are deliberately not duplicated here.  This validator
    guarantees internal truthfulness/provenance of the persisted gate result;
    the live builder remains the single source that evaluates thresholds.
    """
    if not isinstance(value, Mapping):
        raise TypeError("scannerEligibilityAtTime mapping olmalıdır.")
    legacy_contract = set(value) == LEGACY_SCANNER_ELIGIBILITY_KEYS
    expected_keys = (
        LEGACY_SCANNER_ELIGIBILITY_KEYS
        if legacy_contract else SCANNER_ELIGIBILITY_KEYS
    )
    if set(value) != expected_keys:
        missing = sorted(SCANNER_ELIGIBILITY_KEYS - set(value))
        extra = sorted(set(value) - SCANNER_ELIGIBILITY_KEYS)
        raise ValueError(
            f"scannerEligibilityAtTime key contract bozuk: missing={missing}, extra={extra}"
        )

    gate_names = (
        ("passesPriceGate", "passesRvolGate", "passesNormalizedMoveGate",
         "oiWindowUsable", "passesCommonFilters")
        if legacy_contract else
        ("passesPriceGate", "passesAtrPctGate", "passesRvolGate",
         "passesNormalizedMoveGate", "oiWindowUsable", "passesCommonFilters")
    )
    for name in gate_names:
        if type(value.get(name)) is not bool:
            raise TypeError(f"scannerEligibilityAtTime.{name} bool olmalıdır.")

    provenance = value.get("eligibilityProvenance")
    if provenance not in SCANNER_ELIGIBILITY_PROVENANCES:
        raise ValueError("scannerEligibilityAtTime eligibilityProvenance geçersiz.")
    if not legacy_contract and (
        not isinstance(value.get("candidateEligibilityVersion"), str)
        or not value["candidateEligibilityVersion"]
    ):
        raise TypeError(
            "scannerEligibilityAtTime.candidateEligibilityVersion non-empty str olmalıdır."
        )

    reasons = value.get("rejectionReasons")
    if not isinstance(reasons, list) or any(not isinstance(x, str) or not x for x in reasons):
        raise TypeError("scannerEligibilityAtTime.rejectionReasons non-empty string list olmalıdır.")
    if len(set(reasons)) != len(reasons):
        raise ValueError("scannerEligibilityAtTime.rejectionReasons duplicate içeremez.")
    allowed_reasons = frozenset().union(*(
        family
        for gate, family in SCANNER_ELIGIBILITY_REASON_FAMILIES.items()
        if gate in gate_names
    ))
    unknown = set(reasons) - allowed_reasons
    if unknown:
        raise ValueError(
            f"scannerEligibilityAtTime bilinmeyen rejection reason içeriyor: {sorted(unknown)}"
        )

    expected_common = all(bool(value[name]) for name in gate_names[:-1])
    if value["passesCommonFilters"] is not expected_common:
        raise ValueError(
            "scannerEligibilityAtTime.passesCommonFilters gate conjunction ile uyuşmuyor."
        )

    if provenance == "LEGACY_MATCHED_RESULT":
        if not expected_common or reasons:
            raise ValueError(
                "LEGACY_MATCHED_RESULT tüm gate'leri true ve rejectionReasons boş gerektirir."
            )
        return

    reason_set = set(reasons)
    reason_families = {
        gate: family
        for gate, family in SCANNER_ELIGIBILITY_REASON_FAMILIES.items()
        if gate in gate_names
    }
    for gate_name, family in reason_families.items():
        family_hits = reason_set & family
        if value[gate_name]:
            if family_hits:
                raise ValueError(
                    f"scannerEligibilityAtTime.{gate_name}=true iken rejection reason olamaz."
                )
        elif len(family_hits) != 1:
            raise ValueError(
                f"scannerEligibilityAtTime.{gate_name}=false tam bir reason gerektirir."
            )

    if expected_common and reasons:
        raise ValueError("passesCommonFilters=true iken rejectionReasons boş olmalıdır.")
